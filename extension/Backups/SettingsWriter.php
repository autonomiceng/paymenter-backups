<?php
namespace Paymenter\Extensions\Others\Backups;

use Illuminate\Support\Facades\DB;

/** Writes nonsecret native setting rows through audited Eloquent. Never touches credentials. */
final class SettingsWriter
{
    /** Full persisted baseline, locked until the caller's enclosing transaction ends. */
    public static function snapshot(\App\Models\Extension $record): array
    {
        $snapshot = [];
        foreach ($record->settings()->lockForUpdate()->get()->all() as $row) { $snapshot[(string) $row->key] = $row->getAttributes(); }
        ksort($snapshot);
        return $snapshot;
    }

    /** Explicit bootstrap repair when the engine cannot start; never accepts secrets. */
    public static function repairBinaries(\App\Models\Extension $record, array $values, ?array $expected = null): void
    {
        if (array_diff(array_keys($values), ['private_root', 'extra_docroots', 'python', 'php'])) { throw new \RuntimeException('config-invalid'); }
        $write = static function () use ($record, $values, $expected): void {
            DB::transaction(function () use ($record, $values, $expected): void {
                if ($expected !== null && self::snapshot($record) !== $expected) { throw new \RuntimeException('config-changed'); }
                self::write($record, array_map(static fn ($value) => is_array($value) ? json_encode($value, JSON_THROW_ON_ERROR) : $value, $values));
            });
        };
        // Compare before selecting the coordinator directory, then again beneath
        // both coordinator and native row locks before any publication.
        if ($expected !== null && self::snapshot($record) !== $expected) { throw new \RuntimeException('config-changed'); }
        if (array_key_exists('extra_docroots', $values)) {
            $normalized = Settings::normalize(['extra_docroots' => $values['extra_docroots']]);
            $configured = $record->settings()->where('key', 'private_root')->value('value');
            // Presence only: malformed stored roots cannot authorize any work,
            // but an existing identity must still prevent data-directory moves.
            $original = PrivateStore::root(realpath(base_path()), $configured ?: null);
            $existing = is_file($original . '/installation.json');
            $selected = $existing ? $configured : ($values['private_root'] ?? $configured);
            $root = PrivateStore::root(realpath(base_path()), $selected ?: null, false, $normalized['extra_docroots']);
            if ($existing && array_key_exists('private_root', $values)
                && PrivateStore::root(realpath(base_path()), $values['private_root'] ?: null, false,
                    $normalized['extra_docroots']) !== $root) { throw new \RuntimeException('private-root-move-refused'); }
        } else { $root = Runtime::privateRoot(); }
        if (is_file($root . '/installation.json') && array_key_exists('private_root', $values)
            && PrivateStore::root(realpath(base_path()), $values['private_root'] ?: null, false,
                $normalized['extra_docroots'] ?? []) !== $root) { throw new \RuntimeException('private-root-move-refused'); }
        if (!is_file($root . '/installation.json')) {
            $write();
            return;
        }
        $handles = [];
        $deadline = microtime(true) + 10;
        try {
            foreach (['config.lock', 'tick.lock'] as $name) {
                $path = $root . '/' . $name;
                $named = @lstat($path);
                if ($named && (($named['mode'] & 0170000) !== 0100000 || ($named['mode'] & 0777) !== 0600
                    || $named['uid'] !== posix_geteuid() || $named['nlink'] !== 1)) { throw new \RuntimeException('private-state-permissions'); }
                $mask = umask(0077);
                try { $handle = $named ? fopen($path, 'r+b') : @fopen($path, 'x+b'); }
                finally { umask($mask); }
                if (!$handle && !$named) { $handle = fopen($path, 'r+b'); }
                if (!$handle) { throw new \RuntimeException('private-state-permissions'); }
                $handles[] = $handle;
                $info = fstat($handle);
                $named = lstat($path);
                if (!$info || !$named || ($info['mode'] & 0170000) !== 0100000 || $info['uid'] !== posix_geteuid()
                    || ($info['mode'] & 0777) !== 0600 || $info['nlink'] !== 1 || $named['dev'] !== $info['dev'] || $named['ino'] !== $info['ino']) { throw new \RuntimeException('private-state-permissions'); }
                while (!flock($handle, LOCK_EX | LOCK_NB)) {
                    if (microtime(true) >= $deadline) { throw new \RuntimeException('busy'); }
                    usleep(20000);
                }
            }
            $write();
        } finally {
            foreach (array_reverse($handles) as $handle) { fclose($handle); }
        }
    }

    /** @param array<string, scalar> $values already validated string-form values; only changed rows are written */
    public static function write(\App\Models\Extension $record, array $values): void
    {
        if (array_diff_key($values, Settings::DEFAULTS)) { throw new \RuntimeException('config-invalid'); }
        DB::transaction(function () use ($record, $values) {
            foreach ($values as $key => $value) {
                $row = $record->settings()->where('key', $key)->lockForUpdate()->first();
                $attributes = ['value' => is_bool($value) ? ($value ? '1' : '0') : (string) $value,
                    'type' => 'string', 'encrypted' => false];
                if ($row && (string) $row->value === $attributes['value'] && $row->type === $attributes['type'] && !(bool) $row->encrypted) { continue; }
                $record->settings()->updateOrCreate(['key' => $key], $attributes);
            }
        });
    }

    /** The row naming the S3 key file, written in the same transaction as the Save's other rows. */
    public static function nameCredentials(\App\Models\Extension $record, string $name): void
    {
        $record->settings()->updateOrCreate(['key' => PrivateStore::CREDENTIALS_ROW], ['value' => $name, 'type' => 'string', 'encrypted' => false]);
    }

    /** Stored string form of a structured value. */
    public static function stored(string $key, mixed $value): string
    {
        $default = Settings::DEFAULTS[$key];
        if (is_array($default)) { return json_encode(array_values((array) $value), JSON_UNESCAPED_SLASHES | JSON_THROW_ON_ERROR); }
        if (is_bool($default)) { return $value ? '1' : '0'; }
        return (string) ($value ?? '');
    }
}
