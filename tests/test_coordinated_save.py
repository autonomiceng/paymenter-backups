"""Configuration publication uses real shared locks and synthetic private state."""
import contextlib
import copy
import fcntl
import json
import os
import pathlib
import subprocess
import sys
import threading
import time
import types
import unittest
from unittest.mock import patch

from paymenter_backups import cli, config, requests
from paymenter_backups.common import BackupError, atomic_json, read_json
from test_engine_schedules import PHP, ROOT, PrivateFixture


def fixture_bridge(root, envelope, verb='read', value=None, lock_fd=None):
    """The bridge over the fixture rows and key files. A Save stages keys only under credentials.lock."""
    rows = json.loads((root / 'native-rows.json').read_text())['rows']
    if verb == 'credentials-stage':
        assert lock_fd is not None, 'A Save stages keys only under credentials.lock'
        name = 'credentials-' + os.urandom(16).hex() + '.json'
        (root / name).write_text(json.dumps({} if value.get('clear') else value))
        if (root / 'pause-at').exists() and (root / 'pause-at').read_text() == 'after-stage':
            (root / 'paused').write_text('after-stage')
            with (root / 'pause.lock').open('a') as hold:
                fcntl.flock(hold, fcntl.LOCK_EX)
        return {'ok': True, 'name': name}
    envelope = copy.deepcopy(envelope)
    envelope.update(schema_version=1, owner_uid=os.getuid(), private_root=str(root))
    envelope['settings'].update({key: row['value'] for key, row in rows.items() if key != 'credentials_file'})
    keys = root / rows.get('credentials_file', {'value': 'credentials.json'})['value']
    envelope['credentials'] = {} if verb == 'read-settings' or not keys.exists() else json.loads(keys.read_text())
    return envelope


# A Save in its own process, so a test can kill it for real at a point the fixture pauses at.
KILLED_SAVE = r'''
import json, sys, types
from unittest.mock import patch
root, app, private, php, envelope_file, changes = sys.argv[1:]
sys.path[:0] = [root + '/src', root + '/tests']
from paymenter_backups import cli, config
from paymenter_backups.common import State
from test_coordinated_save import fixture_bridge
import pathlib
envelope = json.loads(pathlib.Path(envelope_file).read_text())
bridge = lambda args, verb='read', value=None, lock_fd=None: fixture_bridge(pathlib.Path(private), envelope, verb, value, lock_fd)
args = types.SimpleNamespace(app=app, private_root=private, php=php)
with patch.object(cli, 'bridge', bridge), patch.object(config, 'bridge', bridge), patch.object(cli, 'validate'), patch.object(config, 'validate'):
    cli.set_config(args, State(app, private), json.loads(changes))
'''


class CoordinatedSnapshotTests(PrivateFixture):
    def test_worker_snapshot_waits_for_combined_settings_and_credentials(self):
        args = types.SimpleNamespace(app=str(self.app), private_root=str(self.state.root))
        envelope = copy.deepcopy(self.envelope)
        envelope.update(schema_version=1, owner_uid=os.getuid(), private_root=str(self.state.root))
        envelope['credentials'] = {'access_key': 'fake-old', 'secret_key': 'fake-old'}
        started = threading.Event()
        finished = threading.Event()
        results = []

        def read():
            started.set()
            try:
                results.append(config.load(args))
            except BaseException as error:
                results.append(error)
            finally:
                finished.set()

        with patch.object(config, 'bridge', side_effect=lambda *_: copy.deepcopy(envelope)), patch.object(config, 'validate'):
            with self.state.lock('config.lock'):
                envelope['settings']['s3_bucket'] = 'new-destination'
                reader = threading.Thread(target=read)
                reader.start()
                self.assertTrue(started.wait(1))
                blocked = not finished.wait(0.15)
                envelope['credentials'] = {'access_key': 'fake-new', 'secret_key': 'fake-new'}
            reader.join(3)
        self.assertTrue(blocked, 'Worker read new settings with old credentials while Save was publishing')
        self.assertFalse(reader.is_alive())
        self.assertEqual(len(results), 1)
        self.assertIsInstance(results[0], dict, repr(results[0]))
        self.assertEqual(results[0]['settings']['s3_bucket'], 'new-destination')
        self.assertEqual(results[0]['credentials']['access_key'], 'fake-new')


# Real SettingsWriter and ConfigSetCommand run against an audited JSON model seam.
# This seam deliberately hydrates encrypted as an integer like SQL, and records
# transactions/row-lock reads. Native integration tests exercise Eloquent.
PHP_WRITER = r'''<?php
namespace Illuminate\Console {
    class Command {
        const SUCCESS = 0; const FAILURE = 1;
        public function option($key) {
            foreach (array_slice($GLOBALS['argv'], 1) as $option) {
                if ($option === '--' . $key) { return true; }
                if (str_starts_with($option, '--' . $key . '=')) { return substr($option, strlen($key) + 3); }
            }
            return null;
        }
        public function line($line) { echo $line, "\n"; }
        // Illuminate Command::error uses the styled console output stream.
        public function error($line) { echo "   ERROR  ", $line, "\n"; }
    }
}
namespace Illuminate\Validation {
    class ValidationException extends \RuntimeException {
        public function __construct(public object $validator) { parent::__construct('The given data was invalid.'); }
    }
}
namespace Illuminate\Support\Facades {
    class DB {
        public static bool $active = false;
        public static function purge($name) {}
        public static function transaction($callback) {
            if (self::$active) { return $callback(); }
            $handle = fopen(\fixtureFile(), 'r+b'); flock($handle, LOCK_EX);
            \App\Models\Extension::$data = json_decode(stream_get_contents($handle), true);
            self::$active = true;
            try {
                $result = $callback();
                \fixturePause('in-transaction');
                rewind($handle); ftruncate($handle, 0);
                fwrite($handle, json_encode(\App\Models\Extension::$data)); fflush($handle); fsync($handle);
                \fixturePause('after-commit');
                if (@file_get_contents(dirname(\fixtureFile()) . '/fail-at') === 'after-commit') { throw new \PDOException('fixture lost commit answer'); }
                return $result;
            } finally { self::$active = false; fclose($handle); }
        }
    }
    class Validator {
        public static function make(...$args) {
            return new class($args[0] ?? []) {
                public function __construct(private array $values) {}
                public function validate() {
                    foreach ($this->values as $key => $value) {
                        if ($value === '__fixture_validation_failure__') {
                            throw new \Illuminate\Validation\ValidationException(
                                new \FixtureFailedValidator([$key => ['Integer' => []]])
                            );
                        }
                    }
                }
            };
        }
    }
    class Auth {
        public static int $actor = 0;
        public static function loginUsingId($actor) { self::$actor = $actor; return true; }
        public static function onceUsingId($actor) {
            if ($actor === 13) { throw new \RuntimeException('fixture actor lookup failed'); }
            if ($actor === 15) { self::$actor = $actor; return false; }
            self::$actor = $actor; return true;
        }
        public static function user() { return \Illuminate\Support\Facades\Auth::$actor === 15 ? null : new class { public function hasPermission($permission) { return \Illuminate\Support\Facades\Auth::$actor !== 14; } }; }
    }
}
namespace App\Models {
    class Extension {
        public static array $data;
        public static function where(...$args) { return new static; }
        public function firstOrFail() { return $this; }
        public function settings() { return new Query; }
    }
    class Query {
        private string $key;
        private bool $locked = false;
        public function where($field, $key) { $this->key = $key; return $this; }
        public function lockForUpdate() {
            if (!\Illuminate\Support\Facades\DB::$active) { throw new \RuntimeException('compare-outside-transaction'); }
            $this->locked = true; return $this;
        }
        public function first() {
            if (!$this->locked) { throw new \RuntimeException('compare-without-row-lock'); }
            return isset(Extension::$data['rows'][$this->key]) ? new Row($this->key) : null;
        }
        public function get() {
            if (!$this->locked) { throw new \RuntimeException('snapshot-without-row-lock'); }
            $rows = array_map(static fn ($key) => new Row($key), array_keys(Extension::$data['rows']));
            return new class($rows) {
                public function __construct(private array $rows) {}
                public function all() { return $this->rows; }
            };
        }
        public function updateOrCreate($keys, $attributes) {
            if (($attributes['value'] ?? null) === '__fixture_unexpected_exception__') {
                throw new \LogicException('fixture backend failure');
            }
            $key = $keys['key'];
            $previous = Extension::$data['rows'][$key] ?? ['id' => ++Extension::$data['next_id'], 'key' => $key];
            Extension::$data['rows'][$key] = array_replace($previous, $attributes);
            $row = new Row($key); $row->save(); return $row;
        }
    }
    class Row {
        public function __construct(private string $key) {}
        public function __get($name) { return Extension::$data['rows'][$this->key][$name]; }
        public function getAttributes() { return Extension::$data['rows'][$this->key]; }
        public function refresh() {
            Extension::$data['rows'][$this->key]['encrypted'] = (int) Extension::$data['rows'][$this->key]['encrypted'];
            return $this;
        }
        public function forceFill($values) { Extension::$data['rows'][$this->key] = array_replace(Extension::$data['rows'][$this->key], $values); return $this; }
        public function save() {
            Extension::$data['rows'][$this->key]['updated_at'] = ++Extension::$data['sequence'];
            Extension::$data['audits'][] = ['key' => $this->key, 'actor' => \Illuminate\Support\Facades\Auth::$actor, 'action' => 'save'];
        }
        public function delete() {
            unset(Extension::$data['rows'][$this->key]);
            Extension::$data['audits'][] = ['key' => $this->key, 'actor' => \Illuminate\Support\Facades\Auth::$actor, 'action' => 'delete'];
        }
    }
}
namespace Paymenter\Extensions\Others\Backups {
    if (!function_exists(__NAMESPACE__ . '\\posix_geteuid')) { function posix_geteuid() { return getmyuid(); } }
    if (!function_exists(__NAMESPACE__ . '\\ctype_digit')) { function ctype_digit($value) { return is_string($value) && preg_match('/^[0-9]+$/D', $value) === 1; } }
    class Backups { public function getConfig() { return []; } }
}
namespace {
    class FixtureFailedValidator {
        public function __construct(private array $failed) {}
        public function failed() { return $this->failed; }
    }
    class FixtureConfig {
        private array $values = [];
        public function get($key, $default = null) { return $this->values[$key] ?? $default; }
        public function set($key, $value) { $this->values[$key] = $value; }
    }
    function app($key = null) { static $config; return $config ??= new FixtureConfig; }
    function base_path() { return __DIR__; }
    function config($values) {}
    function fixtureFile() {
        $command = new \Paymenter\Extensions\Others\Backups\ConfigSetCommand;
        return $command->option('coordination-root') . '/native-rows.json';
    }
    // A kill test names a point in pause-at; the writer reports it and waits there to be killed.
    function fixturePause($point) {
        $root = dirname(fixtureFile());
        if (@file_get_contents($root . '/pause-at') !== $point) { return; }
        file_put_contents($root . '/paused', $point);
        flock(fopen($root . '/pause.lock', 'c'), LOCK_EX);
    }
    require __ROOT__ . '/extension/Backups/Settings.php';
    require __ROOT__ . '/extension/Backups/PrivateStore.php';
    require __ROOT__ . '/extension/Backups/SettingsWriter.php';
    require __ROOT__ . '/extension/Backups/ConfigSetCommand.php';
    exit((new \Paymenter\Extensions\Others\Backups\ConfigSetCommand)->handle());
}
'''


SEED = r'''
namespace App\Classes\Extension { abstract class Extension {} }
namespace App\Models {
    class Extension {
        public static function __callStatic($name, $arguments) { return new self; }
        public function __call($name, $arguments) { return $this; }
        public function first() { return $this; }
        public function settings() { return new Rows; }
    }
    class Rows {
        private ?string $key = null;
        public function exists() { return (bool) $GLOBALS['rows']; }
        public function where($column, $key) { $this->key = $key; return $this; }
        public function value($column) { return $GLOBALS['rows'][$this->key] ?? null; }
        public function firstOrCreate($match, $values) {
            if (!array_key_exists($match['key'], $GLOBALS['rows'])) { $GLOBALS['rows'][$match['key']] = $values['value']; }
        }
    }
}
namespace {
    require $argv[1] . '/extension/Backups/Settings.php';
    require $argv[1] . '/extension/Backups/Backups.php';
    $GLOBALS['rows'] = json_decode(stream_get_contents(STDIN), true);
    (new \Paymenter\Extensions\Others\Backups\Backups)->installed();
    echo json_encode($GLOBALS['rows'], JSON_FORCE_OBJECT);
}
'''


def seed_native_rows(rows):
    """Native rows after the extension's real install hook runs on these stored rows."""
    result = subprocess.run([PHP, '-r', SEED, str(ROOT)], input=json.dumps(rows),
                            capture_output=True, text=True, timeout=10, check=True)
    return json.loads(result.stdout)


class NativeSeedTests(unittest.TestCase):
    def test_new_install_seeds_every_key_and_a_reinstall_keeps_stored_rows(self):
        fresh = seed_native_rows({})
        self.assertEqual((fresh['full_schedule'], fresh['database_schedule']), ('off', 'off'))
        # The engine reads the seeded rows exactly as it reads every default.
        seeded, defaults = dict(fresh), dict(config.DEFAULTS)
        config.normalize(seeded)
        config.normalize(defaults)
        self.assertEqual({key: seeded[key] for key in defaults}, defaults)
        current = seed_native_rows({'full_schedule': 'daily'})
        self.assertEqual(current['full_schedule'], 'daily')
        self.assertEqual(set(current), set(fresh))

class CoordinatedSaveTests(PrivateFixture):
    def setUp(self):
        super().setUp()
        import shutil
        self.php = shutil.which('php')
        if not self.php:
            self.fail('PHP is required for the audited configuration writer regression')
        root = pathlib.Path(__file__).resolve().parents[1]
        (self.app / 'artisan').write_text(PHP_WRITER.replace('__ROOT__', json.dumps(str(root))))
        self.rows_file = self.state.root / 'native-rows.json'
        self.rows_file.write_text(json.dumps({'rows': {
            's3_bucket': {'id': 1, 'key': 's3_bucket', 'value': 'old-destination', 'type': 'string', 'encrypted': 0, 'updated_at': 1},
            'retention_keep_full': {'id': 2, 'key': 'retention_keep_full', 'value': '7', 'type': 'string', 'encrypted': 0, 'updated_at': 1}},
            'next_id': 2, 'sequence': 1, 'audits': []}))
        self.rows_file.chmod(0o600)
        self.credentials = {'access_key': 'fake-old', 'secret_key': 'fake-old'}
        self.args = types.SimpleNamespace(app=str(self.app), private_root=str(self.state.root), php=self.php)
        # Publication tests start commissioned; separate install tests cover refusal.
        self.envelope['tool_checks'] = {name: {'ok': True, 'resolved': path, 'configured': '', 'code': None}
            for name, path in self.envelope['tools'].items()}
        cron = f'* * * * * /usr/bin/flock {self.state.root}/scheduler.lock {self.php} {self.app}/artisan schedule:run'
        self.envelope['tools']['crontab'] = self.script('crontab', 'print(' + repr(cron) + ')')
        atomic_json(self.state.root / 'scheduler.json', {'last_tick_at': time.time(), 'scheduled_tick_at': time.time()})
        atomic_json(self.state.root / 'incidents.json', {'schema_version': 1,
            'installation_uuid': self.state.uuid, 'checked_at': time.time(), 'active': {}})
        for target in (cli, config):
            mocked = patch.object(target, 'bridge', side_effect=self.bridge)
            mocked.start(); self.addCleanup(mocked.stop)
            mocked = patch.object(target, 'validate')
            mocked.start(); self.addCleanup(mocked.stop)

    @property
    def credentials_file(self):
        return self.state.root / self.rows()['rows'].get('credentials_file', {'value': 'credentials.json'})['value']

    @property
    def credentials(self):
        return json.loads(self.credentials_file.read_text())

    @credentials.setter
    def credentials(self, value):
        self.credentials_file.write_text(json.dumps(value))
        self.credentials_file.chmod(0o600)

    def rows(self):
        return json.loads(self.rows_file.read_text())

    def key_files(self):
        return sorted(path.name for path in self.state.root.glob('credentials*.json'))

    def bridge(self, args, verb='read', value=None, lock_fd=None):
        return fixture_bridge(self.state.root, self.envelope, verb, value, lock_fd)

    def kill_save_at(self, point, changes):
        """Run a real Save in its own process, wait until it reaches point, then SIGKILL it."""
        envelope_file = self.base / 'envelope.json'
        envelope_file.write_text(json.dumps(self.envelope))
        (self.state.root / 'pause-at').write_text(point)
        # The Save waits on this lock at the point, so it is still there when the kill lands.
        hold = (self.state.root / 'pause.lock').open('a')
        fcntl.flock(hold, fcntl.LOCK_EX)
        owner = subprocess.Popen([sys.executable, '-c', KILLED_SAVE, str(ROOT), str(self.app), str(self.state.root),
                                  self.php, str(envelope_file), json.dumps(changes)], stderr=subprocess.PIPE)
        try:
            deadline = time.monotonic() + 15
            while not (self.state.root / 'paused').exists():
                if owner.poll() is not None or time.monotonic() > deadline:
                    owner.kill()
                    self.fail('Save never reached ' + point + ': ' + owner.communicate(timeout=5)[1].decode())
                time.sleep(0.02)
            self.assertEqual((self.state.root / 'paused').read_text(), point)
            owner.kill()
            owner.communicate(timeout=5)
        finally:
            if owner.poll() is None: owner.kill()
            hold.close()
            (self.state.root / 'pause-at').unlink()
            (self.state.root / 'paused').unlink(missing_ok=True)
        # The writer dies with its owner, so the Save's locks come free.
        for name in ('config.lock', 'tick.lock', 'credentials.lock'):
            with (self.state.root / name).open('r+b') as lock:
                deadline = time.monotonic() + 3
                while True:
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if time.monotonic() > deadline: self.fail(name + ' still held after the Save was killed')
                        time.sleep(0.02)

    def assert_worker_reads(self, bucket, key):
        loaded = config.load(self.args)
        self.assertEqual((loaded['settings']['s3_bucket'], loaded['credentials']['access_key']), (bucket, key))

    def test_a_save_killed_before_its_commit_leaves_the_old_settings_and_keys(self):
        new = {'settings': {'s3_bucket': 'new-destination'}, 'credentials': {'access_key': 'fake-new', 'secret_key': 'fake-new'}}
        for staged, point in enumerate(('after-stage', 'in-transaction'), 1):
            with self.subTest(point=point):
                self.kill_save_at(point, new)
                self.assertNotIn('credentials_file', self.rows()['rows'])
                self.assert_worker_reads('old-destination', 'fake-old')
                self.assertEqual(len(self.key_files()), 1 + staged, 'A staged copy stays unnamed until the next Save')
        self.assertTrue(cli.set_config(self.args, self.state, new)['updated'])
        self.assert_worker_reads('new-destination', 'fake-new')
        self.assertEqual(self.key_files(), [self.credentials_file.name])

    def test_a_save_killed_after_its_commit_leaves_the_new_settings_and_keys(self):
        self.kill_save_at('after-commit', {'settings': {'s3_bucket': 'new-destination'},
                                           'credentials': {'access_key': 'fake-new', 'secret_key': 'fake-new'}})
        self.assert_worker_reads('new-destination', 'fake-new')
        self.assertIn('credentials.json', self.key_files(), 'The old file is deleted only after the switch')
        self.assertTrue(cli.set_config(self.args, self.state, {'settings': {'retention_keep_full': 8},
            'credentials': {'access_key': 'fake-third', 'secret_key': 'fake-third'}})['updated'])
        self.assert_worker_reads('new-destination', 'fake-third')
        self.assertEqual(self.key_files(), [self.credentials_file.name])

    def test_a_failure_after_the_commit_is_outcome_unknown_and_the_new_settings_hold(self):
        for point in ('writer-answer', 'follow-up'):
            with self.subTest(point=point):
                bucket, key = point + '-destination', 'fake-' + point
                if point == 'writer-answer':
                    (self.state.root / 'fail-at').write_text('after-commit')
                    self.addCleanup((self.state.root / 'fail-at').unlink, missing_ok=True)
                    failing = contextlib.nullcontext()
                else:
                    (self.state.root / 'fail-at').unlink()
                    failing = patch('paymenter_backups.requests._sync_schedule', side_effect=OSError('fixture private disk full'))
                with failing, self.assertRaises(BackupError) as raised:
                    cli.set_config(self.args, self.state, {'settings': {'s3_bucket': bucket},
                                                           'credentials': {'access_key': key, 'secret_key': key}})
                self.assertEqual(raised.exception.code, 'config-write-outcome-unknown')
                self.assert_worker_reads(bucket, key)

    def test_resolved_framework_context_survives_audited_native_save(self):
        self.args.framework_context = {
            'schema_version': 1,
            'maintenance': {'driver': 'file'},
            'cache': {'default': 'shared', 'driver': 'redis', 'connection': 'cache', 'lock_connection': None, 'path': None},
            'session': {'driver': 'database', 'connection': None, 'files': None},
            'queue': {'default': 'jobs', 'driver': 'database', 'connection': None},
            'filesystem': {'default': 'local', 'driver': 'local', 'root': str(self.app / 'storage')},
        }
        root = pathlib.Path(__file__).resolve().parents[1]
        writer = PHP_WRITER.replace('__ROOT__', json.dumps(str(root)))
        writer = writer.replace('public static function onceUsingId($actor) {',
            "public static function onceUsingId($actor) {\n"
            "            if (app('config')->get('cache.default') !== null) { throw new \\RuntimeException('writer-store-config-changed'); }")
        (self.app / 'artisan').write_text(writer)
        for bucket in ('first-destination', 'second-destination'):
            result = cli.set_config(self.args, self.state, {'settings': {'s3_bucket': bucket},
                'credentials': {'access_key': 'fixture-key', 'secret_key': 'fixture-secret'}, '_actor': 42})
            self.assertTrue(result['updated'], result)
            self.assertEqual(self.rows()['rows']['s3_bucket']['value'], bucket)
            self.assertNotIn('_framework_context', self.rows()['rows'])
            self.assertEqual(self.credentials['access_key'], 'fixture-key')

    def test_replaced_s3_credentials_require_new_proof_before_separate_schedule_save(self):
        from paymenter_backups import commissioning, storage
        self.envelope['framework']['app_key'] = 'fixture-private-app-key'
        self.settings.update(upload_s3=True, s3_encryption=False, plaintext_offsite_acknowledged=True)
        config.normalize(self.settings)
        item = requests.create(self.state, 'destination-test')
        result = storage.destination_test(self.state, self.bridge(self.args))
        item.update(status='complete', result=result)
        atomic_json(requests.path(self.state, item['request_id']), item)
        self.assertTrue(commissioning.check(self.state, self.bridge(self.args), prepare=True)['schedules']['database']['ready'])
        saved = cli.set_config(self.args, self.state, {'settings': {},
            'credentials': {'access_key': 'fake-new-access', 'secret_key': 'fake-new-secret'}})
        self.assertTrue(saved['updated'])
        report = commissioning.check(self.state, self.bridge(self.args), prepare=True)
        self.assertEqual(report['checks']['offsite']['code'], 'storage-untested')
        with self.assertRaisesRegex(BackupError, 'storage-untested'):
            cli.set_config(self.args, self.state, {'settings': {'database_schedule': 'hourly'}})
        self.assertNotIn('database_schedule', self.rows()['rows'])
        result = storage.destination_test(self.state, self.bridge(self.args))
        for secret in ('fake-new-access', 'fake-new-secret', 'fixture-private-app-key'):
            self.assertNotIn(secret, json.dumps(result))
        item['result'] = result
        atomic_json(requests.path(self.state, item['request_id']), item)
        legacy = dict(result)
        legacy.pop('credentials_marker')
        self.assertFalse(storage.destination_test_current(self.state, self.bridge(self.args), item, legacy))
        changed = self.bridge(self.args)
        changed['credentials']['session_token'] = 'replacement-token'
        self.assertFalse(storage.destination_test_current(self.state, changed, item, result))
        self.assertTrue(cli.set_config(self.args, self.state, {'settings': {'database_schedule': 'hourly'}})['updated'])

    def test_first_save_after_new_install_keeps_current_rows_only(self):
        rows = {key: {'id': index, 'key': key, 'value': value, 'type': 'string', 'encrypted': 0, 'updated_at': 1}
                for index, (key, value) in enumerate(seed_native_rows({}).items(), 1)}
        self.rows_file.write_text(json.dumps({'rows': rows, 'next_id': len(rows), 'sequence': 1, 'audits': []}))
        self.envelope['settings'] = {}
        self.assertTrue(cli.set_config(self.args, self.state, {'settings': {'retention_keep_database': 9}})['updated'])
        stored = self.rows()['rows']
        self.assertEqual(set(stored), set(rows))
        self.assertEqual([audit['key'] for audit in self.rows()['audits']], ['retention_keep_database'])
        saved = self.bridge(self.args)['settings']
        config.normalize(saved)
        self.assertEqual(saved['retention_keep_database'], 9)
        self.assertEqual((saved['full_schedule'], saved['database_schedule']), ('off', 'off'))

    def test_native_framework_context_refusal_preserves_the_safe_error_code(self):
        self.args.framework_context = {'schema_version': 1, 'password': 'fixture-store-secret'}
        before = self.rows()
        with self.state.lock('config.lock') as config_fd, self.state.lock('tick.lock') as tick_fd:
            # Exercise PHP validation independently of the Python guard.
            with patch.object(cli, 'validate_framework_context', side_effect=lambda context: context):
                with self.assertRaises(BackupError) as raised:
                    cli.native_settings(self.args, self.state, {}, (config_fd, tick_fd))
        self.assertEqual(raised.exception.code, 'framework-store-context-invalid')
        self.assertNotIn('fixture-store-secret', str(raised.exception))
        self.assertEqual(self.rows(), before)

    def test_r9_settings_save_uses_stateless_actor_with_scrubbed_demo_environment(self):
        from test_database_context import MARIADB_CONTEXT

        root = pathlib.Path(__file__).resolve().parents[1]
        artisan = self.app / 'artisan'
        writer = PHP_WRITER.replace('__ROOT__', json.dumps(str(root)))
        login_method = '''public static function loginUsingId($actor) {
            if (getenv('SESSION_DRIVER') === false || getenv('CACHE_STORE') === false || getenv('REDIS_HOST') === false) {
                throw new \\RuntimeException('session environment unavailable');
            }
            self::$actor = $actor; return true;
        }'''
        once_method = '''public static function onceUsingId($actor) {
            if (getenv('SESSION_DRIVER') !== false || getenv('CACHE_STORE') !== false || getenv('REDIS_HOST') !== false) {
                throw new \\RuntimeException('unexpected session environment forwarding');
            }
            if (getenv('DB_CONNECTION') !== 'mariadb' || getenv('DB_PASSWORD') !== 'fixture-password'
                || getenv('AWS_SECRET_ACCESS_KEY') !== false) {
                throw new \\RuntimeException('database context or environment scrub failed');
            }
            self::$actor = $actor; return true;
        }'''
        login_start = writer.index('public static function loginUsingId($actor) {')
        once_start = writer.index('public static function onceUsingId($actor) {', login_start)
        writer = writer[:login_start] + login_method + writer[once_start:]
        once_start = writer.index('public static function onceUsingId($actor) {')
        user_start = writer.index('public static function user()', once_start)
        writer = writer[:once_start] + once_method + writer[user_start:]
        self.assertNotEqual(writer, PHP_WRITER.replace('__ROOT__', json.dumps(str(root))))
        artisan.write_text(writer)
        self.args.database_connection = MARIADB_CONTEXT
        submitted_settings = {
            'full_schedule': 'daily', 'full_time': '03:00', 'full_weekdays': [6],
            'database_schedule': 'daily', 'database_time': '02:00',
            'database_weekdays': [0, 1, 2, 3, 4, 5, 6], 'schedule_timezone': 'UTC',
            'local_path': str(self.base / 'archives'), 'local_byte_budget': 5 * 1024 ** 3,
            'minimum_free_bytes': 2 * 1024 ** 3, 'keep_local': True, 'upload_s3': False,
            'automatic_retention': True, 'retention_keep_full': 7,
            'retention_keep_database': 7, 'full_host_assumptions_acknowledged': True,
            'no_concurrent_ddl_acknowledged': True,
        }
        current_settings = dict(cli.DEFAULTS)
        current_settings.update(
            full_schedule='off',
            database_schedule='off',
            retention_keep_database=24,
        )
        config.normalize(current_settings)
        self.envelope['settings'].update(current_settings)
        effective_settings = {**current_settings, **submitted_settings}
        config.normalize(effective_settings)
        # The page sends all visible form values, then writes only values that
        # changed against its server-loaded native rows. Advanced stays untouched.
        settings = {key: value for key, value in effective_settings.items()
                    if value != current_settings[key]}
        self.assertEqual(set(settings), {
            'full_schedule', 'database_schedule', 'local_path', 'local_byte_budget',
            'minimum_free_bytes', 'retention_keep_database',
            'full_host_assumptions_acknowledged', 'no_concurrent_ddl_acknowledged',
        })
        parent_environment = {
            'APP_KEY': 'base64:fixture-key', 'DB_CONNECTION': 'mariadb', 'DB_DATABASE': 'paymenter_fixture',
            'DB_HOST': '127.0.0.1', 'DB_PORT': '3307', 'DB_USERNAME': 'fixture', 'DB_PASSWORD': 'fixture-password',
            'CACHE_STORE': 'redis', 'SESSION_DRIVER': 'redis', 'REDIS_HOST': 'redis', 'QUEUE_CONNECTION': 'redis',
            'AWS_SECRET_ACCESS_KEY': 'parent-only-secret',
        }
        with patch.dict(os.environ, parent_environment, clear=True):
            with patch.object(self.state, 'guard_location'):
                self.assertEqual(cli.check_config(self.args, self.state, {'settings': settings}), {'valid': True})
                result = cli.set_config(self.args, self.state, {'settings': settings, '_actor': 9})

        self.assertTrue(result['updated'], json.dumps(result, sort_keys=True))
        rows = self.rows()['rows']
        self.assertEqual(rows['full_schedule']['value'], 'daily')
        self.assertEqual(rows['database_schedule']['value'], 'daily')
        self.assertEqual(rows['local_path']['value'], str(self.base / 'archives'))
        self.assertEqual(rows['local_byte_budget']['value'], str(5 * 1024 ** 3))
        self.assertEqual(rows['minimum_free_bytes']['value'], str(2 * 1024 ** 3))
        self.assertEqual(rows['retention_keep_database']['value'], '7')
        self.assertEqual(rows['full_host_assumptions_acknowledged']['value'], '1')
        self.assertEqual(rows['no_concurrent_ddl_acknowledged']['value'], '1')

    def test_r9_native_writer_preserves_bounded_php_failure_reasons(self):
        from test_database_context import MARIADB_CONTEXT

        self.args.database_connection = MARIADB_CONTEXT
        # Refusals from the writer's checks are definite; a failure inside its transaction is not.
        cases = (
            ({'unexpected_setting_name': 'never logged'}, 9, 'config-invalid', 'unrecognized', None),
            ({'retention_keep_full': '__fixture_validation_failure__'}, 9, 'config-invalid',
             'validation:retention_keep_full:integer', 'retention_keep_full'),
            ({'retention_keep_full': '7'}, 13, 'config-invalid', 'actor-login-failed', None),
            ({'retention_keep_full': '7'}, 14, 'config-invalid', 'actor-not-authorized', None),
            ({'retention_keep_full': '7'}, 15, 'config-invalid', 'actor-login-failed', None),
            ({'s3_bucket': '__fixture_unexpected_exception__'}, 9, 'config-write-outcome-unknown', 'unrecognized', None),
        )
        for values, actor, code, cause, field in cases:
            with self.subTest(cause=cause), \
                    self.state.lock('config.lock') as config_fd, self.state.lock('tick.lock') as tick_fd:
                before = self.rows()
                with self.assertRaises(BackupError) as raised:
                    cli.native_settings(self.args, self.state, values, (config_fd, tick_fd), actor=actor)
                self.assertEqual(raised.exception.code, code)
                self.assertEqual(raised.exception.detail, {'writer_cause': cause})
                self.assertEqual(raised.exception.field, field)
                self.assertEqual(self.rows(), before, 'refused writer changed native rows')

    def test_interleaved_saves_keep_each_destination_and_credentials_together(self):
        published = threading.Event()
        release = threading.Event()
        second_done = threading.Event()
        reader_done = threading.Event()
        outcomes = []
        snapshots = []
        real_native = cli.native_settings
        def pause_writer(*args, **kwargs):
            result = real_native(*args, **kwargs)
            if args[2].get('s3_bucket') == 'first-destination':
                published.set()
                if not release.wait(3):
                    raise AssertionError('Writer release did not arrive')
            return result
        def save(destination, key, done=None):
            try:
                outcomes.append(cli.set_config(self.args, self.state, {'settings': {'s3_bucket': destination},
                    'credentials': {'access_key': key, 'secret_key': key}}))
            except BaseException as error:
                outcomes.append(error)
            finally:
                if done: done.set()
        def read():
            try: snapshots.append(config.load(self.args))
            finally: reader_done.set()
        with patch.object(cli, 'native_settings', side_effect=pause_writer):
            first = threading.Thread(target=save, args=('first-destination', 'fake-first'))
            first.start()
            self.assertTrue(published.wait(2))
            second = threading.Thread(target=save, args=('second-destination', 'fake-second', second_done))
            reader = threading.Thread(target=read)
            second.start(); reader.start()
            second_blocked = not second_done.wait(0.15)
            reader_blocked = not reader_done.wait(0.15)
            release.set()
            first.join(4); second.join(4); reader.join(4)
        self.assertTrue(second_blocked, 'Second save crossed the first publication')
        self.assertTrue(reader_blocked, 'Worker crossed the settings/credentials publication gap')
        self.assertFalse(first.is_alive() or second.is_alive() or reader.is_alive())
        self.assertEqual(len(outcomes), 2)
        self.assertTrue(all(isinstance(item, dict) and item.get('updated') for item in outcomes), repr(outcomes))
        self.assertEqual(self.rows()['rows']['s3_bucket']['value'], 'second-destination')
        self.assertEqual(self.credentials['access_key'], 'fake-second')
        self.assertIn((snapshots[0]['settings']['s3_bucket'], snapshots[0]['credentials']['access_key']),
            [('first-destination', 'fake-first'), ('second-destination', 'fake-second')])

    def test_internal_writer_requires_inherited_coordinator(self):
        import subprocess
        result = subprocess.run([self.php, str(self.app / 'artisan'), '--defer-init',
            '--coordination-root=' + str(self.state.root)], input=b'{"s3_bucket":"replacement"}', capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b'config-coordination-required', result.stderr)
        self.assertEqual(self.rows()['rows']['s3_bucket']['value'], 'old-destination')

    def test_config_dispatch_repairs_malformed_native_scalar_before_validation(self):
        rows = self.rows()
        rows['rows']['retention_keep_full']['value'] = 'invalid-integer'
        self.rows_file.write_text(json.dumps(rows))
        args = cli.parser().parse_args(['--app', str(self.app), '--private-root', str(self.state.root),
            '--php', self.php, 'config', 'set'])
        with patch.object(cli, 'stdin_json', return_value={'settings': {'retention_keep_full': 7}}):
            result = cli.dispatch(args)
        self.assertTrue(result['updated'])
        self.assertEqual(self.rows()['rows']['retention_keep_full']['value'], '7')
        self.assertEqual(len(self.rows()['audits']), 1)

    def test_config_dispatch_still_refuses_unrepaired_malformed_native_values(self):
        rows = self.rows()
        rows['rows']['retention_keep_full']['value'] = 'invalid-integer'
        self.rows_file.write_text(json.dumps(rows))
        args = cli.parser().parse_args(['--app', str(self.app), '--private-root', str(self.state.root),
            '--php', self.php, 'config', 'set'])
        with patch.object(cli, 'stdin_json', return_value={'settings': {'s3_bucket': 'replacement'}}):
            with self.assertRaisesRegex(BackupError, 'config-invalid'):
                cli.dispatch(args)
        self.assertEqual(self.rows()['rows']['retention_keep_full']['value'], 'invalid-integer')
        self.assertEqual(self.rows()['rows']['s3_bucket']['value'], 'old-destination')
        self.assertEqual(self.rows()['audits'], [])

    def test_refused_save_keeps_the_old_keys_schedule_epoch_and_pending_request(self):
        self.settings.update(database_schedule='hourly')
        epoch = requests._sync_schedule(self.state, self.settings, 100)
        item = requests.create(self.state, arguments={'mode': 'database-online'}, slot='database:fixture-slot',
            scheduled_metadata={'schedule_kind': 'database', 'slot_at': 120,
                'schedule_fingerprint': epoch['kinds']['database']['fingerprint'], 'schedule_since': 100})
        before_schedule = (self.state.root / 'schedule.json').read_bytes()
        request_path = requests.path(self.state, item['request_id'])
        before_request = request_path.read_bytes()
        before_keys = self.key_files()
        with patch.object(cli, 'native_settings', side_effect=BackupError('database-connection-invalid')):
            with self.assertRaisesRegex(BackupError, 'database-connection-invalid'):
                cli.set_config(self.args, self.state, {'settings': {'database_schedule': 'daily'},
                    'credentials': {'access_key': 'fake-new', 'secret_key': 'fake-new'}})
        self.assertEqual((self.state.root / 'schedule.json').read_bytes(), before_schedule)
        self.assertEqual(request_path.read_bytes(), before_request)
        self.assertEqual(self.credentials, {'access_key': 'fake-old', 'secret_key': 'fake-old'})
        self.assertEqual(self.key_files(), before_keys)

class NativeWriterContainmentTests(PrivateFixture):
    def setUp(self):
        super().setUp()
        import shutil
        self.php = shutil.which('php')
        if not self.php:
            self.fail('PHP required for writer/grandchild containment')
        self.sentinel = self.base / 'credential-committed'
        self.ready = self.base / 'writer-ready'
        self.native = self.base / 'slow-native.php'
        self.native.write_text(r'''<?php
$child = 'usleep(1800000); file_put_contents($argv[1], "late-credential-commit");';
$process = proc_open([PHP_BINARY, '-r', $child, $argv[1]],
    [0 => ['file', '/dev/null', 'r'], 1 => ['file', '/dev/null', 'w'], 2 => ['file', '/dev/null', 'w']], $pipes);
file_put_contents($argv[2], (string) posix_getpgid(0));
sleep(60);
proc_close($process);
''')
        self.command = [self.php, str(self.native), str(self.sentinel), str(self.ready)]

    def test_native_timeout_kills_delayed_credential_grandchild_before_unlock(self):
        import fcntl
        from paymenter_backups.native_writer import run
        from paymenter_backups.process import boot_id, group_members
        with self.state.lock('config.lock') as config_fd, self.state.lock('tick.lock') as tick_fd:
            result = run(self.command, b'{}', (config_fd, tick_fd), timeout=1.2)
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue(self.ready.exists())
            group = {'pgid': int(self.ready.read_text()), 'boot_id': boot_id()}
            self.assertEqual(group_members(group), [], 'Credential child survived its native writer timeout')
            with (self.state.root / 'config.lock').open('r+b') as observer:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(observer, fcntl.LOCK_EX | fcntl.LOCK_NB)
        commit_deadline = time.monotonic() + 1.2
        while time.monotonic() < commit_deadline:
            self.assertFalse(self.sentinel.exists(), 'Timed-out credential grandchild committed after Save unlocked')
            remaining = commit_deadline - time.monotonic()
            if remaining > 0:
                time.sleep(min(0.02, remaining))
        self.assertFalse(self.sentinel.exists(), 'Timed-out credential grandchild committed after Save unlocked')

    def test_python_owner_death_kills_native_and_bridge_before_coordinator_unlock(self):
        import fcntl
        import subprocess
        from paymenter_backups.process import boot_id, group_members
        root = pathlib.Path(__file__).resolve().parents[1]
        owner_script = self.base / 'owner.py'
        owner_script.write_text('import os,sys,fcntl\n'
            'sys.path.insert(0, ' + repr(str(root / 'src')) + ')\n'
            'from paymenter_backups.native_writer import run\n'
            'fd=os.open(sys.argv[1],os.O_RDWR)\nfcntl.flock(fd,fcntl.LOCK_EX)\n'
            'run(sys.argv[2:],b"{}",(fd,),timeout=20)\n')
        with self.state.lock('config.lock'):
            pass
        owner = subprocess.Popen([sys.executable, '-I', str(owner_script), str(self.state.root / 'config.lock'), *self.command],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        # The owned coordination descriptor is initialized before the fixture owner.
        # State's ordinary constructor creates only launcher locks.
        try:
            deadline = time.monotonic() + 2
            while not self.ready.exists() and owner.poll() is None and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(self.ready.exists(), owner.stderr.read() if owner.poll() is not None else 'Native writer did not start')
            group = {'pgid': int(self.ready.read_text()), 'boot_id': boot_id()}
            owner.kill(); owner.communicate(timeout=3)
            with (self.state.root / 'config.lock').open('r+b') as observer:
                deadline = time.monotonic() + 2
                while True:
                    try:
                        fcntl.flock(observer, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if time.monotonic() >= deadline: self.fail('Parent-death writer did not release coordinator lock')
                        time.sleep(0.02)
                self.assertEqual(group_members(group), [], 'Coordinator unlocked before credential grandchild stopped')
            # The grandchild would commit 1.8 s after it started; watch past that point.
            commit_deadline = time.monotonic() + 1.9
            while time.monotonic() < commit_deadline:
                self.assertFalse(self.sentinel.exists(), 'Orphan credential grandchild committed after Python owner death')
                time.sleep(0.02)
            self.assertFalse(self.sentinel.exists(), 'Orphan credential grandchild committed after Python owner death')
        finally:
            if owner.poll() is None: owner.kill()
            owner.communicate()
