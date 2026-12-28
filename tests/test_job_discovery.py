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
    WORKER = 'site-worker.service'

    def discover(self, *steps, missing_runtime=False):
        folder = self.base / 'run-user' / str(os.getuid())
        if not missing_runtime:
            folder.mkdir(parents=True, mode=0o700, exist_ok=True)
        timeline = self.base / 'steps.json'
        # Advance to the next snapshot on each identity check, or mid-list for a replacement.
        timeline.write_text(json.dumps([steps[0], *steps]))
        self.envelope['tools']['systemctl'] = self.script('systemctl', f'''
import json, pathlib, sys
args, timeline = sys.argv[1:], pathlib.Path({str(timeline)!r})
steps = json.loads(timeline.read_text())
step = steps[0]
if any('InvocationID' in arg for arg in args):
    assert '--system' in args and '--all' in args and 'Job' in ''.join(args)
    assert args[-1] == 'user@{os.getuid()}.service'
    steps = steps[1:] or steps
    timeline.write_text(json.dumps(steps))
    step = steps[0]
    if step['state'] is None:
        sys.exit(1)
    print('LoadState=' + step.get('load', 'loaded') + '\\nActiveState=' + step['state'])
    print('InvocationID=' + step.get('invocation', '1') * 32)
    if step.get('job', '') is not None:
        print('Job=' + step.get('job', ''))
elif '--system' in args and step.get('load') == 'masked' and step['state'] == 'active':
    unit = 'user@{os.getuid()}.service'
    if 'list-units' in args:
        print(json.dumps([{{'unit': unit, 'load': 'masked', 'active': 'active'}}]))
    elif 'show' in args:
        print('Id=' + unit + '\\nLoadState=masked')
    else:
        print('[]')
elif step.get('manager', '--user') in args:
    if not step.get('reads'):
        sys.exit(1)
    if 'show' in args:
        if '--system' in args:
            print('User={os.getuid()}')
        print('Id={self.WORKER}\\nLoadState=loaded\\nRestart=always\\nWorkingDirectory={self.app}')
        print('ExecStart={{ path=/usr/bin/php ; argv[]=/usr/bin/php {self.app}/artisan queue:work ; ignore_errors=no ; }}')
    elif 'list-units' in args and step.get('worker'):
        print(json.dumps([{{'unit': {self.WORKER!r}, 'load': 'loaded', 'active': 'active'}}]))
    elif 'list-unit-files' in args:
        # A replacement can start a disabled worker after the list of running units.
        if step.get('replace'):
            timeline.write_text(json.dumps(steps[1:]))
        print(json.dumps([{{'unit_file': {self.WORKER!r}, 'state': 'disabled'}}]))
    else:
        print('[]')
else:
    print('[]')
''')
        paths = SimpleNamespace(Path=lambda value: folder.parent if str(value) == '/run/user' else pathlib.Path(value))
        clock = iter(range(1000))
        with patch.object(discovery, 'pathlib', paths), patch.object(discovery, 'time', SimpleNamespace(
                time=time.time, sleep=lambda seconds: None, monotonic=lambda: next(clock) / 6)):
            value = discovery.discover(self.state, self.envelope)
        self.assertLessEqual(next(clock) / 6, 5.5)
        return value['error'], [(item['label'], item['coordination']) for item in value['items']]

    def test_a_host_without_a_system_manager_needs_only_cron(self):
        with patch.object(pathlib.Path, 'exists', return_value=False), patch.object(discovery, 'run') as run:
            self.assertEqual(discovery.systemd(self.app, {}), [])
        run.assert_not_called()

    def test_a_login_that_begins_or_ends_during_the_check_is_no_failure(self):
        worker = [(self.WORKER, 'continuous')]
        on = dict(state='active', reads=True, worker=True)
        unreadable = dict(state='active')
        off = dict(state='inactive')
        for name, steps, jobs in (
                ('stays', [on], worker),
                ('ended', [unreadable, off], []),
                ('failed', [unreadable, dict(state='failed')], []),
                ('still stopping', [unreadable, dict(state='deactivating'), off], []),
                ('starting', [dict(state='activating'), on], worker),
                ('queued start', [dict(off, job='42'), on], worker),
                ('login during system inventory', [off, on], worker),
                ('replaced after a failed list', [unreadable, dict(on, invocation='2')], worker)):
            with self.subTest(name):
                self.assertEqual(self.discover(*steps), (None, jobs))

    def test_successful_lists_from_different_logins_must_be_discarded(self):
        old = dict(state='active', reads=True, replace=True)
        new = dict(state='active', invocation='2', reads=True, worker=True)
        self.assertEqual(self.discover(old, new), (None, [(self.WORKER, 'continuous')]))

    def test_a_stopped_user_manager_leaves_system_jobs_to_check(self):
        for state, load in (('inactive', 'masked'), ('inactive', 'not-found'), ('failed', 'masked'),
                            ('inactive', 'bad-setting'), ('inactive', 'error')):
            with self.subTest(state=state, load=load):
                stopped = dict(load=load, state=state, invocation='', manager='--system', reads=True, worker=True)
                self.assertEqual(self.discover(stopped, missing_runtime=True), (None, [(self.WORKER, 'continuous')]))

    def test_masking_a_running_manager_does_not_stop_its_workers(self):
        running = dict(load='masked', state='active')
        for worker in (False, True):
            with self.subTest(worker=worker):
                expected = [(self.WORKER, 'continuous')] if worker else []
                self.assertEqual(self.discover(dict(running, reads=True, worker=worker)), (None, expected))
        self.assertEqual(self.discover(running), ('job-discovery-incomplete', []))

    def test_a_user_manager_that_never_settles_or_cannot_be_read_still_refuses(self):
        for step in (dict(state='active'), dict(state='activating'), dict(state='deactivating'),
                     dict(state='inactive', job='42'), dict(state='inactive', job=None),
                     dict(state='active', reads=True, invocation=''), dict(state=None),
                     dict(state='inactive', load='unknown'), dict(state='inactive', load='masked', job='42')):
            with self.subTest(step=step):
                self.assertEqual(self.discover(step), ('job-discovery-incomplete', []))

    def test_missing_runtime_and_an_empty_system_list_do_not_prove_the_manager_is_gone(self):
        self.assertEqual(self.discover(dict(state='active'), missing_runtime=True), ('job-discovery-incomplete', []))
        self.assertEqual(self.discover(dict(state='inactive'), missing_runtime=True), (None, []))
