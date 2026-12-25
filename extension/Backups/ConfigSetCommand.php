<?php
namespace Paymenter\Extensions\Others\Backups;

use Illuminate\Console\Command;

require_once __DIR__ . '/DatabaseConnectionContext.php';
require_once __DIR__ . '/FrameworkStores.php';

final class ConfigSetCommand extends Command
{
    protected $signature = 'backups:config-set {--defer-init : Internal audited writer for an inherited coordinator} {--credentials-file= : Internal: the key file this Save switches to} {--config-lock-fd=} {--tick-lock-fd=} {--coordination-root=} {--actor=}';
    protected $description = 'Set non-secret backup configuration through native audited Eloquent rows (JSON stdin)';

    public function handle(): int
    {
        $handles = [];
        $frameworkContext = null;
        $writerCause = null;
        $writerField = null;
        $committing = false;
        try {
            $bytes = stream_get_contents(STDIN, 65537);
            if (strlen($bytes) > 65536) { throw new \RuntimeException('config-invalid'); }
            $input = json_decode($bytes, true, 16, JSON_THROW_ON_ERROR);
            if (!is_array($input)) { throw new \RuntimeException('config-invalid'); }
            if (array_key_exists('_database_connection', $input)) {
                if (!$this->option('defer-init')) { throw new \RuntimeException('config-invalid'); }
                $databaseContext = $input['_database_connection'];
                unset($input['_database_connection']);
                DatabaseConnectionContext::apply($databaseContext);
            }
            if (array_key_exists('_framework_context', $input)) {
                if (!$this->option('defer-init')) { throw new \RuntimeException('config-invalid'); }
                $frameworkContext = FrameworkStores::validateContext($input['_framework_context']);
                unset($input['_framework_context']);
            }
            if (array_diff_key($input, Settings::DEFAULTS)) {
                $writerCause = 'unrecognized';
                throw new \RuntimeException('config-invalid');
            }
            foreach ($input as $key => $value) {
                if (is_array($value) || is_object($value) || is_null($value)) {
                    $writerField = self::safeInputKey($key);
                    $writerCause = 'validation:' . $writerField . ':scalar';
                    throw new \RuntimeException('config-invalid');
                }
                try {
                    \Illuminate\Support\Facades\Validator::make([$key => $value], [$key => Settings::rules($key)])->validate();
                } catch (\Illuminate\Validation\ValidationException $error) {
                    $writerField = self::safeInputKey($key);
                    $writerCause = self::validationCause($error, $key);
                    throw $error;
                }
            }
            $credentialsFile = $this->option('credentials-file');
            if ($credentialsFile !== null && (!$this->option('defer-init') || !preg_match(PrivateStore::CREDENTIALS_FILE, $credentialsFile))) {
                throw new \RuntimeException('config-invalid');
            }
            $record = Settings::recordQuery()->firstOrFail();
            if (!$this->option('defer-init')) {
                $result = Runtime::saveConfiguration($input);
                if (($result['updated'] ?? false) !== true) { throw new \RuntimeException('config-save-incomplete'); }
                $this->line(json_encode(['ok' => true]));
                return self::SUCCESS;
            }
            // Only an owning coordinator may bypass lock acquisition. The fd
            // inherits the same open-file-description flock from Python.
            $root = PrivateStore::root(realpath(base_path()), $this->option('coordination-root'));
            foreach (['config' => 'config.lock', 'tick' => 'tick.lock'] as $option => $name) {
                $handles[] = PrivateStore::inheritedLock($root, $name, $this->option($option . '-lock-fd'));
            }
            $actor = $this->option('actor');
            if ($actor !== null) {
                if (!ctype_digit((string) $actor)) {
                    $writerCause = 'actor-login-failed';
                    throw new \RuntimeException('config-invalid');
                }
                try {
                    // This child has a scrubbed environment and must not start a
                    // stateful web session or depend on Redis session settings.
                    $authenticated = \Illuminate\Support\Facades\Auth::onceUsingId((int) $actor);
                    $user = $authenticated ? \Illuminate\Support\Facades\Auth::user() : null;
                } catch (\Throwable $error) {
                    $writerCause = 'actor-login-failed';
                    throw new \RuntimeException('config-invalid');
                }
                if (!$user) {
                    $writerCause = 'actor-login-failed';
                    throw new \RuntimeException('config-invalid');
                }
                try {
                    $authorized = $user->hasPermission('admin.extensions.update');
                } catch (\Throwable $error) {
                    $writerCause = 'actor-login-failed';
                    throw new \RuntimeException('config-invalid');
                }
                if (!$authorized) {
                    $writerCause = 'actor-not-authorized';
                    throw new \RuntimeException('config-invalid');
                }
            }
            // Paymenter's audit.console defaults false. This native writer must
            // keep page saves audited even though persistence is in a CLI child.
            config(['audit.console' => true]);
            // The commit is the switch: the changed rows and the row naming new keys land together.
            $committing = true;
            \Illuminate\Support\Facades\DB::transaction(static function () use ($record, $input, $credentialsFile): void {
                SettingsWriter::write($record, $input);
                if ($credentialsFile !== null) { SettingsWriter::nameCredentials($record, $credentialsFile); }
            });
            $this->line(json_encode(['ok' => true], JSON_THROW_ON_ERROR));
            return self::SUCCESS;
        } catch (\Throwable $error) {
            if (!$this->option('defer-init') && $error instanceof \RuntimeException && Messages\Codes::known($error->getMessage())) {
                $this->error(Messages\Codes::error($error->getMessage()));
                return self::FAILURE;
            }
            $code = in_array($error->getMessage(), ['busy', 'config-coordination-required', 'config-save-incomplete', 'config-changed',
                'credentials-unreadable', 'credentials-invalid',
                'installation-missing', 'installation-mismatch',
                'private-file-invalid', 'private-root-invalid', 'billing-settings-unreadable', 'extension-uninstalled',
                'framework-store-context-invalid', 'database-connection-invalid', 'database-pdo-driver-unavailable', 'database-connection-failed',
                'database-driver-unsupported', 'database-tls-unsupported', 'database-prefix-unsupported',
                'unsupported-database', 'native-secret-row-refused', 'document-roots-invalid',
                'private-pipe-required', 'application-unavailable', 'private-root-unavailable',
                'archive-key-change-busy'], true) ? $error->getMessage() : 'config-invalid';
            $writerCause ??= $code !== 'config-invalid' ? $code : 'unrecognized';
            // Only the checks before the transaction are definite: from there on the rows may have committed.
            if ($committing) { $code = 'config-write-outcome-unknown'; }
            if ($this->option('defer-init')) {
                // Artisan's styled error() writes to its console output stream.
                // Internal callers consume a fixed code and bounded cause.
                $failure = ['error' => $code, 'detail' => ['writer_cause' => $writerCause]];
                if ($writerField !== null && isset(Settings::LABELS[$writerField])) { $failure['field'] = $writerField; }
                fwrite(STDERR, json_encode($failure, JSON_THROW_ON_ERROR) . "\n");
            } else { $this->error($code); }
            return self::FAILURE;
        } finally {
            // Closing inherited copies must not unlock the parent's descriptors.
            foreach ($handles as $handle) { fclose($handle); }
        }
    }

    private static function safeInputKey(mixed $key): string
    {
        return is_string($key) && preg_match('/^[a-z][a-z0-9_]{0,63}$/D', $key) ? $key : 'unknown';
    }

    private static function validationCause(\Illuminate\Validation\ValidationException $error, string $field): string
    {
        $rule = null;
        try {
            $failed = $error->validator->failed();
            $rules = is_array($failed) ? ($failed[$field] ?? []) : [];
            $rule = is_array($rules) ? array_key_first($rules) : null;
        } catch (\Throwable $ignored) {}
        $rule = is_string($rule) ? explode(':', $rule, 2)[0] : 'invalid';
        $rule = preg_match('/^[A-Za-z][A-Za-z0-9_-]{0,31}$/D', $rule) ? strtolower($rule) : 'invalid';
        return 'validation:' . self::safeInputKey($field) . ':' . $rule;
    }
}
