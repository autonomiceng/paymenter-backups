"""A refusal names what failed and never carries a secret: no child output, driver detail or code-shaped value."""
import json
import os
import pathlib
import shutil
import subprocess
import unittest

from paymenter_backups import engine
from paymenter_backups.common import BackupError

from private_fixture import PrivateFixture


class ToolTests(PrivateFixture):
    def test_failed_capture_tool_names_program_without_child_stderr(self):
        binary = self.script('failed-dump', 'import sys\nsys.stderr.write("secret-canary")\nsys.exit(2)')
        with self.assertRaises(BackupError) as refused:
            engine.run_tool('dump', [binary], 2)
        self.assertEqual((refused.exception.code, refused.exception.field), ('child-failed', 'dump'))
        self.assertEqual(refused.exception.detail, {'tool': 'dump'})
        self.assertNotIn('secret-canary', str(refused.exception))


ROOT = pathlib.Path(__file__).resolve().parents[1]
PHP = os.environ.get('PAYMENTER_BACKUPS_TEST_PHP') or shutil.which('php')


@unittest.skipUnless(PHP, 'PHP required for administrator message contracts')
class EmittedMessageTests(unittest.TestCase):
    def messages(self, codes):
        script = r'''
require $argv[1];
$result = [];
foreach (json_decode(stream_get_contents(STDIN), true) as $code) {
    $result[$code] = [\Paymenter\Extensions\Others\Backups\Messages\Codes::known($code),
                      \Paymenter\Extensions\Others\Backups\Messages\Codes::error($code)];
}
echo json_encode($result, JSON_THROW_ON_ERROR);
'''
        result = subprocess.run([PHP, '-r', script, str(ROOT / 'extension/Backups/Messages/Codes.php')],
                                input=json.dumps(sorted(codes)).encode(), capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout.decode() + result.stderr.decode())
        return json.loads(result.stdout)

    def test_unknown_errors_never_echo_driver_details_or_code_shaped_secrets(self):
        secrets = ('fake-secret-that-matches-code-pattern', 'fixture@example.test password=secret',
                   '/private/app/credentials.json', '<script>alert(1)</script>')
        for code, (known, text) in self.messages(secrets).items():
            self.assertFalse(known)
            self.assertNotIn(code, text)
            self.assertIn('unrecognized error', text)


if __name__ == '__main__':
    unittest.main()
