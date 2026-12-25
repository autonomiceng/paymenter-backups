"""Off-site settings: new S3 keys keep the archive key, also after a database restore, a bad write changes nothing,
plaintext uploads need consent given with the change, S3 needs TLS and secrets are redacted."""
import fcntl
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from paymenter_backups import cli, config, tools
from paymenter_backups.common import BackupError
import test_archive_keys as archive_keys

ROOT = pathlib.Path(__file__).resolve().parents[1]
PHP = os.environ.get('PAYMENTER_BACKUPS_TEST_PHP') or shutil.which('php')


@unittest.skipUnless(PHP, 'PHP required for bridge transactions')
class MergedBridgeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='backups-merged-bridge-')
        self.addCleanup(temporary.cleanup)
        self.base = pathlib.Path(temporary.name)
        self.private = self.base / 'private'
        self.private.mkdir(mode=0o700)
        self.runner = self.base / 'transaction.php'
        bridge = (ROOT / 'extension/Backups/bridge.php').read_text()
        # Include privacy and billing dispatch, not just credential transactions:
        # export must exercise the PHP branch that once required cronjob_time.
        transaction = bridge[bridge.index("    if ($verb === 'document-roots') {"):bridge.index('} catch (Throwable $error) {\n    $safe =')]
        harness = archive_keys.HARNESS.replace(
            "require $argv[1] . '/extension/Backups/ArchiveEncryption.php';",
            "require $argv[1] . '/extension/Backups/ArchiveEncryption.php';\n"
            "require $argv[1] . '/extension/Backups/FrameworkStores.php';\n"
            r"use Paymenter\Extensions\Others\Backups\FrameworkStores;")
        harness = harness.replace('public function __construct(private string $key, string $cipher) {}',
                                  "public function __construct(private string $key, string $cipher) {\n"
                                  "if (getenv('FIXTURE_REFUSE_ENCRYPTER')) { throw new RuntimeException('encrypter-constructed'); }\n}")
        prelude = (
            "$frameworkContext = null;\n"
            "$base = $identity['app'] ?? $argv[1];\n"
            "$db = ['driver' => getenv('FIXTURE_DB_DRIVER') ?: 'mysql', 'host' => '127.0.0.1', 'port' => 3306, 'unix_socket' => '', 'database' => 'fixture', 'username' => 'fixture', 'password' => 'fake-db-secret'];\n"
            "$settings = json_decode(" + json.dumps(json.dumps(config.DEFAULTS)) + ", true);\n"
            "$extension = ['id' => 1, 'enabled' => true];\n"
            "$morph = 'extension';\n"
            "$prefix = '';\n"
            "$readPayload = static function (string $errorCode = 'credentials-invalid'): array {\n"
            "    $bytes = stream_get_contents(STDIN, 65537);\n"
            "    if (strlen($bytes) > 65536) { throw new RuntimeException($errorCode); }\n"
            "    try { $value = json_decode($bytes === '' ? '{}' : $bytes, true, 16, JSON_THROW_ON_ERROR); }\n"
            "    catch (Throwable $error) { throw new RuntimeException($errorCode); }\n"
            "    if (!is_array($value)) { throw new RuntimeException($errorCode); }\n"
            "    return $value;\n"
            "};\n"
            "$pdo = new class {\n"
            "    public function prepare(string $query): object {\n"
            "        return new class {\n"
            "            public function execute(array $values): bool { return true; }\n"
            "            public function fetchColumn(): mixed { return getenv('FIXTURE_CREDENTIALS_ROW') ?: false; }\n"
            "        };\n"
            "    }\n"
            "    public function query(string $query): object {\n"
            "        return new class {\n"
            "            public function fetchAll(int $mode): array {\n"
            "                $rows = ['app_url' => 'https://example.test', 'timezone' => 'UTC'];\n"
            "                if (!getenv('FIXTURE_MISSING_BILLING')) { $rows['cronjob_time'] = '02:00'; }\n"
            "                return $rows;\n"
            "            }\n"
            "        };\n"
            "    }\n"
            "};\n")
        self.runner.write_text(harness.replace('__TRANSACTION__', prelude + transaction))

    def call(self, verb, value=None, check=True, env=None):
        result = subprocess.run([PHP, str(self.runner), str(ROOT), str(self.private), verb],
                                input=json.dumps(value or {}).encode(), capture_output=True,
                                timeout=15, env=env)
        if check:
            self.assertEqual(result.returncode, 0, result.stderr.decode())
            return json.loads(result.stdout)
        return result

    def saved(self):
        return self.call('fixture-read')

    def test_s3_write_preserves_archive_records(self):
        self.call('archive-key-generate')
        namespace = self.saved()['archive_encryption']
        s3 = {'access_key': 'fake-new', 'secret_key': ' fake secret ', 'session_token': 'fake-token'}
        self.call('fixture-store', {'values': dict(s3, archive_encryption=namespace)})
        self.assertEqual(self.call('read')['credentials'], s3)
        credential_file = self.private / 'credentials.json'
        before = credential_file.read_bytes()
        failed = self.call('credentials-write', {'access_key': 'bad-new', 'secret_key': ''}, check=False)
        self.assertEqual(json.loads(failed.stderr), {'error': 'credentials-invalid'})
        self.assertEqual(credential_file.read_bytes(), before)
        self.call('credentials-write', {'access_key': 'fake-next', 'secret_key': 'fake-next'})
        self.assertEqual(self.saved(), {'access_key': 'fake-next', 'secret_key': 'fake-next', 'archive_encryption': namespace})

    def row(self, name):
        """The environment for a database whose credentials_file row is name, or that has none."""
        return dict(os.environ, **({'FIXTURE_CREDENTIALS_ROW': name} if name else {}))

    def save_keys(self, row, keys, sweep=True):
        """One Save's key switch: the bridge stages under the held lock, the row names the copy, the rest is swept."""
        descriptor = os.open(self.private / 'credentials.lock', os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            result = subprocess.run([PHP, str(self.runner), str(ROOT), str(self.private), 'credentials-stage', str(descriptor)],
                                    input=json.dumps(keys).encode(), capture_output=True, timeout=15,
                                    pass_fds=(descriptor,), env=self.row(row))
            if result.returncode == 0 and sweep:
                cli.remove_unnamed_credentials(SimpleNamespace(root=self.private), json.loads(result.stdout)['name'])
        finally:
            os.close(descriptor)
        return result

    def key_files(self):
        return sorted(path.name for path in self.private.glob('credentials*.json'))

    def test_a_restored_database_never_saves_over_the_recovery_keys(self):
        self.call('credentials-write', {'access_key': 'fake-access', 'secret_key': 'fake-secret'})
        pending = self.call('archive-key-generate')
        keys = {'access_key': 'fake-access-2', 'secret_key': 'fake-secret-2'}
        # A Save that dies after its commit leaves the old file beside the one its row names.
        first = json.loads(self.save_keys(None, keys, sweep=False).stdout)['name']
        self.assertEqual(self.key_files(), sorted((first, 'credentials.json')))
        self.assertEqual(self.call('read', env=self.row(first))['credentials'], keys)
        self.save_keys(first, keys)
        # The first pointer restored, then a database from before any switch.
        for restored in (first, None):
            with self.subTest(restored=restored):
                saved = self.save_keys(restored, keys)
                self.assertEqual(saved.returncode, 0, saved.stderr.decode())
                exported = self.call('archive-key-export', env=self.row(json.loads(saved.stdout)['name']), check=False)
                self.assertEqual(exported.returncode, 0, exported.stderr.decode())
                self.assertEqual(json.loads(exported.stdout)['fingerprint'], pending['fingerprint'])
        # With the named file gone and two others left, nothing is staged or swept.
        [kept] = self.key_files()
        (self.private / ('credentials-' + 'e' * 32 + '.json')).write_bytes((self.private / kept).read_bytes())
        before = self.key_files()
        refused = self.save_keys(first, keys)
        self.assertEqual(json.loads(refused.stderr), {'error': 'credentials-file-ambiguous'})
        self.assertEqual(self.key_files(), before)
        self.assertEqual(json.loads(self.call('read', env=self.row(first), check=False).stderr), {'error': 'credentials-file-ambiguous'})

    def test_a_fresh_install_without_its_folder_reads_no_keys(self):
        self.private.rename(self.private.with_name('elsewhere'))
        self.assertEqual(self.call('read')['credentials'], [])


class MergedConfigurationTests(unittest.TestCase):
    def test_plaintext_consent_is_required_only_for_plaintext_uploads(self):
        reports = {name: {'configured': '', 'resolved': '/fixture/' + name, 'ok': True, 'code': None}
                   for name in tools.CANDIDATES}
        for upload, encryption, consent in ((False, False, False), (True, True, False),
                                            (True, False, True), (True, False, False)):
            value = dict(config.DEFAULTS, upload_s3=upload,
                         s3_encryption=encryption, plaintext_offsite_acknowledged=consent, s3_bucket='fixture')
            config.normalize(value)
            with self.subTest(upload=upload, encryption=encryption, consent=consent), patch.object(tools, 'checks', return_value=reports):
                if upload and not encryption and not consent:
                    with self.assertRaisesRegex(BackupError, 'plaintext-offsite-acknowledgement-required'):
                        config.validate({'settings': value})
                else:
                    config.validate({'settings': value})

    def test_turning_off_encryption_needs_consent_given_with_that_change(self):
        original = {'settings': dict(config.DEFAULTS, upload_s3=True, s3_bucket='fixture', plaintext_offsite_acknowledged=True)}
        with self.assertRaisesRegex(BackupError, 'plaintext-offsite-acknowledgement-required'):
            cli.proposed(None, None, original, {'s3_encryption': False})

    def test_s3_endpoint_must_use_tls(self):
        value = dict(config.DEFAULTS, upload_s3=True, s3_encryption=True, s3_bucket='fixture', s3_endpoint='http://fixture.invalid')
        config.normalize(value)
        with self.assertRaisesRegex(BackupError, 's3-tls-required'):
            config.validate({'settings': value})

    def test_secret_redaction_covers_both_merged_encryption_namespaces(self):
        secret_names = ('archive_encryption', 'archive_encryption_credentials', 'passphrase',
                        'secret', 'recovery_key', 'recovery_secret')
        value = {'nested': [{name: 'fixture-secret' for name in secret_names}], 'state': 'pending'}
        redacted = config.redact(value)
        self.assertNotIn('fixture-secret', json.dumps(redacted))
        self.assertEqual(redacted['state'], 'pending')


if __name__ == '__main__':
    unittest.main()
