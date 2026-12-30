<?php
namespace Paymenter\Extensions\Others\Backups\Messages;

use Paymenter\Extensions\Others\Backups\Messages;

/** What each engine code says to an administrator, and the settings field a refusal points at. */
final class Codes
{
    /** @return array{0: string, 1: ?string} An error's first sentence, what happened, then the rest, what to do. */
    public static function reasonAndNext(?string $code, ?string $updateMode = null): array
    {
        $text = self::error($code, $updateMode);
        return preg_match('/^(.+?[.!?])\s+(\S.*)$/s', $text, $parts) ? [$parts[1], $parts[2]] : [$text, null];
    }

    public const CHECK_TASK = 'See backups and queued tasks with paymenter_backups overview --offline (Help, Command line).';

    private const ERRORS = [
        'scheduler-not-running' => 'No check-in from the cron job or timer in the last five minutes. Start the cron job or timer, then wait for the next minute.',
        'observer-not-run' => 'Check the site user\'s separate health check job. It should run php artisan backups:observe every five minutes from the Paymenter folder.',
        'observer-stale' => 'The health check is overdue. Check the site user\'s separate cron job for php artisan backups:observe in the Paymenter folder.',
        'local-storage-not-ready' => 'Local backup storage isn\'t ready. Save your settings to create the backup folder or run php artisan backups:readiness --prepare. If that fails, check the site user\'s storage permissions and quota.',
        'backup-folder-not-created' => 'Save settings to create the backup folder.',
        'observer-result-invalid' => 'The backup incident check returned an invalid result. Check the installed Backups files and run backups:observe again.',
        'staff-mail-not-configured' => 'An alert couldn\'t be sent. Check the address for staff alerts and make sure outgoing email is enabled.',
        // Scheduling and admission
        'busy' => 'Another backup task was running. This one will try again next minute.',
        'config-changed' => 'Settings changed while you were saving. Open Settings again and re-enter your changes.',
        'config-coordination-required' => 'Save couldn\'t lock the settings. Run the normal Save command again.',
        'config-save-incomplete' => 'Save didn\'t finish. Open Settings again and check your settings and keys.',
        'config-write-outcome-unknown' => 'Refresh. If your changes are missing, reapply them and save.',
        'billing-guard-stale' => 'The billing check is out of date. Check the scheduler on the Backups tab.',
        'billing-window-protected' => 'Starts after the daily billing run.',
        'schedule-overlaps-billing' => 'This time is too close to the daily billing run. Pick a time outside the window shown under the time.',
        'schedule-field-invalid' => 'A schedule setting is invalid. Review the schedule settings and try again.',
        'schedule-kind-required' => 'Name the schedule: add --kind full or --kind database.',
        'scheduler-missing' => 'Backups couldn’t identify the scheduler. See the scheduler and worker guide on the Backups tab.',
        'job-lock-busy' => 'A cron job was still running. Tries again next minute.',
        'job-coordination-unverified' => 'Backups could not verify the job locks. The backup will try again next minute.',
        'job-locks-unverified' => 'A job lacks a verified lock. Check the scheduler and queue jobs for this site.',
        'job-uncoordinated' => 'A job has no lock file. Check the job named on the Backups tab.',
        'job-unparseable' => 'Backups can\'t read a job. Check its command on the Backups tab.',
        'worker-continuous' => 'A job runs continuously. Full backups need the scheduler and workers to finish between runs.',
        'discovery-failed' => 'Backups couldn’t read the site user’s crontab.',
        'discovery-stale' => 'The cron job check is out of date. The scheduler refreshes it every few minutes.',
        'continuous-worker-present' => 'A job runs continuously. Full backups need the scheduler and workers to finish between runs.',
        'job-command-unsupported' => 'Backups can\'t read a job. Check its command on the Backups tab.',
        'job-discovery-failed' => 'Backups couldn’t read the site user’s crontab.',
        'job-discovery-incomplete' => 'Backups couldn’t check every job. The scheduler and worker list is incomplete.',
        'job-discovery-stale' => 'The cron job check is out of date. The scheduler refreshes it every few minutes.',
        'job-discovery-unknown' => 'Cron jobs haven\'t been checked yet. The scheduler runs this check.',
        'job-lock-unsafe' => 'A lock file is missing or unsafe. It must be a regular file owned by the site user, with permissions 600.',
        'job-lock-override-mismatch' => 'The lock files under Advanced don\'t match the ones your cron jobs use. Clear the field to use the detected ones.',
        'job-workers-running' => 'A job is still running even though its lock files are held. Full backups wait until it stops.',
        'tool-capability-unsupported' => 'A binary is installed but lacks a feature backups need. Check its version under Advanced, Programs.',
        'full-host-assumptions-acknowledgement-required' => 'Confirm in Settings that no other program writes to the site’s database or files.',
        'no-concurrent-ddl-acknowledgement-required' => 'Confirm in Settings that updates and migrations don\'t run during backups.',
        'recovery-required' => 'A full backup didn\'t finish cleanly. Run paymenter_backups recover to see what to fix (Help, Command line).',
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
        'storage-required' => 'Keep backups on this server, upload them to S3, or both, in Settings.',
        'storage-untested' => 'Test storage with the current settings and recovery key before enabling automatic uploads.',
        'config-write-failed' => 'Settings couldn’t be saved to the database. Check the database connection and try again.',
        'command-not-registered' => 'Paymenter did not load the Backups settings command. Check that CLI PHP can connect to the database, then save again.',
        'tool-unavailable' => 'A required binary wasn\'t found. Fix it under Advanced, Programs, or leave the path empty to detect it.',
        'tool-path-invalid' => 'Enter the full path to the program or clear the field for automatic detection.',
        'plaintext-offsite-acknowledgement-required' => 'To upload unencrypted backups to S3, confirm that backups in S3 won\'t be encrypted.',
        'remote-configuration-required' => 'Enter a bucket name to upload backups to S3.',
        's3-tls-required' => 'The endpoint must start with https://.',
        's3-endpoint-invalid' => 'Enter the provider\'s https:// API URL, without a username or query.',
        's3-prefix-invalid' => 'The folder in bucket can\'t contain "//", ".", ".." or "\\".',
        'private-root-invalid' => 'The data folder is not identified as Backups data. Choose a new, dedicated, empty folder for Backups data.',
        'private-root-inside-app' => 'The data folder is inside Paymenter. Choose an empty folder outside the site and all public web folders.',
        'private-root-inside-docroot' => 'The data folder is inside a public web folder. Choose a folder that no site serves.',
        'private-root-unsafe' => 'The data folder can\'t be a symlink. Enter its real path.',
        'private-root-unavailable' => 'PHP can\'t open the data folder. Check that the site user can access it and that this site\'s PHP open_basedir includes it if set.',
        'document-roots-invalid' => 'The saved list of public web folders is damaged, so backups are blocked. In Settings, enter every other public web folder, one full path per line, and confirm the list.',
        'owner-mismatch' => 'Unsafe folder ownership or permissions. The site user must own both the Paymenter folder and the Backups data folder. Only the data folder requires mode 0700.',
        'private-state-permissions' => 'The data folder has unsafe permissions. The site user must own its folders (0700) and files (0600).',
        'private-file-invalid' => 'A file in the data folder is unsafe. Check for links and make sure the site user owns the file with permissions 0600.',
        'private-write-failed' => 'The data folder isn\'t writable. Check free disk space and give the site user write access to the data folder.',
        'state-unreadable' => 'A file in the data folder can\'t be read. Check the site user\'s access to the folder.',
        'installation-mismatch' => 'This data folder belongs to another Paymenter installation. Use this site\'s original data folder.',
        'installation-missing' => 'Save settings once to finish setup.',
        'extension-uninstalled' => 'The shop has no record of Backups. Check that the extension is installed.',
        'native-secret-row-refused' => 'A Backups setting may contain a secret. Identify the encrypted or secret entry for Backups in Paymenter\'s settings table. Verify the original key is stored safely before planning a repair.',
        'billing-settings-unreadable' => 'The daily billing time isn’t set. Save the time of the daily run so full backups can avoid it.',
        'framework-store-context-invalid' => 'Backups couldn\'t read the cache, session and queue settings. Check that the site user can read Paymenter\'s configuration.',
        'database-connection-invalid' => 'Backups couldn\'t read the database connection settings. Check DB_CONNECTION and DB_DATABASE in Paymenter\'s .env against the active database.',
        'database-pdo-driver-unavailable' => 'PHP lacks the MySQL driver. Enable pdo_mysql for the command-line PHP selected in Settings under Advanced, Programs.',
        'database-connection-failed' => 'PHP couldn\'t connect to the database. Check DB_HOST, DB_PORT, DB_DATABASE, DB_USERNAME and DB_PASSWORD in Paymenter\'s .env.',
        'database-tls-unsupported' => 'Backups can\'t use the configured database TLS options. Keep TLS enabled and use a backup service that supports these options.',
        'database-driver-unsupported' => 'Backups needs MySQL or MariaDB. Check that DB_CONNECTION in Paymenter\'s .env matches your database (mysql or mariadb).',
        'database-prefix-unsupported' => 'The table prefix contains unsupported characters. Check prefix in Paymenter\'s config/database.php. Backups accepts only letters, numbers and underscores.',
        'application-unavailable' => 'Backups couldn\'t load Paymenter. Check that the site user can read Paymenter\'s folder.',
        'python-binary-invalid' => 'Invalid Python program. Enter the full path to Python 3.10 or newer.',
        'php-binary-mismatch' => 'Invalid PHP program. Enter the full path to the PHP CLI version Paymenter uses (8.3 or newer).',
        'engine-unavailable' => 'Backups couldn’t start Python. Check the Python and PHP paths under Advanced, Programs.',
        'bridge-failed' => 'Backups couldn\'t read Paymenter\'s settings. Check that the site user can read Paymenter\'s .env and connect to the database.',
        'bridge-identity-mismatch' => 'Backups found a different Paymenter installation. Check the application path in the server\'s backup command.',
        'bridge-required' => 'Paymenter connection missing. Run the command shown under Help, Command line.',
        'bridge-command-invalid' => 'This version of the extension can\'t run this command. Reinstall a matching extension ZIP.',
        'bridge-unavailable' => 'Paymenter settings unavailable. Check that the site user can read Paymenter’s configuration and database.',
        'private-pipe-required' => 'This command needs private input. Run the command shown under Help, Command line.',
        'billing-event-unverified' => 'The daily billing schedule couldn’t be verified. Check the cron job and billing time before running full backups.',
        'billing-guard-unavailable' => 'The cron job could not record the billing schedule. Check that the site user can write the data folder.',
        'backup-tick-unavailable' => 'The scheduler couldn’t start Backups. Check the program paths and data folder.',

        // Credentials
        'credentials-file-ambiguous' => 'Multiple credentials files found. Preserve all copies and identify which one belongs to this installation before planning a repair.',
        'credentials-unreadable' => 'Saved keys can\'t be read. Restore the matching APP_KEY or APP_PREVIOUS_KEYS in Paymenter\'s .env. Keep the credentials file for earlier S3 backups.',
        'credentials-invalid' => 'Invalid S3 access keys. Check the access key ID and secret access key from your provider.',
        'credentials-save-failed' => 'The encrypted keys file couldn\'t be written. Check that the site user can write the data folder.',
        's3-credentials-required' => 'Add S3 keys in Settings, S3, to upload backups.',

        // Encryption
        'archive-encryption-tool-missing' => 'GnuPG (gpg) wasn\'t found. Install it, or set its path under Advanced, Programs.',
        'archive-encryption-tool-unusable' => 'GnuPG (gpg) or its gpg-agent and gpgconf helpers aren\'t usable here. Install the complete gnupg package and check the path under Advanced, Programs.',
        'archive-key-required' => 'Uploads to S3 need a recovery key. Save settings with "Encrypt uploads" on to create one.',
        'archive-key-save-required' => 'Save the recovery key outside this server and confirm it. Uploads to S3 start after that.',
        'archive-key-invalid' => 'This recovery key or its fingerprint isn\'t valid. A passphrase needs at least 20 characters, at most 1024 bytes and no control characters.',
        'archive-key-unavailable' => 'Recovery key missing. On the server, use paymenter_backups encryption-key import with the original key and fingerprint (Help, Command line).',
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
        'delivery-ciphertext-unavailable' => 'The last upload couldn\'t use the encrypted file. Keep the local copy.',
        'legacy-plaintext-delivery-blocked' => 'The last upload was blocked because it started before encryption was required. Keep the local copy.',

        // Capture
        'maintenance-unsafe' => 'Unsafe maintenance settings. Check who put the site in maintenance mode and wait for that work to finish. Full backups need standard maintenance mode without a bypass URL or redirect.',
        'maintenance-driver-unsupported' => 'Full backups need file-based maintenance mode. Set APP_MAINTENANCE_DRIVER=file in .env.',
        'extension-files-changed' => 'Extension files changed during the copy. Keep extension files unchanged during backup. Scheduled backups try again at the next full backup time.',
        'maintenance-changed' => 'Someone turned maintenance mode on or off during the backup. Try again.',
        'maintenance-ownership-uncertain' => 'The site may still be in maintenance mode. Run paymenter_backups recover (Help, Command line).',
        'process-state-uncertain' => 'A backup process may still be running. Run paymenter_backups recover (Help, Command line).',
        'app-key-not-in-backup' => 'Paymenter\'s keys don\'t match .env. Compare APP_KEY and APP_PREVIOUS_KEYS in Paymenter\'s .env with the active configuration. Preserve the original keys.',
        'external-durable-state-unsupported' => 'The site stores data elsewhere, for example in Redis. Full backups need file or database storage. The Backups tab lists the .env changes.',
        'external-symlink-target' => 'Broken or external link in Paymenter. Check where the link should lead without moving live files. Full backups need every link to resolve inside Paymenter. Back up shared files separately.',
        'unsupported-db-objects' => 'The database has views, triggers, routines, events or non-InnoDB tables. These backups support InnoDB tables only.',
        'unsupported-database' => 'The database name is missing. Set DB_DATABASE in Paymenter\'s .env to the name of the shop database.',
        'migration-query-failed' => 'The backup couldn’t read the database update history. Check that Paymenter’s database user can read the migrations table.',
        'migration-files-unreadable' => 'The backup couldn’t check the database update files. Check that the site user can read database/migrations in the Paymenter folder.',
        'database-inventory-failed' => 'The database couldn\'t be inspected. Check the database user\'s permissions.',
        'database-changed-during-capture' => 'The database changed during the backup. Pause other programs that write to the database before the next full backup.',
        'capture-timeout' => 'The backup took longer than the backup time limit. Raise it under Advanced, Time limits.',
        'child-timeout' => 'The backup took longer than the backup time limit. Raise it under Advanced, Time limits.',
        'child-failed' => 'A backup tool failed. Check Programs under Advanced, and file permissions. Keep application files unchanged during the backup.',
        'child-output-limit' => 'A backup tool produced too much output.',
        'capture-failed' => 'The backup failed unexpectedly. Review Server checks on the Backups tab before trying again.',
        'capture-interrupted' => 'The backup stopped before it finished. Check that the server is running and create a new backup.',
        'failed-work-cleanup-failed' => 'Temporary files from a failed backup couldn\'t be removed safely. Check who owns them, then try again.',
        'recovery-failed' => 'Backups could not confirm that the site reopened safely. Run paymenter_backups recover and follow Command line in Help.',
        'unresolved-run-not-found' => 'That backup has no unresolved recovery record. Run paymenter_backups recover to see the records that still need attention.',
        'dump-empty' => 'The database export was empty. Check the database name and user in Paymenter\'s .env.',
        'disk-reserve-exceeded' => 'Too little free disk space. Free space on the server above the Keep free limit in Settings, This server.',
        'local-byte-budget-exceeded' => 'Backup space is full. Delete old backups, or raise Space limit in Settings, This server.',
        'destination-unsafe' => 'The backup folder isn\'t safe to use. Use a separate folder outside Paymenter and all public web folders, owned by the site user with mode 0700.',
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
        'retrieve-intent-invalid' => 'An earlier download from S3 left a damaged record. Check the data folder.',
        'retention-pointer-update-failed' => 'Couldn\'t update the "latest backup" file in S3. Check that the S3 keys allow writes, then run cleanup again.',
        'remote-copy-missing' => 'The S3 copy is missing. Check the bucket\'s lifecycle rules.',
        'remote-copy-damaged' => 'The S3 copy doesn\'t match its backup record. Use another backup.',
        'remote-copy-unknown' => 'The S3 copy hasn\'t been checked yet. Verify it.',
        'remote-copy-unavailable' => 'No completed S3 copy is recorded for this backup. Check its upload status before downloading from S3.',
        'remote-check-failed' => 'The S3 check couldn\'t finish. Check S3 access and try again.',
        'remote-archive-size-mismatch' => 'S3 file size mismatch',
        'remote-archive-checksum-mismatch' => 'S3 checksum mismatch',
        'remote-scope-changed' => 'This copy is in an old S3 bucket or folder. Switch back to those S3 settings to use it.',
        'delivery-destination-changed' => 'S3 settings changed during the upload. Use Upload to S3 again.',
        'delete-no-verified-local-survivor' => 'No other verified backup on this server. Create or verify one first.',
        'delete-no-verified-s3-survivor' => 'No other verified backup in S3. Upload one first.',
        'delete-last-s3-backup' => 'This is the newest backup in S3. Upload a newer one first.',
        'delete-location-invalid' => 'Choose where to delete from: this server, S3, or both.',
        'delete-location-changed' => 'An earlier deletion of this backup targeted another place. Choose that same place to finish it.',
        'retrieve-local-copy-exists' => 'A file with this backup\'s name already exists on this server. Check the backup folder.',
        'retrieve-spool-changed' => 'An interrupted download from S3 changed on disk. Check the data folder, then try again.',
        'multipart-destination-mismatch' => 'An unfinished upload is in an old S3 bucket or folder. Add a bucket lifecycle rule that deletes incomplete uploads.',
        'schedule-superseded' => 'Replaced by a newer scheduled backup, or the schedule changed.',
        'remote-object-too-large' => 'A backup record in S3 is larger than allowed, so it isn\'t used.',
        'retention-remote-scope-changed' => 'Cleanup kept an S3 copy that\'s outside the current bucket or folder.',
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
        'destination-probe-failed' => 'The storage test couldn\'t write and read back a test file. Check write and read access to the destination.',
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
        'operation-failed' => 'The command didn\'t finish. Check the task list and Advanced, Programs, then try again.',
    ];

    public static function error(?string $code, ?string $updateMode = null): string
    {
        if ($code === null || $code === '') { return ''; }
        if ($updateMode !== null && str_starts_with($code, 'delete-')) {
            $type = strtolower(Messages::type($updateMode));
            $reason = 'A backup made during an update can’t replace this one.';
            $local = "After the update, make a new {$type} backup on this server.";
            $s3 = "After the update, make a new {$type} backup and upload it to S3.";
            if ($code === 'delete-latest-remote-copy') { return "This is the newest {$type} backup in S3. {$s3}"; }
            if ($code === 'delete-last-s3-backup') { return "{$reason} {$s3}"; }
            if ($code === 'delete-last-backup') { return "{$reason} {$local}"; }
            if ($code === 'delete-no-verified-s3-survivor') { return "No other verified {$type} backup in S3. {$s3}"; }
            if (in_array($code, ['delete-no-verified-survivor', 'delete-no-verified-local-survivor'], true)) {
                return "No other verified {$type} backup on this server. {$local}";
            }
        }
        return self::ERRORS[$code] ?? 'The task failed with an unrecognized error. ' . self::CHECK_TASK;
    }

    /** What each program must be, by the engine's check. */
    private const TOOLS = [
        'python' => 'Python 3.10 or newer', 'php' => 'PHP CLI 8.3 or newer', 'dump' => 'mysqldump or mariadb-dump',
        'mysql' => 'the mysql or mariadb client', 'tar' => 'GNU tar', 'gzip' => 'GNU gzip', 'gpg' => 'gpg',
    ];

    public static function requiredProgram(?string $tool): string
    {
        return self::TOOLS[$tool] ?? 'a compatible program';
    }

    /** Why a detected program can't be used and what to enter, for the text under its empty path. */
    public static function toolProblem(string $tool, ?string $code, string $program): string
    {
        $needed = self::requiredProgram($tool);
        return match (true) {
            $code === 'archive-encryption-tool-unusable' => 'Not usable. Install the complete gnupg package.',
            $program === '' => 'Not found',
            $code === 'gzip-busybox' => $program . ' is BusyBox. Backups needs GNU gzip.',
            $code === 'tool-capability-unsupported' => $program . ' is incompatible. Enter the path to ' . $needed . '.',
            default => $program . ' can\'t be run. Enter the path to a working copy of ' . $needed . '.',
        };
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
}
