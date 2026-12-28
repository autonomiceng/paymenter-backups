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
     * stores, the crontab user, the data folder, the command that sets a record aside and the last cron check-in. A problem without
     * words of its own has no title, only what its error says.
     *
     * @return array{title: ?string, text: string, fixes: list<array{lead: ?string, code: string}>, action: ?array{kind: string, label: string, target: ?string}, tone: string}
     */
    public static function readinessItem(string $code, array $detail, array $context = []): array
    {
        $field = is_string($context['field'] ?? null) ? $context['field'] : null;
        $suggest = $context['suggestions'] ?? [];
        $user = $context['crontab_user'] ?? null;
        $cronLead = 'Add this line with crontab -e as ' . ($user ?: 'the site user') . ', in place of any Paymenter scheduler line already there:';
        $scheduler = filled($suggest['scheduler'] ?? null) ? [['lead' => $cronLead, 'code' => $suggest['scheduler']]] : [];
        $settings = static fn (string $label, string $target) => ['kind' => 'settings', 'label' => $label, 'target' => $target];
        $item = static fn (?string $title, string $text, array $fixes = [], ?array $action = null, string $tone = 'warning') => compact('title', 'text', 'fixes', 'action', 'tone');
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
            return $item('A ' . ($run ? 'backup' : 'task') . ' record can\'t be read', 'Backups, cleanup and queued tasks wait, because it may hold unfinished work.', match (true) {
                $code === 'private-state-permissions' => [['lead' => 'Check the owner and permissions of this file and its folder:', 'code' => $file]],
                $run => [['lead' => 'Restore this file from a backup of the server:', 'code' => $file], $command],
                // An older copy of a task could run again what was cancelled or done since.
                default => [$command],
            });
        }
        $job = is_string($detail['job'] ?? null) ? ($context['jobs'][$detail['job']] ?? null) : null;
        if ($job === null && $code === 'worker-continuous') {
            foreach ($context['jobs'] ?? [] as $candidate) { if (($candidate['coordination'] ?? null) === 'continuous') { $job = $candidate; break; } }
        }
        $jobName = $job ? ($job['command'] ?: $job['label']) : null;
        $queueFix = filled($suggest['queue'] ?? null) ? [['lead' => 'Add this line with crontab -e as ' . ($user ?: 'the site user') . ':', 'code' => $suggest['queue']]] : [];

        switch ($code) {
            case 'private-state-permissions':
                return $item('File permissions', Codes::error($code));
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
                    return $item('Find Paymenter\'s cron job', 'Paymenter\'s scheduler runs, but not from a cron job Backups can read for ' . ($user ?: 'the site user') . '. Full backups need to pause it with a lock file.', $scheduler);
                }
                return $last
                    ? $item('Paymenter\'s cron job isn\'t running', 'It last ran ' . $last . '. Backups, uploads and checks wait until it runs again.', $scheduler)
                    : $item('Add Paymenter\'s cron job', 'Backups, uploads and checks run from it, once a minute. It hasn\'t run yet.', $scheduler);
            case 'storage-untested':
                return $item('Test storage', 'The schedule can\'t be set or changed until a test passes. Backups you create yourself can already upload to S3.', [], ['kind' => 'storage-test', 'label' => '', 'target' => null], 'info');
            case 'job-uncoordinated':
                $isQueue = ($job['kind'] ?? null) === 'queue-worker';
                $fix = $isQueue ? $queueFix : $scheduler;
                if ($fix) { $fix[0]['lead'] = 'Replace the ' . ($isQueue ? 'queue' : 'Paymenter') . ' line in crontab -e as ' . ($user ?: 'the site user') . ' with:'; }
                return $item('Add a lock file to the ' . ($isQueue ? 'queue job' : 'cron job'), 'Full backups use it to pause the job while they copy.', $fix);
            case 'job-unparseable':
                $fix = (($job['kind'] ?? null) === 'queue-worker') ? $queueFix : $scheduler;
                if ($fix) { $fix[0]['lead'] = 'Backups can\'t read this line. Replace it with:'; }
                return $item('Backups can\'t read a cron job', 'Full backups need to know which lock file each Paymenter job uses.',
                    [...($jobName ? [['lead' => 'Now:', 'code' => $jobName]] : []), ...$fix]);
            case 'worker-continuous':
                $unit = ($job['source'] ?? null) === 'systemd' ? ($job['label'] ?? null) : null;
                $fixes = [];
                if ($unit) { $fixes[] = ['lead' => null, 'code' => 'systemctl disable --now ' . $unit]; }
                elseif ($jobName) { $fixes[] = ['lead' => 'Now:', 'code' => $jobName]; }
                return $item('Run the queue worker from cron', ($unit ?: 'The queue worker') . ' never stops, so full backups can\'t pause it. ' . ($unit ? 'Turn it off:' : 'Stop it first.'), [...$fixes, ...$queueFix]);
            case 'job-locks-unverified':
                return $item('Add lock files to Paymenter\'s cron jobs', 'Full backups use lock files to pause cron jobs and queue workers while the database and files are copied.', $scheduler);
            case 'discovery-failed':
                return $item('Backups couldn\'t read the crontab', 'Full backups check every Paymenter cron job and worker for ' . ($user ?: 'the site user') . ' first. Check that the site user can run crontab -l.');
            case 'job-discovery-unknown':
                return $item('Cron jobs haven\'t been checked yet', 'The check runs from Paymenter\'s cron job every few minutes. Full backups wait for it.', [], null, 'info');
            case 'job-lock-unsafe':
                $lock = is_string($detail['lock'] ?? null) ? $detail['lock'] : null;
                return $item('Fix a lock file' . ($lock ? ': ' . $lock : ''), 'It must be a regular file owned by the site user, with permissions 600. Create it with:',
                    $lock ? [['lead' => null, 'code' => 'touch ' . self::shellWord($lock) . ' && chmod 600 ' . self::shellWord($lock)]] : []);
            case 'job-lock-override-mismatch':
                return $item('Lock files (override) don\'t match', 'The lock files under Advanced must be exactly the ones your cron jobs use. Clear the field to use the detected ones.', [], $settings('Go to Advanced', 'advanced'));
            case 'tool-capability-unsupported':
                return $item('A binary lacks a needed feature', Codes::error($code), [], $settings('Go to Programs', 'advanced'));
            case 'discovery-stale':
                return $item('The cron job check is out of date', 'It refreshes every few minutes while Paymenter\'s cron job runs.', $scheduler, null, 'info');
            case 'app-key-not-in-backup':
                return $item('The keys in .env don’t match Paymenter', 'A restored site could lose access to encrypted settings. Database backups can continue. ' . Codes::error($code));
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
                $fixes = array_map(static fn ($line, $index) => ['lead' => $index === 0 ? 'Set this in ' . ($context['env_path'] ?? '.env') . ', then run php artisan config:cache if you cache config. Users are logged out once.' : null, 'code' => $line], $lines, array_keys($lines));
                return $item('Move ' . $moved . ' out of ' . $named, 'Full backups can\'t copy data held outside Paymenter.', $fixes);
            case 'maintenance-driver-unsupported':
                return $item('Use file-based maintenance mode', 'Full backups show Paymenter\'s maintenance page and need it stored as a file.', [['lead' => 'Set this in ' . ($context['env_path'] ?? '.env') . ':', 'code' => 'APP_MAINTENANCE_DRIVER=file']]);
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
                return $item('Install GnuPG', 'Backups use gpg with gpg-agent and gpgconf to encrypt uploads to S3' . (is_string($path) && $path !== '' ? '. It wasn\'t usable at ' . $path : ', and it wasn\'t found') . '. Install the complete gnupg package, or set its path under Programs.', [], $settings('Go to Programs', 'advanced'));
            case 'tool-unavailable':
                $tool = is_string($detail['tool'] ?? null) ? $detail['tool'] : null;
                $name = Settings::LABELS[$tool][0] ?? 'A required binary';
                $path = is_string($detail['path'] ?? null) && $detail['path'] !== '' ? $detail['path'] : null;
                return $item($name . ' not found', ($path ? 'Nothing usable at ' . $path . '. ' : '') . 'Fix the path under Programs, or leave it empty to detect it.', [], $settings('Go to Programs', 'advanced'));
            case 'gzip-busybox':
                return $item('Install GNU gzip', Codes::error($code), [], $settings('Go to Programs', 'advanced'));
            case 'timezone-data-unavailable':
                return $item('Install time zone data', Codes::error($code), [], $settings('Go to Settings', 'settings'));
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
            case 'config-invalid':
            case 'schedule-field-invalid':
                return $item('Check your settings', Codes::error($code), [], $settings('Go to Settings', 'settings'));
        }
        return $item(Codes::known($code) ? null : 'Backups can\'t start', Codes::error($code), [], $field ? $settings('Go to Settings', 'settings') : null);
    }

    /** Give each reason once, both before submission and if readiness changes while the dialog is open. */
    public static function reasons(array $items): string
    {
        $brief = static fn (array $item) => $item['title'] === null ? $item['text'] : $item['title'] . '.';
        return implode(' ', array_unique(array_map($brief, $items)));
    }

    private static function shellWord(string $word): string
    {
        return preg_match('~^[A-Za-z0-9_@%+=:,./-]+$~D', $word) ? $word : escapeshellarg($word);
    }
}
