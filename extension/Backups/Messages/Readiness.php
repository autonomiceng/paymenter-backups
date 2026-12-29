<?php
namespace Paymenter\Extensions\Others\Backups\Messages;

use Paymenter\Extensions\Others\Backups\Messages;
use Paymenter\Extensions\Others\Backups\Settings;

/** What a setup item says and how to fix it. */
final class Readiness
{
    /**
     * A setup item from engine readiness, as words and fixes. Context carries
     * only display data the page already holds: suggestions, detected jobs and
     * stores, the crontab user, the data folder, the command that sets a record aside and the last cron check-in.
     *
     * @return array{title: string, text: string, fixes: list<array{lead: ?string, code: string}>, action: ?array{kind: string, label: string, target: ?string}, tone: string}
     */
    public static function readinessItem(string $code, array $detail, array $context = []): array
    {
        $field = is_string($context['field'] ?? null) ? $context['field'] : null;
        $suggest = $context['suggestions'] ?? [];
        $user = $context['crontab_user'] ?? null;
        $settings = static fn (string $label, string $target) => ['kind' => 'settings', 'label' => $label, 'target' => $target];
        $item = static fn (string $title, string $text, array $fixes = [], ?array $action = null, string $tone = 'warning') => compact('title', 'text', 'fixes', 'action', 'tone');
        // Engine names for the same conditions.
        $code = ['continuous-worker-present' => 'worker-continuous', 'job-command-unsupported' => 'job-unparseable', 'job-discovery-failed' => 'discovery-failed',
            'job-discovery-incomplete' => 'discovery-failed', 'job-discovery-stale' => 'discovery-stale'][$code] ?? $code;
        if (in_array($code, ['private-root-invalid', 'private-root-unavailable'], true)
            && is_string($context['private_root_problem'] ?? null)) {
            return $item('Fix the data folder', $context['private_root_problem'], [], $settings('Go to Data folder', 'first-time-setup'));
        }
        // A history record the engine can't use, named by its family and ID.
        if (is_string($record = $detail['record'] ?? null)) {
            $run = str_starts_with($record, 'runs/');
            $file = ($context['data_folder'] ?? '') . '/' . $record . ($run ? '/journal.json' : '.json');
            $command = ['lead' => ($run ? 'No copy? Run' : 'If a scheduled backup must not start again, turn off its schedule first. Then run') . ' this on the server as ' . ($user ?: 'the site user') . '. It sets the file aside and says what to do next:', 'code' => $context['set_aside']($record)];
            return $item($code === 'private-state-permissions' ? 'Unsafe ' . ($run ? 'backup' : 'task') . ' record permissions'
                : 'A ' . ($run ? 'backup' : 'task') . ' record can\'t be read', 'Backups, cleanup and queued tasks are paused.', match (true) {
                $code === 'private-state-permissions' => [['lead' => 'The site user must own this file (0600) and its folder (0700):', 'code' => $file]],
                $run => [['lead' => 'Restore this file from a server backup with permissions 0600:', 'code' => $file], $command],
                // An older copy of a task could run again what was cancelled or done since.
                default => [$command],
            });
        }
        $job = is_string($detail['job'] ?? null) ? ($context['jobs'][$detail['job']] ?? null) : null;
        // A unit name alone does not identify the manager (system or user).
        if (($job['source'] ?? null) === 'systemd' && in_array($code, ['job-uncoordinated', 'job-unparseable', 'worker-continuous'], true)) {
            $queue = $job['kind'] === 'queue-worker';
            $lock = $job['lock'] ?? 'a lock file';
            return $item($queue ? 'Check the queue service' : 'Check the scheduler service',
                'Find ' . $job['label'] . ' in the system or site user’s systemd units. Check that ExecStart uses flock to hold ' . $lock . ' exclusively. '
                . ($queue ? 'The worker must finish between runs without restarting continuously.'
                    : 'Only one scheduler should run every minute across cron and systemd.'));
        }

        switch ($code) {
            case 'installation-not-initialized':
            case 'installation-missing':
                return $item('Save your settings', 'This creates the private data folder for backup history and saved keys.', [], $settings('Go to Settings', 'settings'), 'info');
            case 'scheduler-missing':
            case 'billing-guard-stale':
                $last = $context['last_tick'] ?? null;
                if ($code === 'billing-guard-stale' && ($context['cron_fresh'] ?? false)) {
                    return $item('Paymenter\'s billing check is out of date', 'Full backups wait until the cron job records Paymenter\'s billing time again. Check when it last ran, then look in the Laravel log.');
                }
                if ($context['cron_fresh'] ?? false) {
                    return $item('Find Paymenter’s scheduler', 'It runs but Backups can’t identify its lock. Check the site user’s crontab and systemd timers. Keep exactly one scheduler.');
                }
                $scheduler = null;
                foreach ($context['jobs'] ?? [] as $candidate) {
                    if ($candidate['kind'] === 'scheduler') { $scheduler = $candidate; break; }
                }
                $where = match ($scheduler['source'] ?? null) {
                    'systemd' => 'Check the timer for ' . $scheduler['label'] . ' in the system and site user’s systemd units.',
                    'crontab' => 'Check ' . $scheduler['label'] . ' in the crontab for ' . ($user ?: 'the site user') . '.',
                    default => 'Check the site user’s crontab and systemd timers.',
                };
                return $item('Paymenter’s scheduler hasn’t checked in', ($last ? 'It last ran ' . $last . '. ' : '') . $where . ' Exactly one scheduler should run every minute.');
            case 'storage-untested':
                return $item('Storage hasn’t been tested', 'A test must pass before you set or change the schedule.', [], ['kind' => 'storage-test', 'label' => '', 'target' => null], 'info');
            case 'job-uncoordinated':
            case 'job-unparseable':
            case 'worker-continuous':
                $queue = ($job['kind'] ?? null) === 'queue-worker';
                $title = match ($code) {
                    'worker-continuous' => 'The queue worker runs continuously',
                    'job-unparseable' => 'Backups can’t read a scheduled job',
                    default => $queue ? 'The queue job needs a lock' : 'The scheduler needs a lock',
                };
                if (($job['source'] ?? null) !== 'crontab') {
                    return $item($title, 'Check cron and systemd. Use a single scheduler and bounded queue jobs, each with an exclusive lock using flock.');
                }
                $line = $suggest[$queue ? 'queue' : 'scheduler'] ?? null;
                $where = 'Check ' . $job['label'] . ' in the crontab for ' . ($user ?: 'the site user') . '. ';
                return $item($title, $where . ($queue ? 'Each worker must finish and release its lock.' : 'Only one scheduler should run every minute.'),
                    $line ? [['lead' => 'Compare with this example. Keep the site’s own paths and options:', 'code' => $line]] : []);
            case 'job-locks-unverified':
                return $item('Check the job locks', Codes::error($code));
            case 'discovery-failed':
                return $item('Backups couldn\'t read the crontab', 'Full backups check every Paymenter cron job and worker for ' . ($user ?: 'the site user') . ' first. Check that the site user can run crontab -l.');
            case 'job-discovery-unknown':
                return $item('Cron jobs haven\'t been checked yet', 'The check runs from Paymenter\'s cron job every few minutes. Full backups wait for it.', [], null, 'info');
            case 'job-lock-unsafe':
                $lock = is_string($detail['lock'] ?? null) ? $detail['lock'] : null;
                return $item('A lock file is missing or unsafe', 'Use a regular file owned by ' . ($user ?: 'the site user') . ' with permissions 0600. Do not use a symbolic link.',
                    $lock ? [['lead' => null, 'code' => $lock]] : []);
            case 'job-lock-override-mismatch':
                return $item('Lock files (override) don’t match', 'Compare the list under Advanced with the lock files the scheduler and queue jobs actually use.', [], $settings('Check lock files', 'job-lock-paths'));
            case 'tool-capability-unsupported':
                return $item('A backup program lacks a required feature', Codes::error($code), [], $settings('Go to Programs', 'programs'));
            case 'discovery-stale':
                return $item('The cron job check is out of date', 'It refreshes every few minutes while Paymenter\'s cron job runs.', [], null, 'info');
            case 'app-key-not-in-backup':
                return $item('The app keys don’t match', 'Compare ' . ($context['env_path'] ?? 'Paymenter’s .env')
                    . ' with the running site. APP_KEY must match its current key and APP_PREVIOUS_KEYS its previous keys, separated by commas. Preserve the original keys.');
            case 'external-durable-state-unsupported':
                $stores = array_values(array_filter((array) ($detail['stores'] ?? ($context['unsupported_stores'] ?? [])), 'is_array'));
                $drivers = array_values(array_unique(array_filter(array_map(static fn ($store) => is_string($store['driver'] ?? null) ? $store['driver'] : null, $stores))));
                $named = $drivers === ['redis'] ? 'Redis' : ($drivers ? implode(', ', $drivers) : 'the outside service');
                $kinds = array_values(array_unique(array_filter(array_map(static fn ($store) => strtolower(Messages::STORES[$store['kind'] ?? ''] ?? ''), $stores))));
                $last = array_pop($kinds);
                $moved = $last === null ? 'Paymenter\'s data' : 'the ' . ($kinds ? implode(', ', $kinds) . ' and ' : '') . $last;
                $lines = [];
                foreach ($stores as $store) {
                    if (is_string($store['env'] ?? null) && is_string($store['suggest'] ?? null)) { $lines[] = $store['env'] . '=' . $store['suggest']; }
                }
                $fixes = array_map(static fn ($line, $index) => ['lead' => $index === 0 ? 'Plan the data migration first. Check these settings in ' . ($context['env_path'] ?? '.env') . ' against the running configuration.' . (in_array('session', array_column($stores, 'kind'), true) ? ' Changing session storage signs users out.' : '') : null, 'code' => $line], $lines, array_keys($lines));
                return $item('Backups can’t copy ' . $moved . ' in ' . $named, 'Full backups need this data on the server or in the database.', $fixes);
            case 'maintenance-driver-unsupported':
                return $item('Use file-based maintenance mode', 'Full backups show Paymenter\'s maintenance page and need it stored as a file.', [['lead' => 'Check this setting in ' . ($context['env_path'] ?? '.env') . ':', 'code' => 'APP_MAINTENANCE_DRIVER=file']]);
            case 'full-host-assumptions-acknowledgement-required':
                return $item('Confirm nothing else writes to Paymenter', 'Cron jobs and workers are paused during a full backup. Other programs aren\'t.', [], $settings('Confirm in Settings', 'before-backups-run'));
            case 'no-concurrent-ddl-acknowledgement-required':
                return $item('Confirm updates don\'t run during backups', 'A Paymenter update or migration during a backup can leave the copy unusable.', [], $settings('Confirm in Settings', 'before-backups-run'));
            case 's3-credentials-required':
                return $item('Add your S3 access keys', 'Backups can\'t upload to S3 without keys.', [], $settings('Go to S3 settings', 's3'));
            case 'remote-configuration-required':
                return $item('Enter your S3 bucket', 'Backups can\'t upload to S3 without a bucket name.', [], $settings('Go to S3 settings', 's3'));
            case 'plaintext-offsite-acknowledgement-required':
                return $item('Confirm unencrypted uploads', 'Encryption is off, so backups in S3 won\'t be encrypted. Confirm this, or turn encryption on.', [], $settings('Go to S3 settings', 's3'));
            case 'archive-key-required':
                return $item('Create a recovery key', 'Backups in S3 are encrypted with a recovery key. Save settings with "Encrypt backups in S3" on to create one.', [], $settings('Go to S3 settings', 's3'));
            case 'archive-key-save-required':
                return $item('Save your recovery key', ($context['uploads_wait_for_key'] ?? true) ? 'Uploads start after you do. Without this key, backups in S3 can\'t be restored if this server is lost.'
                    : 'Uploads use the old key until you save the new one and confirm.', [], ['kind' => 'recovery-key', 'label' => '', 'target' => null]);
            case 'archive-encryption-tool-missing':
            case 'archive-encryption-tool-unusable':
                $path = $detail['path'] ?? ($context['tools']['gpg']['resolved'] ?? null) ?? ($context['tools']['gpg']['configured'] ?? null);
                return $item('Install GnuPG', 'Backups use gpg with gpg-agent and gpgconf to encrypt uploads to S3' . (is_string($path) && $path !== '' ? '. It wasn\'t usable at ' . $path : ', and it wasn\'t found') . '. Install the complete gnupg package, or set its path under Programs.', [], $settings('Go to Programs', 'programs'));
            case 'tool-unavailable':
                $tool = is_string($detail['tool'] ?? null) ? $detail['tool'] : null;
                $name = Settings::LABELS[$tool][0] ?? 'A required program';
                $path = is_string($detail['path'] ?? null) && $detail['path'] !== '' ? $detail['path'] : null;
                return $item($name . ' not found', ($path ? 'Nothing usable at ' . $path . '. ' : '') . 'Fix the path under Programs, or leave it empty to detect it.', [], $settings('Go to Programs', 'programs'));
            case 'gzip-busybox':
                return $item('Install GNU gzip', Codes::error($code), [], $settings('Go to Programs', 'programs'));
            case 'disk-reserve-exceeded':
                return $item('Too little free disk space', 'Free space on the server until it exceeds the Keep free limit.', [], $settings('Check space limits', 'storage'));
            case 'archive-key-unavailable':
                return $item('Recovery key missing', 'Import the original recovery key and fingerprint on the server.',
                    [], ['kind' => 'help', 'label' => 'Import instructions', 'target' => 'import-key']);
            case 'document-roots-invalid':
                $section = $context['public_folders'] ?? 'public-folders';
                return $item('Public web folders need correction', 'List every other public web folder, one full path per line.', [], $settings('Check public folders', $section));
            case 's3-tls-required':
            case 's3-endpoint-invalid':
                return $item('Invalid S3 endpoint', Codes::error($code), [], $settings('Go to S3 settings', 's3'));
            case 's3-prefix-invalid':
                return $item('Invalid folder in bucket', Codes::error($code), [], $settings('Go to S3 settings', 's3'));
            case 'schedule-overlaps-billing':
                return $item('Full backups overlap billing', 'Choose a time outside the billing window.', [], $settings('Change schedule', 'schedule'));
            case 'tool-path-invalid':
                return $item('Invalid program path', Codes::error($code), [], $settings('Go to Programs', 'programs'));
            case 'storage-required':
                return $item('No storage selected', Codes::error($code), [], $settings('Go to Settings', 'storage'));
            case 'billing-settings-unreadable':
                return $item('Set Paymenter\'s billing time', 'Backups avoid Paymenter\'s daily billing run and need its time. Save "Cron Job Time" in Paymenter\'s settings.');
            case 'recovery-required':
            case 'maintenance-ownership-uncertain':
            case 'process-state-uncertain':
                return $item('A full backup didn\'t finish cleanly', 'The site may still be in maintenance mode. As the site user, see what needs fixing (this changes nothing):',
                    [['lead' => null, 'code' => 'paymenter_backups recover']], ['kind' => 'help', 'label' => 'Recovery steps', 'target' => 'command-line'], 'danger');
            case 'billing-window-protected':
                return $item('Waiting for the billing run', Codes::error($code), [], null, 'info');
            case 'job-lock-busy':
            case 'busy':
                return $item('Waiting for a running task', Codes::error($code), [], null, 'info');
            case 'schedule-field-invalid':
                return $item('Invalid schedule', 'Check the days and times selected for backups.', [], $settings('Change schedule', 'schedule'));
            case 'config-invalid':
                return $item('Invalid backup settings', 'Review the saved settings and correct any errors.', [], $settings('Go to Settings', 'settings'));
        }
        // Use the same cause and next step as Details. Never turn an unknown engine value into page text.
        [$reason, $next] = Codes::reasonAndNext($code);
        $target = match ($code) {
            'python-binary-invalid' => 'program-python',
            'php-binary-mismatch' => 'program-php',
            'engine-unavailable' => 'programs',
            'destination-unsafe', 'destination-inside-docroot', 'local-byte-budget-exceeded' => 'storage',
            default => $field ? 'settings' : null,
        };
        return $item(rtrim($reason, '.'), $next ?? '', [], $target ? $settings(Messages::GO_TO_SETTINGS, $target) : null);
    }

    /** Give each reason once, both before submission and if readiness changes while the dialog is open. */
    public static function reasons(array $items): string
    {
        $brief = static fn (array $item) => rtrim($item['title'], '.') . '.';
        return implode(' ', array_unique(array_map($brief, $items)));
    }
}
