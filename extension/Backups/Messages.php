<?php
namespace Paymenter\Extensions\Others\Backups;

/** Every administrator-facing sentence for engine codes, statuses, tasks and setup items. */
final class Messages
{
    public const INSTALLATION_TITLE = 'Checks';
    public const INSTALLATION_CHECKS = ['tools' => 'Tools', 'scheduler' => 'Cron job', 'observer' => 'Health check',
        'private_state' => 'Data folder', 'local_storage' => 'This server', 'offsite' => 'S3'];

    /** @return array{0: string, 1: ?string} An error's first sentence, what happened, then the rest, what to do. */
    public static function reasonAndNext(?string $code): array
    {
        $text = self::error($code);
        return preg_match('/^(.+?[.!?])\s+(\S.*)$/s', $text, $parts) ? [$parts[1], $parts[2]] : [$text, null];
    }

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
            'full:offsite' => 'Full backups in offsite storage', 'database:offsite' => 'Database backups in offsite storage'];
        if (!isset($labels[$key]) || !in_array($reason, ['backup-failed', 'backup-overdue'], true)) {
            throw new \RuntimeException('observer-result-invalid');
        }
        $state = $reason === 'backup-failed' ? 'have failed' : 'are overdue';
        $kind = strtok($key, ':');
        // The cause can change before the mail goes out, so the mail leaves it to the page.
        $next = str_ends_with($key, ':offsite')
            ? "Open Backups and check the status of {$kind} backups. Create a {$kind} backup if needed, then confirm a usable copy is in S3."
            : 'Open Backups and check any notes for this backup type. Check free disk space and fix any reported problem. Check scheduler and worker logs if a task is stuck, then confirm a new backup finishes.';
        return ['subject' => 'Backups: ' . strtolower($labels[$key]) . ' need attention',
            'body' => $labels[$key] . ' ' . $state . '. Automatic recovery has not produced a current usable copy. ' . $next];
    }

    private const ERRORS = [
        'scheduler-not-running' => 'No scheduled check-in from Paymenter\'s cron job or timer in the last five minutes. Start the cron job or timer, then wait for the next minute.',
        'observer-not-run' => 'Add the separate health check cron job from INSTALL.md, then run php artisan backups:observe as the site user.',
        'observer-stale' => 'The independent backup observer has not completed a healthy check within 15 minutes. Check its separate host cron job and logs, then run artisan backups:observe again.',
        'local-storage-not-ready' => 'Local backup storage isn\'t ready. Save your settings to create the backup folder or run php artisan backups:readiness --prepare. If that fails, check the site user\'s storage permissions and quota.',
        'backup-folder-not-created' => 'Save settings to create the backup folder.',
        'observer-result-invalid' => 'The backup incident check returned an invalid result. Check the installed Backups files and run backups:observe again.',
        'staff-mail-not-configured' => 'Backup alert email pending. Check Paymenter\'s system email address, enable system mail and rerun backups:observe.',
        // Scheduling and admission
        'busy' => 'Another backup task was running. This one will try again next minute.',
        'config-changed' => 'Settings changed while you were saving. Open Settings again and re-enter your changes.',
        'config-save-outcome-unknown' => 'Backups are paused because the save couldn\'t be confirmed. Refresh and check your settings. If you tried to change S3 keys, re-enter or remove them. Save again.',
        'config-save-failed' => 'Setup didn\'t finish. Open Settings again and check what was saved.',
        'config-coordination-required' => 'Save couldn\'t lock the settings. Run the normal Save command again.',
        'config-save-incomplete' => 'Save didn\'t finish. Open Settings again and check your settings and keys.',
        'config-write-outcome-unknown' => 'A setting wasn\'t confirmed as saved, so backups are paused. Check your settings and save again.',
        'billing-guard-stale' => 'Backups need Paymenter\'s cron job to have run in the last few minutes, so they can avoid the daily billing run. Check the cron job on the Backups tab.',
        'billing-window-protected' => 'Starts after the daily billing run.',
        'schedule-overlaps-billing' => 'This time is too close to Paymenter\'s daily billing run. Pick a time outside the window shown under the time.',
        'schedule-field-invalid' => 'A schedule setting is invalid. Review the schedule settings and try again.',
        'schedule-kind-required' => 'Name the schedule: add --kind full or --kind database.',
        'scheduler-missing' => 'No cron job runs Paymenter\'s scheduler. Add the cron job shown on the Backups tab.',
        'job-lock-busy' => 'A Paymenter cron job was still running. Tries again next minute.',
        'job-coordination-unverified' => 'Backups could not verify Paymenter job locks. The backup will try again next minute.',
        'job-locks-unverified' => 'A Paymenter cron job or queue worker has no lock file. The Backups tab shows which one and the line to use instead.',
        'job-uncoordinated' => 'A Paymenter cron job has no lock file. Replace it with the line shown on the Backups tab.',
        'job-unparseable' => 'Backups can\'t read one of Paymenter\'s cron jobs. Replace it with the line shown on the Backups tab.',
        'worker-continuous' => 'A queue worker runs all the time. Full backups need queue jobs to run from cron with a lock file.',
        'discovery-failed' => 'Backups couldn\'t read the crontab or systemd units for this site\'s user.',
        'discovery-stale' => 'The cron job check is out of date. It refreshes when Paymenter\'s cron job runs.',
        'continuous-worker-present' => 'A queue worker runs all the time. Full backups need queue jobs to run from cron with a lock file.',
        'job-command-unsupported' => 'Backups can\'t read one of Paymenter\'s cron jobs. Replace it with the line shown on the Backups tab.',
        'job-discovery-failed' => 'Backups couldn\'t read the crontab or systemd units for this site\'s user. Check that the site user can read its cron and systemd jobs.',
        'job-discovery-incomplete' => 'Backups couldn\'t read every crontab entry or systemd unit for this site\'s user. Check that the site user can read its cron and systemd jobs.',
        'job-discovery-stale' => 'The cron job check is out of date. It refreshes when Paymenter\'s cron job runs.',
        'job-discovery-unknown' => 'Cron jobs haven\'t been checked yet. The check runs from Paymenter\'s cron job.',
        'job-lock-unsafe' => 'A lock file is missing or unsafe. It must be a regular file owned by the site user, with permissions 600.',
        'job-lock-override-mismatch' => 'The lock files under Advanced don\'t match the ones your cron jobs use. Clear the field to use the detected ones.',
        'job-workers-running' => 'A Paymenter job is still running even though its lock files are held. Full backups wait until it stops.',
        'tool-capability-unsupported' => 'A binary is installed but lacks a feature backups need. Check its version under Advanced, Binary paths.',
        'full-host-assumptions-acknowledgement-required' => 'Confirm in Settings that no other program writes to Paymenter\'s database or files.',
        'no-concurrent-ddl-acknowledgement-required' => 'Confirm in Settings that updates and migrations don\'t run during backups.',
        'recovery-required' => 'A full backup didn\'t finish cleanly. Run paymenter_backups recover to see what to fix (Help, Recovery).',
        'installation-not-initialized' => 'Save settings once to finish setup.',
        'initial-maintenance-scheduled-skip' => 'Skipped: the site was already in maintenance mode.',
        'worker-interrupted' => 'The task stopped unexpectedly. It will try again next minute.',
        'request-not-cancellable' => 'This task has already started and can\'t be cancelled.',
        'request-action-invalid' => 'This task type isn\'t supported.',
        'request-arguments-invalid' => 'This task request isn\'t valid.',
        'request-not-launchable' => 'This task is no longer waiting to start. Check the task list, then try again.',

        // Configuration
        'config-invalid' => 'A saved setting is invalid. Review the settings and try again.',
        'timezone-data-unavailable' => 'Time zone data is missing. Install the tzdata package.',
        'gzip-busybox' => 'gzip on this server is BusyBox; Backups needs GNU gzip',
        'storage-required' => 'Keep backups on this server, upload them to S3, or enable both under Storage.',
        'storage-untested' => 'Test storage with the current settings and recovery key before enabling automatic uploads.',
        'config-write-failed' => 'Paymenter couldn\'t save settings to its database. Check the database connection and try again.',
        'command-not-registered' => 'Paymenter did not load the Backups settings command. Check that CLI PHP can connect to Paymenter\'s database, then save again.',
        'tool-unavailable' => 'A required binary wasn\'t found. Fix it under Advanced, Binary paths, or leave the path empty to detect it.',
        'tool-path-invalid' => 'Enter a full path, for example /usr/bin/tar.',
        'plaintext-offsite-acknowledgement-required' => 'To upload unencrypted backups to S3, confirm that backups in S3 won\'t be encrypted.',
        'remote-configuration-required' => 'Enter a bucket name to upload backups to S3.',
        's3-tls-required' => 'The endpoint must start with https://.',
        's3-endpoint-invalid' => 'Enter the provider\'s https:// API URL, without a username or query.',
        's3-prefix-invalid' => 'The folder in bucket can\'t contain "//", ".", ".." or "\\".',
        'private-root-invalid' => 'The data folder is not identified as Backups data. Choose a new, dedicated, empty folder for Backups data.',
        'private-root-inside-app' => 'The data folder must be outside Paymenter\'s folder.',
        'private-root-inside-docroot' => 'The data folder is inside a public web folder. Choose a folder that no site serves.',
        'private-root-unsafe' => 'The data folder can\'t be a symlink. Enter its real path.',
        'private-root-unavailable' => 'The web server can\'t open the data folder. Choose a new, dedicated, empty folder for Backups data, or ask the server administrator to check PHP\'s open_basedir.',
        'document-roots-invalid' => 'The saved list of public web folders is damaged, so backups are blocked. In Settings, enter every other public web folder, one full path per line, and confirm the list.',
        'owner-mismatch' => 'Paymenter and its Backups data folder are owned by different users. Choose a new, dedicated, empty folder for Backups data.',
        'private-state-permissions' => 'Before making changes, ask your server administrator to check file ownership and permissions in the Backups data folder.',
        'private-file-invalid' => 'Before making changes, ask your server administrator to check file ownership and permissions in the Backups data folder.',
        'private-write-failed' => 'The data folder isn\'t writable. Check free disk space or choose a new, dedicated, empty folder for Backups data.',
        'state-unreadable' => 'A file in the data folder couldn\'t be read. It may be damaged or incomplete.',
        'installation-mismatch' => 'This data folder belongs to another Paymenter installation. Use this site\'s original data folder.',
        'installation-missing' => 'Save settings once to finish setup.',
        'extension-uninstalled' => 'The Backups extension isn\'t installed.',
        'native-secret-row-refused' => 'A Backups setting in Paymenter\'s database looks like a secret. Ask your server administrator to remove that setting. Enter keys in Backups settings only.',
        'billing-settings-unreadable' => 'Paymenter\'s daily billing time isn\'t set. Save "Cron Job Time" in Paymenter\'s settings.',
        'framework-store-context-invalid' => 'Backups couldn\'t read Paymenter\'s cache, session and queue settings. Check that the site user can read Paymenter\'s configuration.',
        'database-connection-invalid' => 'Backups couldn\'t read Paymenter\'s database connection. Check the database settings in .env.',
        'database-pdo-driver-unavailable' => 'The configured PHP CLI needs the PDO MySQL driver to read Paymenter\'s database.',
        'database-connection-failed' => 'The configured PHP CLI could not connect to Paymenter\'s database. Check the active database settings and network access.',
        'database-tls-unsupported' => 'Databases that require TLS aren\'t supported yet.',
        'database-driver-unsupported' => 'The active database driver must be MySQL or MariaDB.',
        'database-prefix-unsupported' => 'The database table prefix contains unsupported characters.',
        'application-unavailable' => 'Backups couldn\'t load Paymenter. Check that the site user can read Paymenter\'s folder.',
        'python-binary-invalid' => 'Python 3.10 or newer wasn\'t found at the configured path. Fix it under Advanced, Binary paths.',
        'php-binary-mismatch' => 'The configured PHP path isn\'t PHP CLI, or isn\'t the PHP version Paymenter runs on. Fix it under Advanced, Binary paths.',
        'engine-unavailable' => 'Backups couldn\'t start Python. Check the Python and PHP binaries under Advanced, Binary paths.',
        'bridge-failed' => 'Backups couldn\'t read Paymenter\'s .env or database.',
        'bridge-identity-mismatch' => 'Backups read a different Paymenter installation than expected.',
        'bridge-required' => 'Run this with the command shown under Help, Command line.',
        'bridge-command-invalid' => 'This version of the extension can\'t run this command. Reinstall a matching extension ZIP.',
        'bridge-unavailable' => 'Backups couldn\'t read Paymenter\'s settings. Check that the site user can read Paymenter\'s configuration and database.',
        'private-pipe-required' => 'Use the Backups page or the command shown under Help, Command line.',
        'billing-event-unverified' => 'Backups could not verify Paymenter\'s daily billing schedule. Check the native cron job and billing time before running full backups.',
        'billing-guard-unavailable' => 'The cron job could not record Paymenter\'s billing schedule. Check that the site user can write the data folder.',
        'backup-tick-unavailable' => 'Paymenter\'s scheduler could not start Backups. Check the configured binaries and the data folder.',

        // Credentials
        'credentials-unreadable' => 'Saved keys can\'t be read. Restore the matching APP_KEY or APP_PREVIOUS_KEYS and keep credentials.json. Replacing it can lose keys for earlier S3 backups.',
        'credentials-invalid' => 'Enter both access key ID and secret access key.',
        'credentials-save-failed' => 'The encrypted keys file couldn\'t be written. Check that the site user can write the data folder.',
        's3-credentials-required' => 'Add S3 keys in Settings, S3, to upload backups.',

        // Encryption
        'archive-encryption-tool-missing' => 'GnuPG (gpg) wasn\'t found. Install it, or set its path under Advanced, Binary paths.',
        'archive-encryption-tool-unusable' => 'GnuPG (gpg) or its gpg-agent and gpgconf helpers aren\'t usable here. Install the complete gnupg package and check the path under Advanced, Binary paths.',
        'archive-key-required' => 'Uploads to S3 need a recovery key. Save settings with "Encrypt backups in S3" on to create one.',
        'archive-key-save-required' => 'Save the recovery key outside this server and confirm it. Uploads to S3 start after that.',
        'archive-key-invalid' => 'This recovery key or its fingerprint isn\'t valid. A passphrase needs at least 20 characters, at most 1024 bytes and no control characters.',
        'archive-key-unavailable' => 'Recovery key missing. Ask your server administrator to import the original key and fingerprint using encryption-key import.',
        'archive-key-mismatch' => 'This key doesn\'t match the key the backup was encrypted with.',
        'archive-key-change-busy' => 'A backup task is running. Try again in a minute.',
        'archive-key-pending-exists' => 'A new recovery key is already waiting for confirmation. Confirm or discard it first.',
        'archive-key-already-exists' => 'This key is already saved here.',
        'archive-key-limit' => 'This server already keeps 128 recovery keys, the most it can hold. Earlier backups still need them, so none was removed.',
        'archive-key-audit-failed' => 'The recovery-key action stopped because the audit log could not record it. Check that the data folder is writable.',
        'recovery-key-output-invalid' => 'Export the recovery key to a private folder outside Paymenter and any public web folder.',
        'recovery-key-output-exists' => 'A file with that name already exists. Choose a new name.',
        'recovery-key-export-failed' => 'The recovery key file couldn\'t be written.',
        'sensitive-command-refused' => 'This command can\'t handle recovery keys.',
        'command-invalid' => 'This command isn\'t supported.',
        'recovery-file-unsafe' => 'The recovery file isn\'t a regular file.',
        'recovery-file-changed' => 'The recovery file changed while it was read. Copy it again.',
        'recovery-object-mismatch' => 'The downloaded file doesn\'t match its recorded size or checksum. Download it again.',
        'recovery-unreadable' => 'The recovery file is unreadable or damaged.',
        'archive-encryption-failed' => 'Encrypting the backup failed. The copy on this server is kept. Upload again.',
        'archive-decryption-failed' => 'The S3 backup couldn\'t be decrypted with its recovery key. The key may be wrong or the copy damaged.',
        'archive-integrity-failed' => 'The S3 backup failed its integrity check after decryption. Don\'t restore from it.',
        'remote-format-unsupported' => 'This S3 backup uses a format this version doesn\'t read.',
        'remote-descriptor-invalid' => 'The S3 backup\'s description file is invalid or doesn\'t match the backup.',
        'delivery-ciphertext-unavailable' => 'The encrypted file for this unfinished upload changed or is missing. Trying again can\'t recreate it. Ask your server administrator to put back the exact file or resolve the upload.',
        'legacy-plaintext-delivery-blocked' => 'This unfinished upload isn\'t encrypted, and your settings require encryption. Trying again can\'t change that. Ask your server administrator to resolve the upload, or allow unencrypted uploads in Settings, S3.',

        // Capture
        'maintenance-unsafe' => 'Full backups need Paymenter\'s standard maintenance mode, with no secret bypass URL or redirect. Run php artisan up, then try again.',
        'maintenance-driver-unsupported' => 'Full backups need file-based maintenance mode. Set APP_MAINTENANCE_DRIVER=file in .env.',
        'extension-files-changed' => 'Extension files changed during the copy. Keep extension files unchanged during backup. Scheduled backups try again at the next full backup time.',
        'maintenance-changed' => 'Someone turned maintenance mode on or off during the backup. Try again.',
        'maintenance-ownership-uncertain' => 'The site may still be in maintenance mode. Run paymenter_backups recover (Help, Recovery).',
        'process-state-uncertain' => 'A backup process may still be running. Run paymenter_backups recover (Help, Recovery).',
        'app-key-not-in-backup' => 'Ask your server administrator to copy Paymenter’s current and previous app keys into .env.',
        'external-durable-state-unsupported' => 'Paymenter keeps data outside its database and files, for example in Redis. Full backups need file or database storage. The Backups tab lists the .env changes.',
        'external-symlink-target' => 'Paymenter\'s folder has a symlink to a file outside the folder. Full backups can\'t include it.',
        'unsupported-db-objects' => 'The database has views, triggers, routines, events or non-InnoDB tables. These backups support InnoDB tables only.',
        'unsupported-database' => 'The active database connection has no database name.',
        'database-inventory-failed' => 'The database couldn\'t be inspected. Check the database user\'s permissions.',
        'database-changed-during-capture' => 'The database changed during the full backup. Something outside Paymenter\'s cron jobs wrote to it.',
        'capture-timeout' => 'The backup took longer than the backup time limit. Raise it under Advanced, Time limits.',
        'child-timeout' => 'The backup took longer than the backup time limit. Raise it under Advanced, Time limits.',
        'child-failed' => 'A backup tool failed. Check binary paths and file permissions. Keep application files unchanged during the backup.',
        'child-output-limit' => 'A backup tool produced too much output.',
        'capture-failed' => 'The backup failed unexpectedly.',
        'capture-interrupted' => 'The backup stopped, for example because the server restarted.',
        'failed-work-cleanup-failed' => 'Temporary files from a failed backup couldn\'t be removed safely. Check who owns them, then try again.',
        'recovery-failed' => 'Backups could not confirm that the site reopened safely. Run paymenter_backups recover and follow the recovery steps in Help.',
        'unresolved-run-not-found' => 'That backup has no unresolved recovery record. Run paymenter_backups recover to see the records that still need attention.',
        'dump-empty' => 'The database export was empty. Check the database name and user in Paymenter\'s .env.',
        'disk-reserve-exceeded' => 'Too little free disk space. Free some, or lower Keep free.',
        'local-byte-budget-exceeded' => 'Backup space is full. Delete old backups, or raise Space limit in Settings, This server.',
        'destination-unsafe' => 'The backup folder must be dedicated to this site, writable by the site user, and outside Paymenter and any public web folder.',
        'destination-inside-docroot' => 'The backup folder is inside a public web folder. Choose a folder that no site serves.',
        'private-root-move-refused' => 'The data folder can\'t be changed after setup. It holds your backup history and saved keys.',

        // Archives
        'archive-checksum-mismatch' => 'The backup doesn\'t match its checksum. Don\'t restore from it.',
        'archive-payload-mismatch' => 'Files inside the backup don\'t match their checksums. Don\'t restore from it.',
        'archive-layout-invalid' => 'The backup contains unexpected files. Don\'t restore from it.',
        'archive-manifest-mismatch' => 'The backup\'s manifest doesn\'t match. Don\'t restore from it.',
        'artifact-manifest-mismatch' => 'The backup\'s manifest doesn\'t match. Don\'t restore from it.',
        'archive-unreadable' => 'The backup is damaged or incomplete. Don\'t restore from it.',
        'archive-changed-during-verification' => 'The backup changed while it was being checked. Verify it again.',
        'archive-changed-during-download' => 'The backup changed while it was being read. Verify it again.',
        'archive-changed-during-export' => 'The backup changed while it was being copied. Verify it again.',
        'archive-changed-during-delivery' => 'The backup changed while it was uploading to S3. Verify it again.',
        'artifact-changed' => 'The backup files changed while they were being read. Try again.',
        'artifact-missing' => 'The backup file is missing from the backup folder.',
        'artifact-unsafe' => 'The backup file has unexpected permissions or links, so it isn\'t used. Check the backup folder.',
        'artifact-location-invalid' => 'The backup file is outside this site\'s backup folder, so it isn\'t used.',
        'artifact-manifest-invalid' => 'The backup\'s manifest is damaged.',
        'artifact-identity-mismatch' => 'This backup belongs to a different installation.',
        'artifact-deleted' => 'This backup was deleted.',
        'verification-required' => 'Verify this backup before downloading.',
        'artifact-stream-timeout' => 'The download didn\'t start. Try again, or copy the backup with paymenter_backups export (Help, Command line).',
        'export-destination-unsafe' => 'Export to a new folder that doesn\'t exist yet, outside Paymenter and any public web folder.',
        'run-incomplete' => 'This backup didn\'t finish.',
        'run-not-found' => 'This backup doesn\'t exist.',
        'invalid-run-id' => 'This backup doesn\'t exist.',

        // History reads and retention diagnostics
        'history-active-conflict' => 'This record exists in both active and archived history. Both copies were kept because the move could not be confirmed.',
        'history-classification-unknown' => 'This record stays in active history because its saved state could not be determined.',
        'history-family-invalid' => 'Choose runs or requests when reading history.',
        'history-identity-mismatch' => 'A history record does not match its installation or record ID. Check the data folder.',
        'history-io-failed' => 'History could not be read or updated. Check the site user\'s access to the data folder and its free space.',
        'history-key-conflict' => 'A history record does not match its permanent receipt. The active record was kept.',
        'history-name-invalid' => 'A history filename is invalid. The entry was kept for inspection in the data folder.',
        'history-page-invalid' => 'Request 1 to 100 history records, with a nonnegative offset and at most 100 selected IDs.',
        'history-payload-conflict' => 'A history record differs from its saved receipt or another archived copy. Conflicting records were kept.',
        'history-time-unknown' => 'This record stays in active history because its creation time is missing or invalid.',
        'request-outcome-uncertain' => 'This task stays in active history because its action or final status is not recognized.',
        'request-run-unknown' => 'This task stays in active history because a related backup record could not be found.',
        'request-run-unresolved' => 'This task stays in active history because a related backup still needs recovery or has unfinished work.',
        'request-shape-unknown' => 'This task stays in active history because its saved arguments or result are invalid.',
        'request-time-unknown' => 'This task stays in active history because its completion time is missing or invalid.',
        'run-copy-unknown' => 'This backup stays in active history because removal of every local and S3 copy has not been confirmed.',
        'run-request-open' => 'This backup stays in active history because a related task has not finished.',
        'run-requests-unknown' => 'This backup stays in active history because an unreadable task might still refer to it.',
        'run-time-unknown' => 'This backup stays in active history because its deletion or update time is missing or invalid.',
        'run-work-remains' => 'This backup stays in active history because its working directory still contains files besides its record.',
        'run-work-unresolved' => 'This backup stays in active history because recovery, a transfer, or cleanup has not finished.',

        // Storage, uploads and deletion
        'installation-state-orphaned' => 'The data folder has files but no installation.json. Restore that file, or choose a new empty folder.',
        'legacy-local-source-damaged' => 'This older backup failed verification. Use another one.',
        'legacy-manifest-replaced' => 'This older backup\'s record changed. Verify it, then try again.',
        'retrieve-local-copy-changed' => 'The downloaded copy changed before it was ready, so it isn\'t offered. Try again.',
        'retrieve-intent-invalid' => 'An earlier download from S3 left a damaged record. Check the data folder.',
        'retention-pointer-update-failed' => 'Couldn\'t update the "latest backup" file in S3. Check that the S3 keys allow writes, then run cleanup again.',
        'remote-copy-missing' => 'The S3 copy is missing. Check the bucket\'s lifecycle rules.',
        'remote-copy-damaged' => 'The S3 copy doesn\'t match its backup record. Use another backup.',
        'remote-copy-unknown' => 'The S3 copy hasn\'t been checked yet. Verify it.',
        'remote-copy-error' => 'The S3 copy couldn\'t be checked. Check the S3 settings and keys, then try again.',
        'remote-copy-unavailable' => 'No completed S3 copy is recorded for this backup. Check its upload status before downloading from S3.',
        'remote-check-failed' => 'The S3 check couldn\'t finish. Check S3 access and try again.',
        'remote-archive-size-mismatch' => 'S3 file size mismatch',
        'remote-archive-checksum-mismatch' => 'S3 checksum mismatch',
        'remote-scope-changed' => 'This copy is in an old S3 bucket or folder. Switch back to those S3 settings to use it.',
        'remote-location-unbound' => 'This older S3 copy hasn\'t been checked against your current S3 settings. Verify it.',
        'delivery-destination-changed' => 'S3 settings changed during the upload. Use Upload to S3 again.',
        'delete-no-verified-local-survivor' => 'No other verified backup on this server. Create or verify one first.',
        'delete-no-verified-s3-survivor' => 'No other verified backup in S3. Upload one first.',
        'delete-last-s3-backup' => 'This is the newest backup in S3. Upload a newer one first.',
        'delete-remote-location-unbound' => 'This S3 copy can\'t be deleted here because it hasn\'t been checked. You can still delete the copy on this server.',
        'delete-location-invalid' => 'Choose where to delete from: this server, S3, or both.',
        'delete-location-changed' => 'An earlier deletion of this backup targeted another place. Choose that same place to finish it.',
        'retrieve-local-copy-exists' => 'A file with this backup\'s name already exists on this server. Check the backup folder.',
        'retrieve-spool-changed' => 'An interrupted download from S3 changed on disk. Check the data folder, then try again.',
        'multipart-location-unbound' => 'An old unfinished upload is still in S3. Add a bucket lifecycle rule that deletes incomplete uploads.',
        'multipart-destination-mismatch' => 'An unfinished upload is in an old S3 bucket or folder. Add a bucket lifecycle rule that deletes incomplete uploads.',
        'schedule-superseded' => 'Replaced by a newer scheduled backup, or the schedule changed.',
        'remote-object-too-large' => 'A backup record in S3 is larger than allowed, so it isn\'t used.',
        'retention-remote-scope-changed' => 'Cleanup kept an S3 copy that\'s outside the current bucket or folder.',
        'retention-skipped-damaged' => 'Cleanup kept a damaged backup. Delete it yourself once another backup is verified.',
        'retention-last-good-local-copy' => 'Cleanup kept this verified copy to preserve the required backups on this server.',
        'retention-last-good-s3-copy' => 'Cleanup kept this usable S3 copy as a protected backup.',
        'retention-mode-unknown' => 'Cleanup could not confirm whether this is a full or database backup, so it was kept. Check its backup record and manifest.',
        'delete-mode-unknown' => 'Deletion could not confirm whether this is a full or database backup. Check its backup record and manifest before deleting it.',
        'staging-removal-conflict' => 'Another deletion of this backup is unfinished. Resolve it before removing the temporary copy on this server.',
        'staging-removal-remote-proof-required' => 'The temporary local copy was kept because Backups couldn\'t confirm its S3 copy in the current bucket and folder.',
        'staging-removal-ownership-mismatch' => 'The temporary local files have unexpected ownership, paths or links, so they were kept.',
        'staging-removal-local-verification-failed' => 'The temporary local files changed or failed verification, so they were kept. Verify the backup before resolving the cleanup.',
        'staging-removal-local-delete-failed' => 'The S3 upload completed, but its temporary local files could not be removed. Check the backup folder and retry the upload task to finish cleanup.',
        's3-client-failed' => 'The S3 client couldn\'t start. Check the region and endpoint.',
        'isolated-s3-sdk-missing' => 'The bundled S3 library is missing. Reinstall the extension ZIP.',
        's3-readback-mismatch' => 'The S3 copy didn\'t match after upload. The copy on this server is kept. Upload again.',
        's3-manifest-readback-mismatch' => 'The S3 copy didn\'t match after upload. The copy on this server is kept. Upload again.',
        's3-pointer-readback-mismatch' => 'The latest-backup record in S3 didn\'t match after upload. The copy on this server is kept. Check that record, then upload again.',
        's3-pointer-invalid' => 'The latest-backup record in S3 doesn\'t match this site\'s backups. The copy on this server is kept. Check the S3 bucket, folder and that record, then upload again.',
        's3-delivery-failed' => 'Upload to S3 failed. Check the S3 keys in Settings, then retry.',
        'destination-probe-failed' => 'The storage test couldn\'t write and read back a test file.',
        'destination-readback-mismatch' => 'The storage test read back different data than it wrote.',
        'destination-test-failed' => 'Couldn\'t write to the bucket. Check endpoint, region, bucket name and key permissions.',
        'destination-probe-cleanup-failed' => 'The test file couldn\'t be deleted from S3. The keys need delete permission.',
        'delete-last-backup' => 'This is your only usable backup. Create another first.',
        'delete-latest-remote-copy' => 'This is the newest backup in S3. Upload a newer one first.',
        'delete-no-verified-survivor' => 'No other verified backup is left in that place, so nothing was deleted.',
        'delete-conflict' => 'Another task is using this backup. Wait for it to finish.',
        'delete-confirmation-required' => 'Confirm the deletion first.',
        'delete-remote-scope-changed' => 'This S3 copy is in an old bucket or folder. Switch back to those S3 settings or delete it at your provider. You can still delete the copy on this server.',
        'delete-ownership-mismatch' => 'These files aren\'t in this site\'s backup folder or S3 folder, so they were kept.',
        'delete-remote-verification-failed' => 'The S3 copy is missing or didn\'t match the backup, so it was kept.',
        'delete-remote-delete-failed' => 'Deleting the S3 copy failed. Check that the keys allow deletion, then try again.',
        'delete-local-delete-failed' => 'Deleting the files on this server failed. Try again.',
        'delete-local-verification-failed' => 'The files on this server changed after they were checked, so they were kept.',
        'retention-ownership-mismatch' => 'Cleanup found files outside this site\'s backup folder or S3 folder and kept them.',
        'retention-remote-verification-failed' => 'Cleanup couldn\'t verify an S3 copy and kept it. Check that copy, then run cleanup again.',
        'retention-remote-delete-failed' => 'Cleanup couldn\'t delete an S3 copy. Check the keys can delete, then run cleanup again.',
        'retention-local-delete-failed' => 'Cleanup couldn\'t delete a backup on this server. Check the backup folder, then run cleanup again.',
        'retention-local-verification-failed' => 'Cleanup found backup files that changed after the backup and kept them.',

        // Terminal request validation and bounded operations
        'json-stdin-required' => 'Pass the requested JSON through standard input, using the command shown under Help.',
        'json-stdin-invalid' => 'The standard input is not a valid JSON object. Check the command input before trying again.',
        'input-too-large' => 'The command input exceeds its allowed size. Submit only the required settings or credentials.',
        'run-id-required' => 'Name the backup to use. The backup list shows its ID.',
        'request-id-required' => 'Name the task to use. The task list shows its ID.',
        'execute-required' => 'Add --execute to run this command.',
        'artifact-stream-pipe-required' => 'Downloads must use a private stream. Use Download on the page or the documented export command.',
        'operation-interrupted' => 'The command stopped before it finished. Check the task list before starting it again.',
        'operation-failed' => 'The command didn\'t finish. Check the task list and Advanced, Binary paths, then try again.',
    ];

    public static function error(?string $code): string
    {
        if ($code === null || $code === '') { return ''; }
        return self::ERRORS[$code] ?? 'The task failed with an unrecognized error. See the task with paymenter_backups overview --offline (Help, Command line).';
    }

    public static function known(string $code): bool { return isset(self::ERRORS[$code]); }

    /** Append a bounded writer cause to administrator copy when one is available. */
    public static function withWriterCause(string $text, ?string $cause, ?string $refusalCode = null): string
    {
        return $cause === null || $cause === $refusalCode ? $text : $text . ' Writer cause: ' . $cause . '.';
    }

    /** Format bounded data-folder details for Save and readiness messages. */
    public static function privateRootProblem(array $problem): string
    {
        $code = $problem['code'] ?? null;
        $params = is_array($problem['params'] ?? null) ? $problem['params'] : [];
        $path = self::displayPath($params['path'] ?? null);
        $repairRequired = ($params['repair_required'] ?? null) === true;
        if ($path === '') { return self::error(is_string($code) ? $code : null); }
        if ($repairRequired && ($params['identified'] ?? null) !== true
            && in_array($code, ['private-root-invalid', 'private-root-unavailable'], true)) {
            return 'Backups can\'t tell whether ' . $path . ' contains its data. If it does, restore the web user\'s ownership and access with mode 0700. Otherwise, choose a new empty folder just for Backups.';
        }
        if ($code === 'private-root-invalid') {
            if (!$repairRequired && ($params['identified'] ?? null) !== true) {
                return 'Backups can\'t verify ' . $path . ' as its data folder. Choose a new empty folder just for Backups.';
            }
            return match ($params['reason'] ?? null) {
                'owner' => 'The web user must own the data folder ' . $path . '. Change the owner and set mode 0700.',
                'mode' => 'Set the data folder ' . $path . ' to mode 0700.',
                default => self::error($code),
            };
        }
        if ($code === 'private-root-unavailable') {
            if (!$repairRequired && ($params['path_exists'] ?? null) === true && ($params['identified'] ?? null) !== true) {
                return 'Backups can\'t verify ' . $path . ' as its data folder. Choose a new empty folder just for Backups.';
            }
            if ($repairRequired) {
                return 'Restore the web user\'s access to the saved data folder ' . $path . ' before changing or replacing it.';
            }
            $parent = self::displayPath($params['parent'] ?? null);
            if ($parent === '') { return self::error($code); }
            if (($params['parent_is_folder'] ?? null) === false) {
                return 'Backups can\'t create the data folder ' . $path . ' because ' . $parent . ' isn\'t a folder. Choose an empty, writable folder outside Paymenter just for Backups.';
            }
            if (($params['parent_is_folder'] ?? null) === true) {
                return 'The web user can\'t write to ' . $parent . '. Create the data folder ' . $path . ' for that user with mode 0700 or choose another folder outside Paymenter.';
            }
        }
        return self::error(is_string($code) ? $code : null);
    }

    private static function displayPath(mixed $path): string
    {
        if (!is_string($path) || $path === '') { return ''; }
        $path = preg_replace('/[\x00-\x1f\x7f]/', '?', $path) ?? '';
        return strlen($path) > 400 ? substr($path, 0, 397) . '...' : $path;
    }

    /** Waiting copy and its escaped setup link for backup history. */
    public static function schedulerWaitLine(string $url): \Illuminate\Support\HtmlString
    {
        $url = htmlspecialchars($url, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8');
        return new \Illuminate\Support\HtmlString(
            'Waits for the cron job. <a class="underline" href="' . $url . '">See Checks</a>'
        );
    }

    /** Native Extension Settings card copy under the "Backup settings" heading; links to the Settings tab when its route is registered. */
    public static function settingsPointer(?string $url): string|\Illuminate\Support\HtmlString
    {
        if ($url === null) { return 'Edit them on the Backups page (System > Backups). Enable this extension to see it.'; }
        $url = htmlspecialchars($url, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8');
        return new \Illuminate\Support\HtmlString('<a class="domains-link font-medium" href="' . $url . '">Edit backup settings</a>');
    }

    private static function shellWord(string $word): string
    {
        return preg_match('~^[A-Za-z0-9_@%+=:,./-]+$~D', $word) ? $word : escapeshellarg($word);
    }

    /** Settings field that an engine configuration refusal points at, or null. */
    public static function field(string $code): ?string
    {
        return [
            'schedule-overlaps-billing' => 'full_time', 's3-tls-required' => 's3_endpoint', 's3-endpoint-invalid' => 's3_endpoint',
            'timezone-data-unavailable' => 'schedule_timezone', 'gzip-busybox' => 'gzip',
            's3-prefix-invalid' => 's3_prefix', 'plaintext-offsite-acknowledgement-required' => 'plaintext_offsite_acknowledged',
            'remote-configuration-required' => 's3_bucket',
            'private-root-invalid' => 'private_root', 'private-root-inside-docroot' => 'private_root',
            'private-root-inside-app' => 'private_root', 'private-root-unsafe' => 'private_root', 'owner-mismatch' => 'private_root',
            'installation-mismatch' => 'private_root', 'document-roots-invalid' => 'extra_docroots',
            'python-binary-invalid' => 'python', 'php-binary-mismatch' => 'php', 'destination-unsafe' => 'local_path',
            'destination-inside-docroot' => 'local_path', 'private-root-move-refused' => 'private_root',
        ][$code] ?? null;
    }

    public const MODES = [
        'full-quiesced' => 'Full backup',
        'database-online' => 'Database backup',
    ];

    public const CLEANUP_HELP = [
        'Automatic cleanup can delete old backups from this server and S3.',
        'Cleanup keeps the newest verified backup of each type wherever you\'ve chosen to keep backups. It also skips backups awaiting upload, backups that failed verification, backups in an old S3 folder and copies downloaded from S3 in the last 24 hours.',
    ];
    public const RESTORE_SETTINGS = '5. Keep APP_KEY and the Passport keys. Change only the database connection and APP_URL in .env, and Paymenter\'s app_url setting. Before the restored site\'s cron job runs, turn off the copied Backups schedules and give it a new data folder.';
    public const S3_ENCRYPTION_HELP = 'Backups are encrypted with a recovery key before upload. Copies on this server and downloads aren\'t encrypted.';
    public const MANUAL_CLEANUP = 'The rules below apply only when you run cleanup.';
    public const CLEANUP_AFTER_UPLOAD = 'Uploads still remove local copies after verification.';
    public const DOWNLOADED_COPY = 'Kept here for at least 24 hours after download';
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

    /** @param array<string, array{string, int}> $rules
     * @return array{string, ?string} */
    public static function keepRules(array $rules, bool $s3Only): array
    {
        $place = $s3Only ? ' in S3' : '';
        $both = array_unique(array_column($rules, 0));
        if ($both === ['newest']) { return ['Newest ' . $rules['full'][1] . ' full and ' . $rules['database'][1] . ' database backups' . $place, null]; }
        if ($both === ['keep-all']) { return ['All backups' . $place, null]; }
        $line = static fn (string $kind) => match ($rules[$kind][0]) {
            'newest' => 'Newest ' . $rules[$kind][1] . ' ' . $kind . ($rules[$kind][1] === 1 ? ' backup' : ' backups') . $place,
            'age' => ucfirst($kind) . ' backups' . $place . ' for ' . $rules[$kind][1] . ($rules[$kind][1] === 1 ? ' day' : ' days'),
            default => 'All ' . $kind . ' backups' . $place,
        };
        return [$line('full'), $line('database')];
    }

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
        return "This run can delete older backups beyond the newest $full full and $database database backups"
            . ($s3 ? ' on this server. It can also delete older backups in S3 under your S3 rules.' : '.');
    }

    public static function s3CleanupWarning(bool $s3, bool $copies): string
    {
        $local = 'delete copies on this server once they are verified in S3.';
        if (!$s3) { return 'This run can ' . $local; }
        return 'This run can delete older backups under your S3 rules.' . ($copies ? ' It can also ' . $local : '');
    }

    public static function cleanupConfirmation(array $pending, array $keepPlaces): string
    {
        $count = static fn (int $n) => $n . ($n === 1 ? ' backup' : ' backups');
        $places = array_filter([$pending['local'] ? $count($pending['local']) . ' ' . self::ON_SERVER : null,
            $pending['s3'] ? $count($pending['s3']) . ' ' . self::IN_S3 : null]);
        return ($places ? 'Deletes ' . implode(' and ', $places) . '. ' : '') . 'The newest verified backup of each type ' . implode(' and ', $keepPlaces) . ' is always kept.';
    }

    public const JOB_COORDINATION_UNVERIFIED = 'Paymenter job locks need attention';

    /** Short type names for the history table. */
    public const TYPES = [
        'full-quiesced' => 'Full',
        'database-online' => 'Database',
    ];

    /** What each backup type holds, for the question hint beside its name. */
    public const TYPE_HINTS = [
        'full-quiesced' => 'The database and all Paymenter files, except logs, cache and sessions. The site stays online.',
        'database-online' => 'The database only. The site stays online. To restore, you also need Paymenter\'s files from a full backup.',
    ];

    public static function mode(?string $mode): string { return self::MODES[$mode] ?? 'Backup'; }

    public static function type(?string $mode): string { return self::TYPES[$mode] ?? 'Backup'; }

    /** [label, Filament color, tone, word beside an S3 label] for an S3 copy that can't be used as it is. */
    public const S3_COPY = [
        'archive-key-unavailable' => ['Recovery key missing', 'warning', 'warn', 'Recovery key missing'],
        'missing' => ['S3 copy missing', 'warning', 'warn', 'Missing'], 'damaged' => ['S3 copy damaged', 'danger', 'err', 'Damaged'],
        'scope-changed' => ['Old S3 folder', 'warning', 'warn', 'Old folder'], 'unbound' => ['S3 copy unchecked', 'warning', 'warn', 'Unchecked'], 'unknown' => ['S3 copy unchecked', 'warning', 'warn', 'Unchecked'],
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

    /** One short sentence under a backup's status, or null. */
    public static function runDetail(array $run): ?string
    {
        if ($run['delete_error'] ?? null) { return self::taskFailure('delete', $run['delete_error']); }
        if ($run['retention_error'] ?? null) { return self::error($run['retention_error']); }
        if (!$run['local'] && $run['remote'] === 'archive-key-unavailable') { return self::reasonAndNext($run['remote'])[1]; }
        if (!$run['local'] && in_array($run['remote'], ['missing', 'damaged', 'scope-changed', 'unbound', 'unknown'], true)) {
            $code = match ($run['remote']) { 'scope-changed' => 'remote-scope-changed', 'unbound' => 'remote-location-unbound', default => $run['remote_error'] ?? 'remote-copy-' . $run['remote'] };
            // The status already says missing or unchecked. Only a cause here, such as a missing key, is left to say with the next step.
            return match (true) { $run['remote'] === 'missing' => null, in_array($code, ['remote-location-unbound', 'remote-copy-unknown', 'remote-check-failed'], true) => self::reasonAndNext($code)[1], default => self::error($code) };
        }
        return match ($run['status']) {
            'ready' => match ($run['download']) {
                'ready' => match (true) {
                    $run['remote'] === 'failed' => 'Kept on this server. ' . (self::reasonAndNext($run['delivery_error'] ?: 's3-delivery-failed')[1] ?? self::error($run['delivery_error'])),
                    ($run['uploads'] ?? false) && $run['remote'] === 'none' => 'Not uploaded yet.',
                    // The copy here is good, so only what happened to the S3 copy, not "use another backup".
                    $run['remote'] === 'missing' => self::S3_COPY['missing'][0],
                    ($run['remote_error'] ?? null) !== null => self::reasonAndNext($run['remote_error'])[0],
                    default => null,
                },
                'retrieve' => 'Only in S3. Use Get from S3, then Download.',
                'verify' => 'Verify it before you download.',
                default => self::error($run['download']),
            },
            'damaged' => self::error($run['verification_error']),
            'running' => ($run['mode'] === 'full-quiesced' ? 'Copying the database and files.' : 'Copying the database.') . ' The site stays online.',
            'failed' => self::error($run['error'] ?: 'capture-failed'),
            'attention' => (($run['maintenance'] ?? false) ? 'Site in maintenance mode. ' : 'Site online. ') . self::error($run['recovery_error'] ?: 'maintenance-ownership-uncertain'),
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
            return $run['status'] === 'deleted' ? '—' : match ($run['remote']) {
                'delivered', 'present', 'damaged', 'archive-key-unavailable' => 'S3',
                'scope-changed' => 'Old S3 folder', 'unbound' => 'S3 (unchecked)', default => '—',
            };
        }
        return match ($run['remote']) {
            'delivered', 'present', 'archive-key-unavailable' => 'This server, S3',
            'damaged' => 'This server (S3 copy damaged)',
            'scope-changed' => 'This server, old S3 folder', 'unbound' => 'This server, S3 (unchecked)',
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
            return self::mode($request['mode'] ?? null) . ', ' . (($request['scheduled'] ?? false) ? 'scheduled' : 'manual');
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
        'retrieve' => ['retrieve-spool-changed', 'retrieve-local-copy-changed'],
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
        return (in_array($error, self::NAMED_FAILURES[$action] ?? [], true) ? '' : self::taskProgress($action, 'failed') . ' ') . self::error($error);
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

    /**
     * A setup item from engine readiness, as words and fixes. Context carries
     * only display data the page already holds: suggestions, detected jobs and
     * stores, the crontab user and the last cron check-in.
     *
     * @return array{title: string, text: string, fixes: list<array{lead: ?string, code: string}>, action: ?array{kind: string, label: string, target: ?string}, tone: string}
     */
    public static function readinessItem(string $code, array $detail, array $context = []): array
    {
        $field = is_string($context['field'] ?? null) ? $context['field'] : null;
        $suggest = $context['suggestions'] ?? [];
        $user = $context['crontab_user'] ?? null;
        $cronLead = 'Add this line to the crontab of ' . ($user ?: 'the site user') . ' with crontab -e. If a scheduler entry is already there, replace it.';
        $scheduler = filled($suggest['scheduler'] ?? null) ? [['lead' => $cronLead, 'code' => $suggest['scheduler']]] : [];
        $settings = static fn (string $label, string $target) => ['kind' => 'settings', 'label' => $label, 'target' => $target];
        $item = static fn (string $title, string $text, array $fixes = [], ?array $action = null, string $tone = 'warning') => compact('title', 'text', 'fixes', 'action', 'tone');
        // Engine names for the same conditions.
        $code = ['continuous-worker-present' => 'worker-continuous', 'job-command-unsupported' => 'job-unparseable', 'job-discovery-failed' => 'discovery-failed',
            'job-discovery-incomplete' => 'discovery-failed', 'job-discovery-stale' => 'discovery-stale'][$code] ?? $code;
        if (in_array($code, ['private-root-invalid', 'private-root-unavailable'], true)
            && is_string($context['private_root_problem'] ?? null)) {
            return $item('Fix the data folder', $context['private_root_problem'], [], $settings('Go to Data folder', 'first-time-setup'));
        }
        $job = is_string($detail['job'] ?? null) ? ($context['jobs'][$detail['job']] ?? null) : null;
        if ($job === null && $code === 'worker-continuous') {
            foreach ($context['jobs'] ?? [] as $candidate) { if (($candidate['coordination'] ?? null) === 'continuous') { $job = $candidate; break; } }
        }
        $jobName = $job ? ($job['command'] ?: $job['label']) : null;
        $queueFix = filled($suggest['queue'] ?? null) ? [['lead' => 'Run queue jobs from cron instead, with their own lock file:', 'code' => $suggest['queue']]] : [];

        switch ($code) {
            case 'private-state-permissions':
                return $item('File permissions', self::error($code));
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
                    ? $item('Paymenter\'s cron job isn\'t running', 'It last ran ' . $last . '. Backups, uploads and checks wait until it runs again, once a minute.', $scheduler)
                    : $item('Add Paymenter\'s cron job', 'Backups, uploads and checks run from it, once a minute. It hasn\'t run yet.', $scheduler);
            case 'storage-untested':
                return $item('Storage test', 'Select Test storage beside This server before setting or changing a backup schedule. Manual backups can already upload to S3.', [], null, 'info');
            case 'job-uncoordinated':
                $isQueue = ($job['kind'] ?? null) === 'queue-worker';
                $fix = $isQueue ? $queueFix : $scheduler;
                if ($fix) { $fix[0]['lead'] = 'Replace it with:'; }
                return $item('Add a lock file to this ' . ($isQueue ? 'queue job' : 'cron job'), 'Full backups use the lock file to pause it while the database and files are copied.',
                    [...($jobName ? [['lead' => 'Now:', 'code' => $jobName]] : []), ...$fix]);
            case 'job-unparseable':
                $fix = (($job['kind'] ?? null) === 'queue-worker') ? $queueFix : $scheduler;
                if ($fix) { $fix[0]['lead'] = 'Backups can\'t read this line. Replace it with:'; }
                return $item('Backups can\'t read a cron job', 'Full backups need to know which lock file each Paymenter job uses.',
                    [...($jobName ? [['lead' => 'Now:', 'code' => $jobName]] : []), ...$fix]);
            case 'worker-continuous':
                $unit = ($job['source'] ?? null) === 'systemd' ? ($job['label'] ?? null) : null;
                $fixes = [];
                if ($unit) { $fixes[] = ['lead' => 'Stop and disable the service:', 'code' => 'systemctl disable --now ' . $unit]; }
                elseif ($jobName) { $fixes[] = ['lead' => 'Now:', 'code' => $jobName]; }
                return $item('A queue worker runs all the time' . ($unit ? ': ' . $unit : ''), 'Full backups can\'t pause a worker that never stops. Database backups aren\'t affected. Queued emails may wait up to a minute after this change.', [...$fixes, ...$queueFix]);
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
                return $item('A binary lacks a needed feature', self::error($code), [], $settings('Go to Binary paths', 'advanced'));
            case 'discovery-stale':
                return $item('The cron job check is out of date', 'It refreshes every few minutes while Paymenter\'s cron job runs.', $scheduler, null, 'info');
            case 'app-key-not-in-backup':
                return $item('The keys in .env don’t match Paymenter', 'A restored site could lose access to encrypted settings. Database backups can continue. ' . self::error($code));
            case 'external-durable-state-unsupported':
                $stores = array_values(array_filter((array) ($detail['stores'] ?? ($context['unsupported_stores'] ?? [])), 'is_array'));
                $drivers = array_values(array_unique(array_filter(array_map(static fn ($store) => is_string($store['driver'] ?? null) ? $store['driver'] : null, $stores))));
                $named = $drivers === ['redis'] ? 'Redis' : ($drivers ? implode(', ', $drivers) : 'an outside service');
                $lines = [];
                foreach ($stores as $store) {
                    if (is_string($store['env'] ?? null) && is_string($store['suggest'] ?? null)) { $lines[] = $store['env'] . '=' . $store['suggest']; }
                }
                $fixes = array_map(static fn ($line, $index) => ['lead' => $index === 0 ? 'Change these in ' . ($context['env_path'] ?? '.env') . ', then run php artisan config:cache if you cache config. Users are logged out once.' : null, 'code' => $line], $lines, array_keys($lines));
                return $item('Paymenter stores data in ' . $named, 'Full backups can\'t copy data held outside Paymenter\'s database and files.', $fixes);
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
                return $item('Save your recovery key', 'Uploads to S3 start after you save it outside this server and confirm. Without it, encrypted backups can\'t be restored if this server is lost.', [], ['kind' => 'recovery-key', 'label' => '', 'target' => null]);
            case 'archive-encryption-tool-missing':
            case 'archive-encryption-tool-unusable':
                $path = $detail['path'] ?? ($context['tools']['gpg']['resolved'] ?? null) ?? ($context['tools']['gpg']['configured'] ?? null);
                return $item('Install GnuPG', 'Backups use gpg with gpg-agent and gpgconf to encrypt uploads to S3' . (is_string($path) && $path !== '' ? '. It wasn\'t usable at ' . $path : ', and it wasn\'t found') . '. Install the complete gnupg package, or set its path under Binary paths.', [], $settings('Go to Binary paths', 'advanced'));
            case 'tool-unavailable':
                $tool = is_string($detail['tool'] ?? null) ? $detail['tool'] : null;
                $name = Settings::LABELS[$tool][0] ?? 'A required binary';
                $path = is_string($detail['path'] ?? null) && $detail['path'] !== '' ? $detail['path'] : null;
                return $item($name . ' not found', ($path ? 'Nothing usable at ' . $path . '. ' : '') . 'Fix the path under Binary paths, or leave it empty to detect it.', [], $settings('Go to Binary paths', 'advanced'));
            case 'gzip-busybox':
                return $item('Install GNU gzip', self::error($code), [], $settings('Go to Binary paths', 'advanced'));
            case 'timezone-data-unavailable':
                return $item('Install time zone data', self::error($code), [], $settings('Go to Settings', 'settings'));
            case 'billing-settings-unreadable':
                return $item('Set Paymenter\'s billing time', 'Backups avoid Paymenter\'s daily billing run and need its time. Save "Cron Job Time" in Paymenter\'s settings.');
            case 'recovery-required':
            case 'maintenance-ownership-uncertain':
            case 'process-state-uncertain':
                return $item('A full backup didn\'t finish cleanly', 'The site may still be in maintenance mode. As the site user, see what needs fixing (this changes nothing):',
                    [['lead' => null, 'code' => 'paymenter_backups recover']], ['kind' => 'help', 'label' => 'Recovery steps', 'target' => 'command-line'], 'danger');
            case 'billing-window-protected':
                return $item('Waiting for the billing run', self::error($code), [], null, 'info');
            case 'job-lock-busy':
            case 'busy':
                return $item('Waiting for a running task', self::error($code), [], null, 'info');
            case 'config-invalid':
            case 'schedule-field-invalid':
                return $item('Check your settings', self::error($code), [], $settings('Go to Settings', 'settings'));
        }
        return $item(self::known($code) ? 'Needs attention' : 'Backups can\'t start', self::error($code), [], $field ? $settings('Go to Settings', 'settings') : null);
    }
}
