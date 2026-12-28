"""Suggested cron lines run as written, a refused line never carries its text, and capture never trusts a stale or raw
cached job inventory."""
import json
import os
import pathlib
import re
import subprocess
import sys
import time
from unittest.mock import patch
from types import SimpleNamespace

from paymenter_backups import discovery, engine
from paymenter_backups.common import BackupError

from private_fixture import PrivateFixture


class DiscoveryTests(PrivateFixture):
    def test_suggested_cron_jobs_preserve_percent_and_backslash_paths(self):
        # Cron processes escapes before the shell, without honoring shell quotes.
        def cron_command(line):
            def translate(match):
                value = match.group()
                self.assertNotEqual(value, '%', 'cron would split the command into stdin')
                return '%' if value == r'\%' else value
            return re.sub(r'\\.|%', translate, line.split(' ', 5)[5])

        for index, names in enumerate((('app%site', 'private', 'hosting'),
                                       ('app', 'private%archive', 'hosting'),
                                       ('app', 'private', 'hosting%php'),
                                       (r"app\%site'", r'private\\%archive', r'hosting\%php'),
                                       ('%app%', '%private%', '%hosting%'))):
            with self.subTest(names=names):
                base = self.base / str(index)
                app, private, hosting = (base / name for name in names)
                for directory in (app, private, hosting):
                    directory.mkdir(parents=True)
                php = hosting / 'php'
                receipt = hosting / 'arguments.json'
                php.write_text('#!' + sys.executable + '\nimport json, pathlib, sys\n'
                               "pathlib.Path(__file__).with_name('arguments.json').write_text(json.dumps(sys.argv[1:]))\n")
                php.chmod(0o700)
                state = SimpleNamespace(app=app, root=private)
                for kind, line in discovery.suggestions(state, {'tools': {'php': str(php)}}).items():
                    shell = cron_command(line)
                    result = subprocess.run(['/bin/sh', '-c', shell], check=False, timeout=5)
                    self.assertEqual(result.returncode, 0)
                    expected = [str(app / 'artisan'), 'schedule:run'] if kind == 'scheduler' else [str(app / 'artisan'), 'queue:work', '--stop-when-empty', '--max-time=50']
                    self.assertEqual(json.loads(receipt.read_text()), expected)
                    item = discovery.parse(line, app)
                    self.assertEqual(item['lock'], str(private / ('scheduler.lock' if kind == 'scheduler' else 'queue.lock')))
                    self.assertEqual(item['coordination'], 'coordinated')
                    self.assertEqual(discovery.parse(item['command'], app, cron=False), item)

    def test_diagnostic_output_is_bounded_and_never_cached_raw(self):
        self.envelope['tools']['crontab'] = self.script('large-crontab', "print('secret-canary' * 30000)")
        value = discovery.discover(self.state, self.envelope)
        self.assertEqual(value['error'], 'job-discovery-incomplete')
        self.assertNotIn('secret-canary', json.dumps(value))

    def test_capture_admission_rediscovers_and_never_uses_stale_cache(self):
        self.settings['mode'] = 'full-quiesced'
        with patch.object(discovery, 'discover', return_value={'state': 'failed', 'error': 'job-discovery-incomplete', 'items': []}) as fresh, patch.object(discovery, 'cached', return_value=self.inventory()) as cache, patch('paymenter_backups.engine.billing_admission'), patch('paymenter_backups.engine.schedule_admission'):
            with self.assertRaisesRegex(BackupError, 'job-discovery-incomplete'):
                engine.capture(self.state, self.envelope)
            fresh.assert_called_once()
            cache.assert_not_called()
        self.assertEqual(self.state.journals(), [])

    def test_expanded_locks_shell_wrappers_redirects_force_and_secret_canaries_refuse(self):
        valid = discovery.suggestions(self.state, self.envelope)['scheduler']
        invalid = (valid.replace('scheduler.lock', '$LOCK'), valid.replace(self.envelope['tools']['php'], '/opt/$SECRET/php'),
                   valid.replace(self.envelope['tools']['php'], '/opt/`secret`/php'), valid.replace('/dev/null', '/tmp/output'),
                   valid.replace('schedule:run', 'queue:work --force --password=secret-canary'),
                   valid + ' &', valid.replace('/usr/bin/flock', '/bin/sh -c /usr/bin/flock'))
        for line in invalid:
            with self.subTest(line=line), self.assertRaises(BackupError):
                discovery.parse(line, self.app)
            row = discovery.record(line, self.app, 'crontab', 'line 1')
            self.assertNotIn('secret-canary', json.dumps(row))
            self.assertEqual(row['command'], '')


class LoginTests(PrivateFixture):
    """The user manager comes with a login and goes soon after it. Each step is what one read of it finds."""
    WORKER = 'site-worker.service'

    def discover(self, *steps, missing_runtime=False):
        folder = self.base / 'run-user' / str(os.getuid())
        if not missing_runtime:
            folder.mkdir(parents=True, mode=0o700, exist_ok=True)
        left = self.base / 'steps.json'
        left.write_text(json.dumps([dict(dict(load='loaded', invocation='1', reads=False), **step) for step in steps]))
        self.envelope['tools']['systemctl'] = self.script('systemctl', f'''
import json, pathlib, sys
args, left = sys.argv[1:], pathlib.Path({str(left)!r})
steps = json.loads(left.read_text())
if {missing_runtime!r} and 'list-units' in args:
    print(json.dumps([{{'unit': 'user@{os.getuid()}.service', 'active': 'active'}}]))
elif 'show' in args and '--all' in args and '--system' in args:
    print('Id=user@{os.getuid()}.service\\nLoadState=loaded\\nExecStart=/lib/systemd/systemd --user')
elif '--user' in args:
    if not steps[0]['reads']:
        # One failed list is asked for twice: as JSON, then as a plain table.
        if '--output=json' not in args:
            left.write_text(json.dumps(steps[1:] or steps))
        sys.exit(1)
    if 'show' in args:
        print('Id={self.WORKER}\\nLoadState=loaded\\nRestart=always\\nWorkingDirectory={self.app}')
        print('ExecStart={{ path=/usr/bin/php ; argv[]=/usr/bin/php {self.app}/artisan queue:work ; ignore_errors=no ; }}')
    else:
        print(json.dumps([{{'unit': {self.WORKER!r}, 'active': 'active'}}] if 'list-units' in args else []))
elif 'show' in args:
    # Asked after a failed read, so this is the step that follows it.
    if steps[0]['state'] is None:
        sys.exit(1)
    print('LoadState=' + steps[0]['load'] + '\\nActiveState=' + steps[0]['state'] + '\\nInvocationID=' + steps[0]['invocation'])
else:
    print('[]')
''')
        # Only the folder that a login makes is moved; the clock passes the five seconds without waiting for them.
        paths = SimpleNamespace(Path=lambda value: folder.parent if str(value) == '/run/user' else pathlib.Path(value))
        clock = iter(range(1000))
        with patch.object(discovery, 'pathlib', paths), patch.object(discovery, 'time', SimpleNamespace(
                time=time.time, sleep=lambda seconds: None, monotonic=lambda: next(clock) / 8)):
            value = discovery.discover(self.state, self.envelope)
        self.assertLessEqual(next(clock) / 8, 5.5)
        return value['error'], [(item['label'], item['coordination']) for item in value['items']]

    def test_a_login_that_begins_or_ends_during_the_check_is_no_failure(self):
        worker = [(self.WORKER, 'continuous')]
        on = dict(state='active', reads=True)
        for name, steps, jobs in (
                ('stays', [on], worker),
                ('ended', [dict(state='active'), dict(state='inactive')], []),
                ('ended after its manager broke', [dict(state='active'), dict(state='failed')], []),
                ('still stopping', [dict(state='active'), dict(state='deactivating'), dict(state='deactivating'), dict(state='inactive')], []),
                ('starting', [dict(state='activating'), dict(state='activating'), dict(state='activating'), on], worker),
                ('ended and begun again', [dict(state='active'), dict(state='active', invocation='2'), dict(on, invocation='3')], worker)):
            with self.subTest(name):
                self.assertEqual(self.discover(*steps), (None, jobs))

    def test_a_user_manager_that_is_there_and_cannot_be_read_still_refuses(self):
        for name, step in (('running', dict(state='active')), ('never ready', dict(state='activating')),
                           ('never gone', dict(state='deactivating')), ('unknown', dict(state=None)),
                           ('not run by the system manager', dict(state='inactive', load='not-found'))):
            with self.subTest(name):
                self.assertEqual(self.discover(step), ('job-discovery-incomplete', []))

    def test_missing_runtime_alone_cannot_clear_a_listed_manager(self):
        self.assertEqual(self.discover(dict(state='active'), missing_runtime=True), ('job-discovery-incomplete', []))
        self.assertEqual(self.discover(dict(state='inactive'), missing_runtime=True), (None, []))
