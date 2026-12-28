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
        self.service = dict(timer=False, load='loaded', active='active', state='enabled', restart='always', plain=False)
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
fixture = pathlib.Path({str(self.fixture)!r})
value = json.loads(fixture.read_text())
unit = value.get('unit', {self.unit!r})
if any('InvocationID' in arg for arg in args):
    print('LoadState=loaded\\nActiveState=inactive\\nInvocationID=\\nJob=')
elif '--user' in args:
    print('[]')
elif value['plain'] and '--output=json' in args:
    sys.exit(1)
elif value.get('broken') and ('list-units' in args or 'list-unit-files' in args):
    print(json.dumps(value['broken']))
elif 'list-timers' in args:
    print(('- - - - worker.timer ' + unit if value['timer'] else '') if value['plain'] else json.dumps([{{'activates': unit}}] if value['timer'] else []))
elif 'list-units' in args:
    service = {{'unit': unit, 'load': value['load'], 'active': value['active']}}
    print(' '.join(service.values()) + ' running worker' if value['plain'] else json.dumps([service]))
elif 'list-unit-files' in args:
    files = [{{'unit_file': unit, 'state': value['state']}}] if value['state'] else []
    files.extend(value.get('templates', []))
    print('\\n'.join(row['unit_file'] + ' ' + row['state'] + ' enabled' for row in files) if value['plain'] else json.dumps(files))
elif 'show' in args:
    for name in args[args.index('--') + 1:]:
        if name.endswith('@.service'):
            print('Failed to get properties: Unit name ' + name + ' is neither a valid invocation ID nor unit name.', file=sys.stderr)
            sys.exit(1)
    assert args[args.index('--') + 1:] == [unit]
    if value['load'] != 'loaded':
        print('Id=' + unit + '\\nLoadState=' + value['load'])
        sys.exit(0)
    if problem := value.get('problem'):
        if value.get('ends'):
            fixture.write_text(json.dumps(dict(value, active='inactive', state='disabled')))
        elif value.get('changes'):
            # The next list will find a different service, a running queue worker.
            fixture.write_text(json.dumps(dict(value, unit={self.unit!r}, problem=None)))
        if problem == 'failed':
            sys.exit(1)
        if problem == 'extra':
            print('Id=unexpected.service\\nLoadState=loaded\\nExecStart=\\n')
        elif problem == 'missing':
            sys.exit(0)
        elif problem == 'not-found':
            print('Id=' + unit + '\\nLoadState=not-found')
            sys.exit(0)
        elif problem == 'partial-oneshot':
            print('Id=' + unit + '\\nLoadState=loaded\\nType=oneshot')
            sys.exit(0)
        elif problem == 'partial':
            print('Id=' + unit + '\\nLoadState=loaded')
            sys.exit(0)
    print('Id=' + unit)
    if value.get('problem') != 'owner':
        print('User={os.getuid()}')
    print('WorkingDirectory={self.app}\\nDynamicUser=no\\nLoadState=loaded')
    if value.get('problem') != 'restart':
        print('Restart=' + value['restart'])
    if value.get('oneshot') == 'action-only':
        print('Type=oneshot\\nRemainAfterExit=no\\nSuccessAction=exit')
        sys.exit(0)
    if value.get('oneshot'):
        print('Type=oneshot\\nRemainAfterExit=yes\\nSuccessAction=none')
        if value['oneshot'] == 'stop-only':
            print('ExecStop={{ path=/usr/bin/true ; argv[]=/usr/bin/true ; ignore_errors=no ; start_time=[n/a] ; stop_time=[n/a] ; pid=0 ; code=(null) ; status=0/0 }}')
            sys.exit(0)
    print('ExecStart={{ path=/usr/bin/flock ; argv[]=/usr/bin/flock -n {self.lock} /usr/bin/php {self.app}/artisan queue:work --stop-when-empty ; ignore_errors=no ; }}')
    if value.get('oneshot') == 'worker-and-log':
        print('ExecStart={{ path=/usr/bin/logger ; argv[]=/usr/bin/logger done ; ignore_errors=no ; }}')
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

    def test_a_oneshot_can_omit_the_empty_start_list_for_a_stop_command_or_success_action(self):
        for kind in ('stop-only', 'action-only'):
            with self.subTest(kind=kind):
                self.configure(oneshot=kind, restart='no')
                with coordination(self.state, self.envelope) as locked:
                    self.assertTrue(locked)

    def test_a_second_start_command_does_not_hide_a_timer_worker(self):
        self.configure(timer=True, active='inactive', state='disabled', restart='no', oneshot='worker-and-log')
        with self.assertRaisesRegex(BackupError, 'job-command-unsupported'):
            with coordination(self.state, self.envelope):
                pass

    def test_service_already_unavailable_when_listed_cannot_start_again(self):
        for plain in (False, True):
            for load, active, state, timer in (('masked', 'inactive', 'masked', True),
                                               ('not-found', 'active', None, False),
                                               ('bad-setting', 'inactive', 'enabled', False)):
                with self.subTest(plain=plain, load=load):
                    self.configure(plain=plain, load=load, active=active, state=state, timer=timer)
                    with coordination(self.state, self.envelope) as locked:
                        self.assertTrue(locked)

    def test_a_large_list_of_templates_does_not_hide_a_worker(self):
        templates = [dict(unit_file=f'site-{i}@.service', state='static') for i in range(1000)]
        self.configure(templates=templates)
        with self.assertRaisesRegex(BackupError, 'continuous-worker-present'):
            with coordination(self.state, self.envelope):
                pass

    def test_a_worker_can_have_a_long_instance_name(self):
        self.configure(unit='worker@' + 'a' * 240 + '.service')
        with self.assertRaisesRegex(BackupError, 'continuous-worker-present'):
            with coordination(self.state, self.envelope):
                pass

    def test_a_service_that_ended_between_list_and_show_does_not_block_capture(self):
        self.configure(problem='missing', ends=True)
        with coordination(self.state, self.envelope) as locked:
            self.assertTrue(locked)

    def test_changed_service_list_is_read_again_in_full(self):
        for problem in ('missing', 'extra', 'failed', 'not-found'):
            with self.subTest(problem=problem):
                self.configure(unit='short-lived.service', problem=problem, changes=True)
                with self.assertRaisesRegex(BackupError, 'continuous-worker-present'):
                    with coordination(self.state, self.envelope):
                        pass

    def test_unreadable_service_still_refuses(self):
        for problem in ('missing', 'extra', 'failed', 'not-found', 'partial', 'partial-oneshot', 'owner', 'restart'):
            with self.subTest(problem=problem):
                self.configure(problem=problem)
                with self.assertRaisesRegex(BackupError, 'job-discovery-incomplete'):
                    with coordination(self.state, self.envelope):
                        pass

    def test_worker_can_still_be_running_while_its_service_stops_or_reloads(self):
        for active in ('deactivating', 'reloading'):
            with self.subTest(active=active):
                self.configure(active=active, state='disabled')
                with self.assertRaisesRegex(BackupError, 'continuous-worker-present'):
                    with coordination(self.state, self.envelope):
                        pass
