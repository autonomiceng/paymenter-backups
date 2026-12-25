"""Suggested cron lines run as written, a refused line never carries its text, and capture never trusts a stale or raw
cached job inventory."""
import json
import re
import subprocess
import sys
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
