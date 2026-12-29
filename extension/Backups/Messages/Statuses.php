<?php
namespace Paymenter\Extensions\Others\Backups\Messages;

use Paymenter\Extensions\Others\Backups\Messages;

/** What a backup row and a task row show: status, note, location and the state of the S3 copy. */
final class Statuses
{
    /** [label, Filament color, tone, word beside an S3 label] for an S3 copy that can't be used as it is. */
    public const S3_COPY = [
        'archive-key-unavailable' => ['Recovery key missing', 'warning', 'warn', 'Recovery key missing'],
        'missing' => ['S3 copy missing', 'warning', 'warn', 'Missing'], 'damaged' => ['S3 copy damaged', 'danger', 'err', 'Damaged'],
        'scope-changed' => ['Old S3 folder', 'warning', 'warn', 'Old folder'], 'unknown' => ['S3 copy unchecked', 'warning', 'warn', 'Unchecked'],
    ];

    /** [label, Filament color, tone] for a backup row. Unknown words have no tone. */
    public static function runStatus(array $run): array
    {
        if (!$run['local'] && $run['remote'] === 'missing') { return self::S3_COPY['missing']; }
        return match ($run['status']) {
            'ready' => match ($run['download']) {
                'ready' => $run['remote'] === 'failed' ? ['Upload failed', 'warning', 'warn'] : ['Verified', 'success', 'ok'],
                'retrieve' => ['In S3', 'info', 'ok'],
                'verify' => ['Not verified', 'warning', 'warn'],
                default => self::S3_COPY[$run['remote']] ?? ['Not usable', 'danger', 'err'],
            },
            'damaged' => ['Damaged', 'danger', 'err'],
            'running' => ['Running', 'info', 'prog'],
            'failed' => ['Failed', 'danger', 'err'],
            'attention' => ['Needs recovery', 'warning', 'warn'],
            'interrupted' => ['Interrupted', 'danger', 'err'],
            'deleting' => ['Deleting', 'info', 'prog'],
            'delete-interrupted' => ['Deletion incomplete', 'warning', 'warn'],
            'deleted' => ['Deleted', 'gray', 'off'],
            default => ['Not recognized', 'gray', null],
        };
    }

    public static function needsNewCapture(?string $error): bool
    {
        return in_array($error, ['delivery-ciphertext-unavailable', 'legacy-plaintext-delivery-blocked'], true);
    }

    public static function genericUploadError(?string $error): bool
    {
        return in_array($error, [null, 's3-delivery-failed', 'destination-test-failed'], true);
    }

    /** One short sentence under a backup's status, or null. */
    public static function runDetail(array $run): ?string
    {
        if ($run['delete_error'] ?? null) { return self::taskFailure('delete', $run['delete_error']); }
        if ($run['retention_error'] ?? null) { return Codes::error($run['retention_error']); }
        if (!$run['local'] && $run['remote'] === 'archive-key-unavailable') { return Codes::reasonAndNext($run['remote'])[1]; }
        if (!$run['local'] && in_array($run['remote'], ['missing', 'damaged', 'scope-changed', 'unknown'], true)) {
            $code = match ($run['remote']) { 'scope-changed' => 'remote-scope-changed', default => $run['remote_error'] ?? 'remote-copy-' . $run['remote'] };
            // The status already says missing or unchecked. Only a cause here, such as a missing key, is left to say with the next step.
            return match (true) { $run['remote'] === 'missing' => null, in_array($code, ['remote-copy-unknown', 'remote-check-failed'], true) => Codes::reasonAndNext($code)[1], default => Codes::error($code) };
        }
        return match ($run['status']) {
            'ready' => match ($run['download']) {
                'ready' => match (true) {
                    ($run['upload_refusal'] ?? null) !== null => Codes::error($run['upload_refusal']),
                    $run['remote'] === 'failed' && empty($run['delivery_error']) => null,
                    $run['remote'] === 'failed' && ($run['s3_unreachable'] ?? false) => null,
                    $run['remote'] === 'failed' && ($run['s3_retested'] ?? false) => self::genericUploadError($run['delivery_error'] ?? null)
                        ? null : Codes::error($run['delivery_error']),
                    $run['remote'] === 'failed' => 'Kept on this server. ' . (Codes::reasonAndNext($run['delivery_error'] ?: 's3-delivery-failed')[1] ?? Codes::error($run['delivery_error'])),
                    // The copy here is good, so only what happened to the S3 copy, not "use another backup".
                    $run['remote'] === 'missing' => self::S3_COPY['missing'][0],
                    ($run['remote_error'] ?? null) !== null => Codes::reasonAndNext($run['remote_error'])[0],
                    default => null,
                },
                'retrieve' => null,
                'verify' => 'Verify it before you download.',
                default => Codes::error($run['download']),
            },
            'damaged' => Codes::error($run['verification_error']),
            'running' => ($run['mode'] === 'full-quiesced' ? 'Copying the database and files.' : 'Copying the database.') . ' The site stays online.',
            'failed' => Codes::error($run['error'] ?: 'capture-failed'),
            'attention' => (($run['maintenance'] ?? false) ? 'Site in maintenance mode. ' : 'Site online. ') . Codes::error($run['recovery_error'] ?: 'maintenance-ownership-uncertain'),
            'interrupted' => 'The backup stopped before it finished.',
            'deleting' => 'Deletion queued or running.',
            'delete-interrupted' => 'Some files may remain. Delete it again to finish.',
            'deleted' => $run['deletion_reason'] === 'manual' ? 'Deleted manually.' : 'Deleted by cleanup.',
            default => null,
        };
    }

    /** Where a backup's copies are, in a few words. */
    public static function location(array $run): string
    {
        if (!$run['local']) {
            return match (true) {
                $run['status'] === 'deleted' => '—',
                $run['in_s3'], $run['remote'] === 'damaged' => 'S3 only',
                default => match ($run['remote']) { 'scope-changed' => 'Old S3 folder', 'missing' => 'None', default => '—' },
            };
        }
        return $run['in_s3'] ? 'This server and S3' : match ($run['remote']) {
            'damaged' => 'This server (S3 copy damaged)',
            'scope-changed' => 'This server, old S3 folder',
            default => 'This server',
        };
    }

    /** The S3 state in Details. A missing key carries its name, which staff match to the fingerprint in the key file they saved. */
    public static function s3State(array $run): string { return $run['remote'] === 'archive-key-unavailable' && ($run['key_short'] ?? null) ? 'Recovery key ' . $run['key_short'] . ' missing' : (self::S3_COPY[$run['remote']][3] ?? 'S3'); }

    /** Label for how an S3 copy is stored, or null when there is none. */
    public static function remoteFormat(?string $format, ?string $keyShort = null): ?string
    {
        return match ($format) {
            'openpgp-symmetric-aes256-seipd-v1' => 'Encrypted' . ($keyShort ? ' with recovery key ' . $keyShort : ''),
            'plaintext-v1' => 'Not encrypted',
            null => null,
            default => 'Format not recognized',
        };
    }

    public const TASKS = [
        'run' => 'Create backup', 'verify' => 'Verify', 'deliver' => 'Upload to S3',
        'retrieve' => 'Get from S3', 'retention' => 'Run cleanup', 'destination-test' => 'Test storage', 'delete' => 'Delete backup',
    ];

    public static function task(array $request): string
    {
        if ($request['action'] === 'run') {
            return Messages::mode($request['mode'] ?? null) . ', ' . (($request['scheduled'] ?? false) ? 'scheduled' : 'manual');
        }
        return self::TASKS[$request['action']] ?? 'Backup task';
    }

    public static function taskProgress(string $action, string $status): string
    {
        $label = match ($action) { 'verify' => 'Verification', 'deliver' => 'Upload to S3', 'retrieve' => 'Get from S3', 'delete' => 'Deletion', 'retention' => 'Cleanup', default => self::TASKS[$action] ?? 'Task' };
        return $label . match ($status) { 'pending' => ' queued.', 'deferred' => ' waiting.', 'launching' => ' starting.', 'failed' => ' failed.', default => ' in progress.' };
    }

    /** Failures whose own message already says which task failed. */
    private const NAMED_FAILURES = [
        'verify' => ['remote-check-failed', 'archive-changed-during-verification'],
        'retrieve' => ['retrieve-spool-changed'],
        'deliver' => ['s3-delivery-failed', 's3-readback-mismatch', 's3-manifest-readback-mismatch', 's3-pointer-readback-mismatch', 'archive-changed-during-delivery',
            'delivery-ciphertext-unavailable', 'legacy-plaintext-delivery-blocked', 'delivery-destination-changed'],
        'delete' => ['delete-remote-delete-failed', 'delete-local-delete-failed', 'delete-location-changed', 'delete-mode-unknown'],
    ];

    /** The note a failed task leaves on its backup, or null when the row's own status and note already give that failure. */
    public static function failedTask(array $task, array $run): ?string
    {
        $shown = [$run['verification_error'] ?? null, $run['remote_error'] ?? null, $run['remote'] === 'failed' ? $run['delivery_error'] : null];
        if (in_array($task['error'], $shown, true)) { return null; }
        return self::taskFailure($task['action'], $task['error']);
    }

    private static function taskFailure(string $action, ?string $error): string
    {
        return (in_array($error, self::NAMED_FAILURES[$action] ?? [], true) ? '' : self::taskProgress($action, 'failed') . ' ') . Codes::error($error);
    }

    /** [label, Filament color, tone] for a task row. */
    public static function taskStatus(string $status): array
    {
        return match ($status) {
            'pending' => ['Queued', 'info', 'prog'],
            'deferred' => ['Waiting', 'info', 'prog'],
            'launching' => ['Starting', 'info', 'prog'],
            'running' => ['Running', 'info', 'prog'],
            'complete' => ['Done', 'success', null],
            'failed' => ['Failed', 'danger', 'err'],
            'cancelled' => ['Cancelled', 'gray', null],
            'expired' => ['Expired', 'gray', 'err'],
            'skipped' => ['Skipped', 'gray', 'off'],
            'satisfied' => ['Covered', 'gray', null],
            default => ['Not recognized', 'gray', null],
        };
    }
}
