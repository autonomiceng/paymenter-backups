<?php
namespace Paymenter\Extensions\Others\Backups;

/** Fixed words and sentences the pages share, and how sizes and durations read. Codes, statuses and setup items are in Messages/. */
final class Messages
{
    public const INSTALLATION_CHECKS = ['tools' => 'Programs', 'observer' => 'Health check',
        'private_state' => 'Data folder', 'local_storage' => 'Backup folder'];
    /** [word, Filament color] for the last storage test. */
    public const STORAGE_TEST = ['passed' => ['Passed', 'success'], 'failed' => ['Failed', 'danger'], 'waiting' => ['Queued', 'info'],
        'stale' => ['Settings changed since', 'warning'], 'none' => ['Not tested yet', 'gray']];
    /** The restore guide on the web: the copy on this server is lost with it. */
    public const RESTORE_GUIDE = 'https://github.com/autonomiceng/paymenter-backups/blob/main/docs/RECOVERY.md';

    public static function incidentMail(string $key, string $reason): array
    {
        if ($key === 'scheduler' && $reason === 'scheduler-stopped') {
            return ['subject' => 'Backups: scheduler stopped',
                'body' => 'The backup scheduler has not checked in for more than five minutes. Open Backups and restore the Paymenter scheduler cron job shown there. Check the server logs, then confirm a new backup finishes.'];
        }
        if ($key === 'observer' && $reason === 'observer-unavailable') {
            return ['subject' => 'Backups: incident check needs attention',
                'body' => 'Two host checks could not read backup state. Open Backups, fix the reported setup problem, and check private storage access. Run backups:observe again and confirm it completes.'];
        }
        $labels = ['full:local' => 'Full backups on this server', 'database:local' => 'Database backups on this server',
            'full:offsite' => 'Full backups in S3', 'database:offsite' => 'Database backups in S3'];
        if (!isset($labels[$key]) || !in_array($reason, ['backup-failed', 'backup-overdue'], true)) {
            throw new \RuntimeException('observer-result-invalid');
        }
        $state = $reason === 'backup-failed' ? 'have failed' : 'are overdue';
        $kind = strtok($key, ':');
        $offsite = str_ends_with($key, ':offsite');
        $since = $reason === 'backup-failed'
            ? "No good {$kind} backup has " . ($offsite ? 'reached S3' : 'been made on this server') . ' since.'
            : "No {$kind} backup " . ($offsite ? 'reached S3' : 'was made on this server') . ' in time.';
        // The cause can change before the mail goes out, so the mail leaves it to the page.
        $next = $offsite ? 'Open Backups, create one, and check that its copy is in S3.'
            : 'Open Backups, check the free disk space, create one, and check that it finishes.';
        return ['subject' => $labels[$key] . ' ' . $state, 'body' => $since . "\n\n" . $next];
    }

    /** Waiting copy and its escaped setup link for backup history. */
    public static function schedulerWaitLine(string $url): \Illuminate\Support\HtmlString
    {
        $url = htmlspecialchars($url, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8');
        return new \Illuminate\Support\HtmlString(
            'Waits for the cron job. <a class="underline" href="' . $url . '">See the fix</a>'
        );
    }

    /** Native Extension Settings card copy under the "Backup settings" heading; links to the Settings tab when its route is registered. */
    public static function settingsPointer(?string $url): string|\Illuminate\Support\HtmlString
    {
        if ($url === null) { return 'Edit them on the Backups page (System > Backups). Enable this extension to see it.'; }
        $url = htmlspecialchars($url, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8');
        return new \Illuminate\Support\HtmlString('<a class="domains-link font-medium" href="' . $url . '">Edit backup settings</a>');
    }

    public const MODES = [
        'full-quiesced' => 'Full backup',
        'database-online' => 'Database backup',
    ];

    public const DATA_FOLDER_SETUP = 'Choose where to store backup history and encrypted keys. You can\'t change this after saving.';
    public const DETECT_PROGRAMS = 'Leave empty for automatic detection.';
    public const AWS_SETUP = 'Copy, open CloudShell, paste, press Enter. Enter the printed bucket name, region and access keys here.';
    public const RESTORE_SETTINGS = '5. Keep APP_KEY and the Passport keys. Change only the database connection and APP_URL in .env, and Paymenter\'s app_url setting. Before the restored site\'s cron job runs, turn off the copied Backups schedules and give it a new data folder.';
    public const CLEANUP_HELP = [
        'Automatic cleanup can delete old backups from this server and S3.',
        'Cleanup keeps the newest verified backup of each type wherever you\'ve chosen to keep backups. It also skips backups awaiting upload, backups that failed verification, backups in an old S3 folder and copies downloaded from S3 in the last 24 hours.',
    ];
    public const DATA_FOLDER_LOCKED = 'Holds backup history and encrypted keys, so it can\'t be changed. To store new backups elsewhere, change Backup folder.';
    public const S3_ENCRYPTION_HELP = 'Backups are encrypted with a recovery key before upload. Copies on this server and downloads aren\'t encrypted.';
    public const VERIFY_BEFORE_CLEANUP = 'Run cleanup to verify the S3 copy and delete this copy';
    public const WAIT_FOR_S3 = 'Kept here until the S3 copy is verified';
    public const WAIT_FOR_UPLOAD = 'Kept here until it is uploaded to S3';

    public const CLEANUP_OFF = 'Automatic cleanup is off';
    public const ON_SERVER = 'on this server';
    public const IN_S3 = 'in S3';
    public const GO_TO_SETTINGS = 'Go to Settings';
    public const SEE_THE_FIX = 'See the fix';

    public static function deletedAfter(int $count, string $type): string
    {
        return 'Deleted after ' . $count . ' newer ' . $type . ' backups';
    }

    /** "Keeps the newest 30 full backups, and database backups for 14 days".
     * @param array{full: array{string, int}, database: array{string, int}} $rules 'newest', 'age' or 'all', then the number */
    public static function keeps(array $rules): string
    {
        $s = static fn (int $n, string $word) => $word . ($n === 1 ? '' : 's');
        [[$full, $n], [$database, $m]] = [$rules['full'], $rules['database']];
        if ([$full, $database] === ['all', 'all']) { return 'Keeps all backups'; }
        if ([$full, $database] === ['newest', 'newest']) { return 'Keeps the newest ' . $n . ' full and ' . $m . ' database ' . $s($m, 'backup'); }
        $part = static fn (string $kind, string $rule, int $count) => match ($rule) {
            'newest' => 'the newest ' . $count . ' ' . $kind . ' ' . $s($count, 'backup'),
            'age' => $kind . ' backups for ' . $count . ' ' . $s($count, 'day'),
            default => 'all ' . $kind . ' backups',
        };
        return 'Keeps ' . $part('full', $full, $n) . ', and ' . $part('database', $database, $m);
    }

    /** Why the AWS script can't be shown. Its bucket, user and key all carry the installation ID, which the first save makes. */
    public static function awsSetupBlocked(bool $initialized): string
    {
        return $initialized ? 'The installation ID can\'t be read. Fix the problem on the Backups tab first.'
            : 'Close, turn off Upload to S3, and save. Turn it back on and choose Set up in AWS.';
    }

    public static function dataFolderHelp(string $default): string
    {
        return 'Leave empty to use ' . $default . '. Must be outside Paymenter and any public web folder.';
    }

    /** $inUse is the default folder while the setting is empty, or null before setup and with a typed path. */
    public static function backupFolderHelp(?string $inUse): string
    {
        return ($inUse !== null ? self::inUse($inUse) . '.' : 'Leave empty for the data folder\'s backups subfolder.') . ' Must be private and outside Paymenter.';
    }

    public static function inUse(string $path): string { return 'Using ' . $path; }

    public static function storageTestHint(bool $s3, ?string $bucket): string
    {
        $target = $s3 ? 'the S3 bucket' . (filled($bucket) ? ' ' . $bucket : '') : 'the backup folder';
        return 'Writes, reads and deletes a small test file in ' . $target . '.';
    }

    public static function keepHint(array $places): string
    {
        if (!$places) { return ''; }
        return 'Cleanup keeps the newest verified backup of each type ' . implode(' and ', $places) . '. It also skips backups that failed a check'
            . (isset($places['s3']) ? ' and those waiting for upload to S3.' : '.');
    }

    public static function localCleanupWarning(int $full, int $database, bool $s3): string
    {
        return "Older backups beyond the newest $full full and $database database here" . ($s3 ? ', and beyond your S3 limits' : '');
    }

    public static function s3CleanupWarning(bool $s3, bool $copies): string
    {
        return ucfirst(implode(', and ', array_filter([$s3 ? 'Older backups beyond your S3 limits' : null, $copies ? 'copies on this server once they are verified in S3' : null])));
    }

    public static function cleanupConfirmation(array $pending, array $keepPlaces): string
    {
        $count = static fn (int $n) => $n . ($n === 1 ? ' backup' : ' backups');
        $places = array_filter([$pending['local'] ? $count($pending['local']) . ' ' . self::ON_SERVER : null,
            $pending['s3'] ? $count($pending['s3']) . ' ' . self::IN_S3 : null]);
        return ($places ? 'Deletes ' . implode(' and ', $places) . '. ' : '') . 'The newest verified backup of each type ' . implode(' and ', $keepPlaces) . ' is always kept.';
    }

    /** Short type names for the history table. */
    public const TYPES = [
        'full-quiesced' => 'Full',
        'database-online' => 'Database',
    ];

    /** What each type can bring back, for Create backup. */
    public const RESTORES = [
        'full-quiesced' => 'The database and all of Paymenter\'s files. Enough to restore the shop.',
        'database-online' => 'The database only. To restore, you also need the files from a full backup.',
    ];

    /** What each backup type holds, for the question hint beside its name. */
    public const TYPE_HINTS = [
        'full-quiesced' => 'The database and all Paymenter files, except logs, cache and sessions. The site stays online.',
        'database-online' => 'The database only. The site stays online. To restore, you also need Paymenter\'s files from a full backup.',
    ];

    public static function mode(?string $mode): string { return self::MODES[$mode] ?? 'Backup'; }

    public static function type(?string $mode): string { return self::TYPES[$mode] ?? 'Backup'; }

    /** "41 seconds", "3 minutes 12 seconds", "2 hours 5 minutes": the two largest parts. */
    public static function duration(float $seconds): string
    {
        $left = max(0, (int) round($seconds));
        $parts = [];
        foreach (['day' => 86400, 'hour' => 3600, 'minute' => 60, 'second' => 1] as $unit => $size) {
            $count = intdiv($left, $size);
            $left %= $size;
            if ($count > 0 || ($unit === 'second' && $parts === [])) { $parts[] = $count . ' ' . $unit . ($count === 1 ? '' : 's'); }
        }
        return implode(' ', array_slice($parts, 0, 2));
    }

    public static function bytes(?int $bytes): string
    {
        if ($bytes === null) { return '—'; }
        $units = ['bytes', 'KiB', 'MiB', 'GiB', 'TiB'];
        $value = (float) $bytes;
        $unit = 0;
        while ($value >= 1024 && $unit < count($units) - 1) { $value /= 1024; $unit++; }
        if ($unit === 0) { return $bytes . ' bytes'; }
        $number = number_format($value, $value < 10 ? 1 : 0, '.', ',');
        // Trim only a fractional zero; 10 GiB must never read as 1 GiB.
        if (str_ends_with($number, '.0')) { $number = substr($number, 0, -2); }
        return $number . ' ' . $units[$unit];
    }

    public const WEEKDAYS = [0 => 'Monday', 1 => 'Tuesday', 2 => 'Wednesday', 3 => 'Thursday', 4 => 'Friday', 5 => 'Saturday', 6 => 'Sunday'];

    /** Names for the storage drivers that full backups check. */
    public const STORES = [
        'maintenance' => 'Maintenance mode', 'cache' => 'Cache', 'session' => 'Sessions', 'queue' => 'Queue', 'filesystem' => 'File storage',
    ];
}
