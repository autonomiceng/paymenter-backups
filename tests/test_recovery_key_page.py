"""The settings page reveals only the recovery key staff confirmed and keeps every secret byte they type."""
import json
import os
import pathlib
import re
import shutil
import subprocess
import time

from private_fixture import PrivateFixture

from paymenter_backups import engine
from paymenter_backups.readiness import state_for


ROOT = pathlib.Path(__file__).resolve().parents[1]
PHP = os.environ.get('PAYMENTER_BACKUPS_TEST_PHP') or shutil.which('php')
PROGRAM = r'''
namespace Filament\Pages {
    class Page {
        public array $forms = [];
        public function __get($name) { return $this->forms[$name]; }
        public function getId() { return 'isolated'; }
        public function dispatch(...$args) {}
    }
}
namespace Filament\Tables\Contracts { interface HasTable {} }
namespace Filament\Tables\Concerns {
    trait InteractsWithTable {
        public function table(\Filament\Tables\Table $table): \Filament\Tables\Table { return $table; }
    }
}
namespace Filament\Actions {
    class Action {
        public array $callbacks = [];
        public static function make(...$args) { return new static; }
        public function __call($name, $args) { $this->callbacks[$name] = $args[0] ?? null; return $this; }
        public function halt() { throw new \RuntimeException('halted'); }
    }
}
namespace Filament\Notifications { class Notification extends \Filament\Actions\Action {} }
namespace Filament\Support\Enums {
    enum Size { case Small; }
    enum Width { case SixExtraLarge; }
}
namespace Illuminate\Support\Facades {
    class Auth {
        public static function user() { return new class { public function hasPermission($permission) { return true; } }; }
        public static function id() { return 1; }
    }
}
namespace Illuminate\Validation {
    class ValidationException extends \RuntimeException {
        public array $messages;
        public static function withMessages($messages) { $error = new static; $error->messages = $messages; return $error; }
        public function errors() { return $this->messages; }
    }
}
namespace Paymenter\Extensions\Others\Backups {
    class Runtime {
        public static array $calls = [];
        public static function encryptionKey($action, $input) { self::$calls[] = [$action, $input]; return []; }
        public static function command(...$args) { self::$calls[] = $args; throw new \RuntimeException('unexpected-write'); }
        public static ?string $fingerprint = null;
        public static array $revealResponse = [];
        public static function recoveryKeyFingerprint() { return self::$fingerprint; }
        public static function revealRecoveryKey($fingerprint = null) {
            self::$calls[] = ['reveal', ['fingerprint' => $fingerprint]];
            return self::$revealResponse;
        }
    }
}
namespace {
function session() {
    static $session;
    return $session ??= new class {
        public array $values = [];
        public function put($key, $value) { $this->values[$key] = $value; }
        public function pull($key) { $value = $this->values[$key] ?? null; unset($this->values[$key]); return $value; }
    };
}
function filled($value) { return $value !== null && $value !== '' && $value !== []; }
function abort_unless($condition, $status) { if (!$condition) { throw new \RuntimeException('unauthorized'); } }
require $argv[1] . '/extension/Backups/Settings.php';
require $argv[1] . '/extension/Backups/Messages.php';
foreach (['Codes', 'Statuses', 'Readiness'] as $part) { require $argv[1] . '/extension/Backups/Messages/' . $part . '.php'; }
require $argv[1] . '/extension/Backups/ArchiveEncryption.php';
require $argv[1] . '/extension/Backups/CredentialInput.php';
foreach (glob($argv[1] . '/extension/Backups/Admin/Pages/Concerns/*.php') as $concern) { require $concern; }
require $argv[1] . '/extension/Backups/Admin/Pages/Backups.php';
$input = json_decode(file_get_contents('php://stdin'), true, 64, JSON_THROW_ON_ERROR);
$class = new ReflectionClass(Paymenter\Extensions\Others\Backups\Admin\Pages\Backups::class);
$page = $class->newInstanceWithoutConstructor();
$overview = $input['overview'] ?? ['initialized' => true, 'configuration' => $input['configuration']];
foreach (['overviewCache' => $overview, 'setupCacheFor' => $overview,
          'setupCache' => $input['groups'] ?? ['all' => [], 'database-online' => [], 'full-quiesced' => []],
          'storedForm' => Paymenter\Extensions\Others\Backups\Settings::DEFAULTS] as $name => $value) {
    $class->getProperty($name)->setValue($page, $value);
}
foreach ($input['properties'] ?? [] as $name => $value) { $class->getProperty($name)->setValue($page, $value); }
foreach ($input['forms'] ?? [] as $name => $state) {
    $page->forms[$name] = new class($state) {
        public function __construct(public array $state) {}
        public function getState() { return $this->state; }
    };
}
if ($input['method'] === 'reveal-flow') {
    \Paymenter\Extensions\Others\Backups\Runtime::$fingerprint = $input['confirmed_fingerprint'];
    $class->getMethod('grantReveal')->invoke($page);
    $class->getMethod('revealAllowed')->invoke($page);
    if (array_key_exists('current_fingerprint', $input)) {
        \Paymenter\Extensions\Others\Backups\Runtime::$fingerprint = $input['current_fingerprint'];
    }
    \Paymenter\Extensions\Others\Backups\Runtime::$revealResponse = $input['reveal_response'];
    $allowed = $class->getMethod('revealAllowed')->invoke($page);
    $key = $class->getMethod('revealKey')->invoke($page);
    $result = ['allowed' => $allowed, 'grant' => $page->revealGrantKey, 'key' => $key,
               'calls' => \Paymenter\Extensions\Others\Backups\Runtime::$calls];
} elseif ($input['method'] === 'acknowledge-flow') {
    $action = $page->acknowledgeRecoveryKeyAction();
    $halted = false;
    try {
        if (isset($input['changed_configuration'])) {
            $class->getProperty('overviewCache')->setValue($page, ['initialized' => true, 'configuration' => $input['changed_configuration']]);
        }
        $action->callbacks['action']($action, $action->callbacks['arguments']);
    } catch (\RuntimeException $error) {
        if ($error->getMessage() !== 'halted') { throw $error; }
        $halted = true;
    }
    $result = ['halted' => $halted, 'calls' => \Paymenter\Extensions\Others\Backups\Runtime::$calls];
} else {
    $arguments = match ($input['method']) {
        'blockers' => [$input['mode'] ?? 'database-online'],
        'historyRows' => [false],
        default => [],
    };
    try { $result = $class->getMethod($input['method'])->invokeArgs($page, $arguments); }
    catch (\Illuminate\Validation\ValidationException $error) {
        $result = ['validation_errors' => $error->errors(), 'calls' => \Paymenter\Extensions\Others\Backups\Runtime::$calls];
    }
}
echo json_encode($result, JSON_THROW_ON_ERROR);
}
'''


class PageEngineContracts(PrivateFixture):
    def page(self, configuration, method='blockers', groups=None, **extra):
        result = subprocess.run([PHP, '-r', PROGRAM, str(ROOT)],
                                input=json.dumps({'configuration': configuration, 'method': method,
                                                  'groups': groups, **extra}), text=True,
                                capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def configuration(self, **changes):
        self.settings.update(upload_s3=True, destination='s3', s3_encryption=True)
        self.envelope['tools']['gpg'] = '/usr/bin/gpg'
        result = engine.plan(self.state, self.envelope, probe_locks=False)
        return {'available': True, 'valid': True,
                'admission': {'database-online': result['admission_errors']},
                'readiness': {'database-online': {'state': state_for(result['readiness_items']),
                                                 'items': result['readiness_items']}}, **changes}

    def pending_configuration(self, fingerprint):
        return {'available': True, 'valid': True, 'encryption': {'key': {
            'state': 'pending', 'short': fingerprint[:16], 'pending_short': fingerprint[:16],
            'pending_fingerprint': fingerprint}}}

    def test_reveal_checks_identity_returned_after_the_permission_check(self):
        original, replacement = 'a' * 64, 'b' * 64
        result = self.page(self.pending_configuration(original), 'reveal-flow',
                           confirmed_fingerprint=original,
                           reveal_response={'secret': 'synthetic-replacement-secret', 'fingerprint': replacement})
        self.assertTrue(result['allowed'])
        self.assertEqual(result['key'], {'error': 'archive-key-mismatch'})
        self.assertEqual(result['calls'], [['reveal', {'fingerprint': original}]])
        result = self.page(self.pending_configuration(original), 'reveal-flow',
                           confirmed_fingerprint=original,
                           reveal_response={'secret': 'synthetic-confirmed-secret', 'fingerprint': original})
        self.assertEqual(result['grant'], original)
        self.assertEqual(result['key']['fingerprint'], original)
        self.assertEqual(result['key']['secret'], 'synthetic-confirmed-secret')

    def test_open_page_follows_tasks_and_scheduled_starts_until_they_end(self):
        now = int(time.time())
        def follows(following=None, requests=(), runs=(), next_at=None, error=None):
            schedules = {'full': {'frequency': 'off', 'next_at': None},
                         'database': {'frequency': 'hourly' if next_at else 'off', 'next_at': next_at}}
            configuration = {'available': True, 'valid': True, 'schedules': schedules}
            return self.page(configuration, 'nextToFollow', properties={'following': following, 'overviewError': error}, overview={
                'initialized': True, 'configuration': configuration, 'requests': list(requests), 'runs': list(runs)})
        running = {'status': 'running', 'created_at': now}
        self.assertIsNone(follows('task'))
        self.assertEqual(follows(requests=[{'status': 'pending'}]), 'task')
        self.assertEqual(follows(runs=[running]), 'task')
        self.assertEqual(follows('task', error='engine-unavailable'), 'task')
        self.assertIsNone(follows(error='engine-unavailable'))
        self.assertEqual(follows(next_at=now + 900.0), str(now + 900))
        self.assertEqual(follows(str(now - 20), next_at=now + 3580.0), str(now - 20))
        self.assertEqual(follows(str(now - 20), runs=[{**running, 'status': 'ready'}], next_at=now + 3580.0), str(now + 3580))
        self.assertEqual(follows(str(now - 200), next_at=now + 3400.0), str(now + 3400))

    def test_every_secret_field_can_be_shown_while_typed_and_is_no_login(self):
        # A browser offers to save a new-password field as a login. It leaves a one-time-code field alone.
        fields = [(path.name, chain) for path in (ROOT / 'extension/Backups').rglob('*.php')
                  for chain in re.findall(r'->password\(\)(.{0,60})', path.read_text(), re.S)]
        self.assertTrue(fields)
        self.assertEqual([field for field in fields if not field[1].startswith("->revealable()->autocomplete('one-time-code')")], [])

    def submitted_secrets(self, passphrase=' correct horse battery staple ', s3=None):
        settings = {'upload_s3': True, 's3_encryption': True}
        s3 = {} if s3 is None else s3
        return {'properties': {'settings': settings, 's3Keys': s3,
                               'encryptionInput': {'source': 'passphrase', 'passphrase': passphrase}},
                'forms': {'settingsForm': settings, 's3KeysForm': s3,
                          'encryptionForm': {'passphrase': passphrase}}}

    def test_valid_secret_bytes_are_preserved_by_page_validation(self):
        configuration = self.configuration()
        passphrase = '  correct horse battery staple  '
        s3 = {'access_key': 'é' * 50, 'secret_key': ' secret bytes '}
        result = self.page(configuration, 'validatedInput', **self.submitted_secrets(passphrase, s3))
        self.assertEqual(result[1], s3)
        self.assertEqual(result[2]['passphrase'], passphrase)

    def test_acknowledgement_submits_only_the_key_its_button_named(self):
        original, replacement = 'a' * 64, 'b' * 64
        for shown in (None, original):
            with self.subTest(shown=shown):
                result = self.page(self.pending_configuration(original), 'acknowledge-flow',
                                   properties={'recoveryFingerprint': shown},
                                   changed_configuration=self.pending_configuration(replacement))
                self.assertTrue(result['halted'])
                self.assertEqual(result['calls'], [])
        result = self.page(self.pending_configuration(original), 'acknowledge-flow',
                           properties={'recoveryFingerprint': original})
        self.assertFalse(result['halted'])
        self.assertEqual(result['calls'], [['acknowledge', {'fingerprint': original}]])
