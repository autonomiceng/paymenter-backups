"""Admission inspects standalone services even between worker processes, and checks their restart policy each time."""
import json
import os
import pathlib
import sys
import tempfile
import unittest

from paymenter_backups.common import BackupError, State
from paymenter_backups.maintenance import coordination


class StandaloneWorkerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='backups-standalone-test-')
        self.addCleanup(temporary.cleanup)
        self.base = pathlib.Path(temporary.name)
        self.app = self.base / 'app'
        self.app.mkdir()
        self.state = State(self.app, self.base / 'private')
        self.lock = self.state.root / 'scheduler.lock'
        self.lock.touch(mode=0o600)
        self.unit = 'paymenter-worker.service'
        self.fixture = self.base / 'service.json'
        self.calls = self.base / 'calls.jsonl'
        self.service = dict(timer=False, active='active', state='enabled', restart='always', plain=False)
        cron = f'* * * * * /usr/bin/flock -n {self.lock} /usr/bin/php {self.app}/artisan schedule:run'
        self.envelope = {
            'settings': {'job_lock_paths': [str(self.lock)], 'lock_timeout': 0},
            'tools': {
                'crontab': self.script('crontab', 'print(' + repr(cron) + ')'),
                'systemctl': self.script('systemctl', f'''
import json, pathlib, sys
args = sys.argv[1:]
with pathlib.Path({str(self.calls)!r}).open('a') as output:
    output.write(json.dumps(args) + '\\n')
value = json.loads(pathlib.Path({str(self.fixture)!r}).read_text())
unit = value.get('unit', {self.unit!r})
if '--user' in args:
    print('[]')
elif value['plain'] and '--output=json' in args:
    sys.exit(1)
elif value.get('broken') and ('list-units' in args or 'list-unit-files' in args):
    print(json.dumps(value['broken']))
elif 'list-timers' in args:
    print(('- - - - worker.timer ' + unit if value['timer'] else '') if value['plain'] else json.dumps([{{'activates': unit}}] if value['timer'] else []))
elif 'list-units' in args:
    print(unit + ' loaded ' + value['active'] + ' running worker' if value['plain'] else json.dumps([{{'unit': unit, 'active': value['active']}}]))
elif 'list-unit-files' in args:
    files = [{{'unit_file': unit, 'state': value['state']}}] + value.get('templates', [])
    print('\\n'.join(row['unit_file'] + ' ' + row['state'] + ' enabled' for row in files) if value['plain'] else json.dumps(files))
elif 'show' in args:
    for name in args[args.index('--') + 1:]:
        if name.endswith('@.service'):
            print('Failed to get properties: Unit name ' + name + ' is neither a valid invocation ID nor unit name.', file=sys.stderr)
            sys.exit(1)
    assert args[args.index('--') + 1:] == [unit]
    print('Id=' + unit)
    print('User={os.getuid()}\\nWorkingDirectory={self.app}\\nDynamicUser=no\\nLoadState=loaded')
    print('Restart=' + value['restart'])
    print('ExecStart={{ path=/usr/bin/flock ; argv[]=/usr/bin/flock -n {self.lock} /usr/bin/php {self.app}/artisan queue:work --stop-when-empty ; ignore_errors=no ; }}')
else:
    raise AssertionError(args)
'''),
            },
        }

    def script(self, name, body):
        target = self.base / name
        target.write_text('#!' + sys.executable + '\n' + body + '\n')
        target.chmod(0o700)
        return str(target)

    def configure(self, **changes):
        self.service.update(changes)
        self.fixture.write_text(json.dumps(self.service))

    def test_refuses_restarting_worker_without_timer_between_runs(self):
        self.configure()
        with self.assertRaisesRegex(BackupError, 'continuous-worker-present'):
            with coordination(self.state, self.envelope):
                pass

    def test_restart_policy_changes_are_rechecked_on_each_admission(self):
        for policy in ('always', 'no', 'on-failure', 'no'):
            with self.subTest(policy=policy):
                self.configure(restart=policy)
                if policy == 'no':
                    with coordination(self.state, self.envelope):
                        pass
                else:
                    with self.assertRaisesRegex(BackupError, 'continuous-worker-present'):
                        with coordination(self.state, self.envelope):
                            pass
