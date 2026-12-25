"""A Save switches settings and S3 keys together: a killed, failed or refused one leaves the old pair or the new, never a
mix, and a worker reads one Save's pair. A new install seeds every key and a reinstall keeps the stored rows."""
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
from private_fixture import PHP, ROOT, PrivateFixture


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
            return new class { public function validate() {} };
        }
    }
    class Auth {
        public static int $actor = 0;
        public static function loginUsingId($actor) { self::$actor = $actor; return true; }
        public static function onceUsingId($actor) {
            self::$actor = $actor; return true;
        }
        public static function user() { return new class { public function hasPermission($permission) { return true; } }; }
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
            self.wait_until_the_writer_is_gone()
        finally:
            if owner.poll() is None: owner.kill()
            hold.close()
            (self.state.root / 'pause-at').unlink()
            (self.state.root / 'paused').unlink(missing_ok=True)

    def wait_until_the_writer_is_gone(self):
        """The writer dies with its owner, and the Save's locks come free then. Released earlier, the pause would let it commit."""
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
