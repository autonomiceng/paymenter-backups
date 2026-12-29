<?php
namespace Paymenter\Extensions\Others\Backups\Messages;

use Paymenter\Extensions\Others\Backups\Messages;
use Paymenter\Extensions\Others\Backups\Settings;

/** What a setup item says and how to fix it. */
final class Readiness
{
    /**
     * A setup item from engine readiness, as words and fixes. Context carries
     * only display data the page already holds: detected jobs and
     * stores, the crontab user, the data folder, the command that sets a record aside and the last cron check-in.
     *
     * @return array{title: non-empty-string, text: non-empty-string, fixes: list<array{lead: ?string, code: string}>, action: ?array{kind: string, label: string, target: ?string}, tone: string}
     */
    public static function readinessItem(string $code, array $detail, array $context): array
    {
        $field = is_string($context['field'] ?? null) ? $context['field'] : null;
        $user = $context['crontab_user'] ?? null;
        $settings = static fn (string $label, string $target) => ['kind' => 'settings', 'label' => $label, 'target' => $target];
        $item = static function (string $title, ?string $text, array $fixes = [], ?array $action = null, string $tone = 'warning'): array {
            // Even an empty error or a one-line notice from another engine version needs a heading and a next step.
            $title = trim($title) ?: 'Backups couldn’t finish the check';
            $text = $text ?: Codes::CHECK_TASK;
            return compact('title', 'text', 'fixes', 'action', 'tone');
        };
        // Engine names for the same conditions.
        $code = ['continuous-worker-present' => 'worker-continuous', 'job-command-unsupported' => 'job-unparseable', 'job-discovery-failed' => 'discovery-failed',
            'job-discovery-stale' => 'discovery-stale'][$code] ?? $code;
        if (in_array($code, ['private-root-invalid', 'private-root-unavailable'], true)
            && is_string($context['private_root_problem'] ?? null)) {
            return $item($code === 'private-root-invalid' ? 'Invalid data folder' : 'Data folder unavailable', $context['private_root_problem'], [], $settings('Go to Data folder', 'first-time-setup'));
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
        // The engine can see a running process without identifying its launcher.
        $jobTitle = match ($code) {
            'worker-continuous' => 'A job runs continuously',
            'job-unparseable' => 'Unsupported job command',
            'job-uncoordinated' => 'A job needs an exclusive lock',
            'job-locks-unverified' => 'Job locks couldn’t be verified',
            'discovery-failed' => 'Backups couldn’t read the crontab',
            'job-discovery-incomplete' => 'Job check incomplete',
            'job-discovery-unknown' => 'Jobs haven’t been checked yet',
            'discovery-stale' => 'The job check is out of date',
            'scheduler-missing' => ($context['cron_fresh'] ?? false) ? 'Scheduler not identified' : 'The scheduler hasn’t checked in',
            default => null,
        };
        if ($jobTitle !== null) {
            if ($code === 'scheduler-missing') {
                foreach ($context['jobs'] ?? [] as $candidate) {
                    if ($candidate['kind'] === 'scheduler') { $job = $candidate; break; }
                }
            }
            $source = match ($job['source'] ?? null) {
                'crontab' => 'Crontab for ' . ($user ?: 'the site user') . ', ' . $job['label'],
                'systemd' => 'Systemd service ' . $job['label'],
                default => null,
            };
            $found = $source ?? match ($code) {
                'discovery-failed' => 'Site account: ' . ($user ?: 'unknown'),
                'job-discovery-incomplete' => 'Check that the site account can list its scheduled jobs and services.',
                'job-discovery-unknown', 'discovery-stale' => 'The scheduler refreshes this check every few minutes.',
                default => 'Backups couldn’t tell what starts this job.',
            };
            if (preg_match('/\b(schedule:run|schedule:work|queue:work|queue:listen|horizon)\b/', $job['command'] ?? '', $command)) {
                $found .= ' (' . $command[1] . ')';
            }
            if ($code === 'scheduler-missing' && ($context['last_tick'] ?? null)) { $found = 'Last check-in ' . $context['last_tick'] . '. ' . $found; }
            return $item($jobTitle, $found) + ['job' => true];
        }

        switch ($code) {
            case 'installation-not-initialized':
            case 'installation-missing':
                return $item('Save your settings', 'This creates the private data folder for backup history and saved keys.', [], $settings('Go to Settings', 'settings'), 'info');
            case 'billing-guard-stale':
                return $item('The billing check is out of date', 'Check the scheduler’s last run and the Laravel log. Full backups wait until the scheduler records the billing time again.');
            case 'storage-untested':
                return $item(($detail['stale'] ?? false) ? 'Storage settings changed since the last test' : 'Storage hasn’t been tested', 'A test must pass before you set or change the schedule.', [], ['kind' => 'storage-test', 'label' => '', 'target' => null], 'info');
            case 'job-lock-unsafe':
                $lock = is_string($detail['lock'] ?? null) ? $detail['lock'] : null;
                return $item('A lock file is missing or unsafe', 'Use a regular file owned by ' . ($user ?: 'the site user') . ' with permissions 0600. Do not use a symbolic link.',
                    $lock ? [['lead' => null, 'code' => $lock]] : []);
            case 'job-lock-override-mismatch':
                return $item('Lock files (override) don’t match', 'Compare the list under Advanced with the lock files the scheduler and queue jobs actually use.', [], $settings('Check lock files', 'job-lock-paths'));
            case 'tool-capability-unsupported':
            case 'tool-path-invalid':
            case 'tool-unavailable':
                // The first failure also arrives as a settings error, with just the field name.
                $tool = is_string($detail['tool'] ?? null) ? $detail['tool'] : $field;
                $name = match ($tool) {
                    'dump' => 'Database export program',
                    'mysql' => 'Database client',
                    default => Settings::LABELS[$tool][0] ?? 'Backup program',
                };
                $path = $detail['path'] ?? $context['tools'][$tool]['resolved'] ?? $context['tools'][$tool]['configured'] ?? null;
                $needed = Codes::requiredProgram($tool);
                $action = $settings('Go to Programs', 'programs');
                return match ($code) {
                    'tool-capability-unsupported' => $item($name . ' is incompatible', 'Enter the full path to ' . $needed . '.', [], $action),
                    'tool-path-invalid' => $item($name . ' path is invalid', 'Enter the full path to ' . $needed . ' or clear the field for automatic detection.', [], $action),
                    default => $item($name . ' not found', is_string($path) && $path !== ''
                        ? 'Check the path ' . $path . ' or clear it to detect the program automatically.'
                        : 'Install ' . $needed . ' or enter its full path.', [], $action),
                };
            case 'app-key-not-in-backup':
                return $item('The app keys don’t match', 'Compare ' . ($context['env_path'] ?? 'Paymenter’s .env')
                    . ' with the running site. APP_KEY must match its current key and APP_PREVIOUS_KEYS its previous keys, separated by commas. Preserve the original keys.');
            case 'external-durable-state-unsupported':
                $stores = array_values(array_filter((array) ($detail['stores'] ?? ($context['unsupported_stores'] ?? [])), 'is_array'));
                $drivers = array_values(array_unique(array_filter(array_map(static fn ($store) => is_string($store['driver'] ?? null) ? $store['driver'] : null, $stores))));
                $named = $drivers === ['redis'] ? 'Redis' : ($drivers ? implode(', ', $drivers) : 'the outside service');
                $kinds = array_values(array_unique(array_filter(array_map(static fn ($store) => strtolower(Messages::STORES[$store['kind'] ?? ''] ?? ''), $stores))));
                $last = array_pop($kinds);
                $moved = $last === null ? 'the site’s data' : 'the ' . ($kinds ? implode(', ', $kinds) . ' and ' : '') . $last;
                $lines = [];
                foreach ($stores as $store) {
                    if (is_string($store['env'] ?? null) && is_string($store['suggest'] ?? null)) { $lines[] = $store['env'] . '=' . $store['suggest']; }
                }
                $fixes = array_map(static fn ($line, $index) => ['lead' => $index === 0 ? 'Plan the data migration first. Check these settings in ' . ($context['env_path'] ?? '.env') . ' against the running configuration.' . (in_array('session', array_column($stores, 'kind'), true) ? ' Changing session storage signs users out.' : '') : null, 'code' => $line], $lines, array_keys($lines));
                return $item('Backups can’t copy ' . $moved . ' in ' . $named, 'Full backups need this data on the server or in the database.', $fixes);
            case 'maintenance-driver-unsupported':
                return $item('Use file-based maintenance mode', 'Full backups need the maintenance page stored as a file.', [['lead' => 'Check this setting in ' . ($context['env_path'] ?? '.env') . ':', 'code' => 'APP_MAINTENANCE_DRIVER=file']]);
            case 'full-host-assumptions-acknowledgement-required':
                return $item('Check what else writes to the site', 'Cron jobs and workers are paused during a full backup. Other programs aren\'t.', [], $settings('Confirm in Settings', 'before-backups-run'));
            case 'no-concurrent-ddl-acknowledgement-required':
                return $item('Confirm updates don\'t run during backups', 'An update or database migration during a backup can leave the copy unusable.', [], $settings('Confirm in Settings', 'before-backups-run'));
            case 's3-credentials-required':
                return $item('S3 access keys missing', 'Enter the access key ID and secret access key from your provider.', [], $settings('Go to S3 settings', 's3'));
            case 'remote-configuration-required':
                return $item('S3 bucket missing', 'Enter the name of the bucket that will hold your backups.', [], $settings('Go to S3 settings', 's3'));
            case 'plaintext-offsite-acknowledgement-required':
                return $item('Upload encryption is off', 'Turn on encryption or confirm you want to upload unencrypted backups.', [], $settings('Go to S3 settings', 's3'));
            case 'archive-key-required':
                return $item('Create a recovery key', 'Save settings with "Encrypt uploads" on.', [], $settings('Go to S3 settings', 's3'));
            case 'archive-key-mismatch':
            case 'archive-key-invalid':
                $short = $context['key_short'] ?? null;
                $find = is_string($short) && preg_match('/^[a-f0-9]{16}$/D', $short)
                    ? 'Find the original recovery key file whose fingerprint starts with ' . $short . '.'
                    : 'Find the original recovery key file saved outside this server.';
                return $item($code === 'archive-key-mismatch' ? 'The saved key failed its fingerprint check' : 'Invalid recovery key record',
                    $find . ' The server owner can check it by restoring a separate copy.', [],
                    ['kind' => 'guide', 'label' => 'Recovery steps', 'target' => 'recovery-key-mismatch']);
            case 'archive-key-save-required':
                return $item('Save your recovery key', ($context['uploads_wait_for_key'] ?? true) ? 'Uploads start after you do. Without this key, backups in S3 can\'t be restored if this server is lost.'
                    : 'Uploads use the old key until you save the new one and confirm.', [], ['kind' => 'recovery-key', 'label' => '', 'target' => null]);
            case 'archive-encryption-tool-missing':
            case 'archive-encryption-tool-unusable':
                $path = $context['tools']['gpg']['configured'] ?? null;
                $fix = is_string($path) && $path !== ''
                    ? 'Replace ' . $path . ' with the full path to gpg or clear the field for automatic detection. GnuPG needs gpg-agent and gpgconf.'
                    : 'Install the complete gnupg package on the server, including gpg-agent and gpgconf.';
                return $item($code === 'archive-encryption-tool-missing' ? 'GnuPG not found' : 'GnuPG can’t encrypt uploads',
                    $fix, [], $settings('Go to Programs', 'programs'));
            case 'gzip-busybox':
                return $item('BusyBox gzip is incompatible', 'Enter the full path to GNU gzip.', [], $settings('Go to Programs', 'programs'));
            case 'disk-reserve-exceeded':
                return $item('Too little free disk space', 'Free space on the server until it exceeds the Keep free limit.', [], $settings('Check space limits', 'storage'));
            case 'archive-key-unavailable':
                return $item('Recovery key missing', 'Import the original recovery key and fingerprint on the server.',
                    [], ['kind' => 'help', 'label' => 'Import instructions', 'target' => 'import-key']);
            case 'document-roots-invalid':
                return $item('Public web folders need correction', 'List every other public web folder, one full path per line.', [], $settings('Check public folders', $context['public_folders']));
            case 's3-tls-required':
                return $item('S3 requires HTTPS', Codes::error($code), [], $settings('Go to S3 settings', 's3'));
            case 's3-endpoint-invalid':
                return $item('Invalid S3 endpoint', Codes::error($code), [], $settings('Go to S3 settings', 's3'));
            case 's3-prefix-invalid':
                return $item('Invalid folder in bucket', Codes::error($code), [], $settings('Go to S3 settings', 's3'));
            case 'schedule-overlaps-billing':
                return $item('Full backups overlap billing', 'Choose a time outside the billing window.', [], $settings('Change schedule', 'schedule'));
            case 'storage-required':
                return $item('No storage selected', Codes::error($code), [], $settings('Go to Settings', 'storage'));
            case 'billing-settings-unreadable':
                return $item('Set the billing time', 'Full backups avoid the daily billing run. Save "Cron Job Time" in Paymenter\'s settings.');
            case 'recovery-required':
            case 'maintenance-ownership-uncertain':
            case 'process-state-uncertain':
                $title = match ($code) {
                    'maintenance-ownership-uncertain' => 'The site may still be in maintenance mode',
                    'process-state-uncertain' => 'A backup process may still be running',
                    default => 'A full backup didn’t finish cleanly',
                };
                return $item($title, ($code === 'recovery-required' ? 'The site may still be in maintenance mode. ' : '') . 'As the site user, check what needs fixing (this changes nothing):',
                    [['lead' => null, 'code' => 'paymenter_backups recover']], ['kind' => 'help', 'label' => 'Recovery steps', 'target' => 'command-line'], 'danger');
            case 'billing-window-protected':
                return $item('Waiting for the billing run', Codes::error($code), [], null, 'info');
            case 'job-lock-busy':
                return $item('Waiting for a scheduled job', 'Backups will try again next minute.', [], null, 'info');
            case 'busy':
                return $item('Waiting for a running task', Codes::error($code), [], null, 'info');
            case 'schedule-field-invalid':
                return $item('Invalid schedule', 'Check the days and times selected for backups.', [], $settings('Change schedule', 'schedule'));
            case 'config-invalid':
                $label = isset(Settings::LABELS[$field]) ? Settings::name($field) : null;
                return $item('Invalid backup settings', $label ? 'Check the saved value for “' . $label . '”.' : 'Check the saved values in Settings.', [], $settings('Go to Settings', 'settings'));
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
        return $item(rtrim($reason, '.'), $next, [], $target ? $settings(Messages::GO_TO_SETTINGS, $target) : null);
    }

    /** Give each reason once, both before submission and if readiness changes while the dialog is open. */
    public static function reasons(array $items): string
    {
        $brief = static fn (array $item) => rtrim($item['title'], '.') . '.';
        return implode(' ', array_unique(array_map($brief, $items)));
    }
}
