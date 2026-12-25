"""Merged engine/encryption bridge contracts using private synthetic credentials."""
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

from paymenter_backups import cli, config, engine, key_cli, tools
from paymenter_backups.common import BackupError, State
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

    def test_mariadb_bridge_envelope_reaches_inventory(self):
        environment = dict(os.environ, FIXTURE_DB_DRIVER='mariadb')
        envelope = self.call('read-settings', env=environment)
        self.assertEqual(envelope['database'], {
            'driver': 'mariadb', 'host': '127.0.0.1', 'port': 3306,
            'socket': '', 'name': 'fixture', 'user': 'fixture', 'password': 'fake-db-secret',
        })
        defaults = self.base / 'mariadb-client.cnf'
        engine.defaults_file(defaults, envelope['database'])
        output = b'tables\t0\nroutines\t0\nevents\t0\ntriggers\t0\nGRANT SELECT'
        with patch.object(engine, 'run_tool', return_value=output) as run_tool:
            result = engine.inventory(envelope, defaults, 5, None)
        self.assertEqual(result['counts'], {'tables': 0, 'routines': 0, 'events': 0, 'triggers': 0})
        self.assertEqual(run_tool.call_args.args[1][-1], 'fixture')

    def test_recovery_key_export_and_key_lifecycle_do_not_require_billing_row(self):
        from paymenter_backups.cli import parser
        app = self.base / 'app'
        (app / 'public').mkdir(parents=True)
        state = State(app, self.private)
        output_directory = self.base / 'export'
        output_directory.mkdir(mode=0o700)
        output = output_directory / 'recovery-key.json'
        pending = self.call('archive-key-import', {
            'passphrase': archive_keys.SECRET, 'fingerprint': archive_keys.PARAMETERS})
        missing_billing = dict(os.environ, FIXTURE_MISSING_BILLING='1')
        calls = []

        def bridge(_args, verb, payload=None):
            calls.append(verb)
            result = self.call(verb, payload, check=False, env=missing_billing)
            if result.returncode:
                raise BackupError(json.loads(result.stderr)['error'])
            return json.loads(result.stdout)

        args = parser().parse_args(['--app', str(app), '--private-root', str(self.private),
                                   'recovery-key', 'export', '--output', str(output)])
        result = key_cli.dispatch(args, state, bridge, lambda: {})
        self.assertEqual(calls, ['document-roots', 'archive-key-export'])
        self.assertEqual(result, {'exported': True, 'fingerprint': pending['fingerprint']})
        self.assertNotIn(archive_keys.SECRET, json.dumps(result))
        record = json.loads(output.read_text())
        self.assertEqual(record['secret'], archive_keys.SECRET)
        self.assertEqual(record['parameters'], archive_keys.PARAMETERS)
        self.assertEqual(record['installation_uuid'], state.uuid)
        self.assertEqual(output.stat().st_mode & 0o777, 0o600)
        self.assertEqual(bridge(None, 'archive-key-status')['state'], 'pending')
        self.assertEqual(bridge(None, 'archive-key-reveal', {'fingerprint': pending['fingerprint']})['secret'], archive_keys.SECRET)
        self.assertEqual(bridge(None, 'archive-key-acknowledge', {
            'fingerprint': pending['fingerprint']})['state'], 'active')
        rotated = bridge(None, 'archive-key-generate')
        self.assertEqual(rotated['state'], 'pending')
        bridge(None, 'archive-key-discard-pending')
        self.assertEqual(bridge(None, 'credentials-rewrap'), {'ok': True})
        for verb in ('read', 'read-settings'):
            with self.subTest(verb=verb), self.assertRaisesRegex(BackupError, 'billing-settings-unreadable'):
                bridge(None, verb)

    def test_settings_read_never_constructs_encrypter_or_reads_corrupt_archive_store(self):
        self.call('archive-key-generate')
        self.call('fixture-corrupt-namespace', {'change': 'type'})
        credential_file = self.private / 'credentials.json'
        before = credential_file.read_bytes()
        envelope = self.call('read-settings', env=dict(os.environ, FIXTURE_REFUSE_ENCRYPTER='1'))
        self.assertEqual(envelope['credentials'], [])  # Empty PHP array on the private pipe.
        self.assertEqual(envelope['archive_encryption_credentials'], [])
        self.assertIn('stores', envelope['framework'])
        self.assertEqual(envelope['tools']['gpg'], '')
        self.assertEqual(credential_file.read_bytes(), before)
        refused = self.call('credentials-write', {'access_key': 'fake', 'secret_key': 'fake'}, check=False)
        self.assertEqual(json.loads(refused.stderr), {'error': 'credentials-unreadable'})
        self.assertEqual(credential_file.read_bytes(), before)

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

    def test_empty_key_map_serialization_survives_combined_credential_write(self):
        self.call('archive-key-generate')
        self.call('archive-key-discard-pending')
        self.call('credentials-write', {'access_key': 'fake', 'secret_key': 'fake'})
        self.assertEqual(self.saved()['archive_encryption']['keys'], {})
        self.call('archive-key-generate')
        self.assertEqual(self.call('archive-key-status')['state'], 'pending')

    def row(self, name):
        """The environment for a database whose credentials_file row is name, or that has none."""
        return dict(os.environ, **({'FIXTURE_CREDENTIALS_ROW': name} if name else {}))

    def save_keys(self, row, keys):
        """One Save's key switch: the bridge stages under the held lock, the row names the copy, the rest is swept."""
        descriptor = os.open(self.private / 'credentials.lock', os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            result = subprocess.run([PHP, str(self.runner), str(ROOT), str(self.private), 'credentials-stage', str(descriptor)],
                                    input=json.dumps(keys).encode(), capture_output=True, timeout=15,
                                    pass_fds=(descriptor,), env=self.row(row))
            if result.returncode == 0:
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
        first = json.loads(self.save_keys(None, keys).stdout)['name']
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

    def test_combined_write_obeys_same_namespace_flock(self):
        self.call('archive-key-generate')
        namespace = self.saved()['archive_encryption']
        with (self.private / 'credentials.lock').open('r+b') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            process = subprocess.Popen([PHP, str(self.runner), str(ROOT), str(self.private), 'credentials-write'],
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                process.stdin.write(json.dumps({'access_key': 'fake', 'secret_key': 'fake'}).encode())
                process.stdin.flush()
                with self.assertRaises(subprocess.TimeoutExpired):
                    process.wait(timeout=0.15)
                fcntl.flock(lock, fcntl.LOCK_UN)
                output, error = process.communicate(timeout=10)
                self.assertEqual(process.returncode, 0, error)
                self.assertEqual(json.loads(output), {'ok': True, 'name': 'credentials.json'})
            finally:
                if process.poll() is None:
                    process.kill()
                process.communicate()
        self.assertEqual(self.saved()['archive_encryption'], namespace)


@unittest.skipUnless(PHP, 'PHP required for Runtime API')
class MergedRuntimeTests(unittest.TestCase):
    def test_combined_save_and_encryption_methods_share_validated_runtime(self):
        with tempfile.TemporaryDirectory(prefix='backups-merged-runtime-') as temporary:
            base = pathlib.Path(temporary)
            app = base / 'app'
            app.mkdir()
            private = base / 'private'
            private.mkdir(mode=0o700)
            source = archive_keys.PHP_RUNTIME.replace(
                "namespace Illuminate\\Support\\Facades {",
                "namespace Paymenter\\Extensions\\Others\\Backups { function posix_geteuid() { return getmyuid(); } }\n"
                "namespace Illuminate\\Support\\Facades {")
            source = source.replace(
                "public static function where(...$args) { return new self; }",
                "public static function __callStatic($name, $args) { return new self; }")
            source = source.replace(
                "public function where($key, $value) { $this->key = $value; return $this; }",
                "public function __call($name, $args) { if ($name === 'where') { $this->key = $args[1]; } return $this; }")
            combined = r'''
    \Symfony\Component\Process\Process::$success = true;
    \Symfony\Component\Process\Process::$response = ['updated' => true, 'credentials_updated' => true];
    $result['saved'] = \Paymenter\Extensions\Others\Backups\Runtime::saveConfiguration([], [
        'access_key' => 'fake', 'secret_key' => ' fake secret ',
    ]);
    $result['combined'] = array_values(array_filter(\Symfony\Component\Process\Process::$calls,
        static fn ($entry) => array_slice($entry[0], -2) === ['config', 'set']));
    \Symfony\Component\Process\Process::$response = ['timezone' => 'UTC'];
    $result['schedule'] = \Paymenter\Extensions\Others\Backups\Runtime::command(['schedule', 'show']);
    $result['schedule-call'] = end(\Symfony\Component\Process\Process::$calls);
'''
            source = source.replace('    echo json_encode($result);', combined + '    echo json_encode($result);')
            script = base / 'runtime.php'
            script.write_text(source)
            process = subprocess.run([PHP, str(script), str(ROOT), str(app), str(private)],
                                     capture_output=True, timeout=10)
            self.assertEqual(process.returncode, 0, process.stderr.decode() + process.stdout.decode())
            result = json.loads(process.stdout)
            self.assertEqual(result['generated']['state'], 'pending')
            self.assertEqual(result['generic-command'], 'sensitive-command-refused')
            self.assertEqual(result['saved'], {'updated': True, 'credentials_updated': True})
            self.assertEqual(len(result['combined']), 1)
            combined_input = json.loads(result['combined'][0][1])
            self.assertEqual(combined_input['settings'], {})
            self.assertEqual(combined_input['credentials'], {'access_key': 'fake', 'secret_key': ' fake secret '})
            self.assertEqual(combined_input['_actor'], 42)
            self.assertEqual(combined_input['_database_connection']['connection']['driver'], 'mysql')
            self.assertEqual(result['schedule'], {'timezone': 'UTC'})
            self.assertIn('--database-connection-stdin', result['schedule-call'][0])
            self.assertEqual(json.loads(result['schedule-call'][1])['_database_connection']['connection']['driver'], 'mysql')


class MergedConfigurationTests(unittest.TestCase):
    def test_encrypted_upload_without_bucket_needs_configuration_not_plaintext_consent(self):
        value = dict(config.DEFAULTS, upload_s3=True,
                     s3_encryption=True, plaintext_offsite_acknowledged=False)
        config.normalize(value)
        with self.assertRaises(BackupError) as refused:
            config.validate({'settings': value})
        self.assertEqual(refused.exception.code, 'remote-configuration-required')
        self.assertEqual(refused.exception.field, 's3_bucket')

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

    def test_secret_redaction_covers_both_merged_encryption_namespaces(self):
        secret_names = ('archive_encryption', 'archive_encryption_credentials', 'passphrase',
                        'secret', 'recovery_key', 'recovery_secret')
        value = {'nested': [{name: 'fixture-secret' for name in secret_names}], 'state': 'pending'}
        redacted = config.redact(value)
        self.assertNotIn('fixture-secret', json.dumps(redacted))
        self.assertEqual(redacted['state'], 'pending')


if __name__ == '__main__':
    unittest.main()
