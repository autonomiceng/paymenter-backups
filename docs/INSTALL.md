# Installation

## Requirements

Linux, Python 3.10 or newer, and the site's PHP 8.3 or newer with POSIX support. The
ZIP includes a pinned S3 SDK: do not run pip or Composer in Paymenter for this
extension. The server also needs GNU tar, GNU gzip and a supported MariaDB/MySQL dump
client. Only non-UTC schedules need time zone data (`tzdata`). Minimal images such as
Alpine may need the `tzdata` package installed. Encrypted S3 uploads need the full
GnuPG package (`gpg`, `gpg-agent`, `gpgconf`); it is a server dependency, not bundled,
and the server administrator keeps it updated. Backups checks these and names what is
missing; it never installs packages or changes hosting settings.

## Build and upload

Build on a separate development machine:

```sh
python3 tools/build_release.py
(cd dist && sha256sum -c Backups-*.zip.sha256)
```

The ZIP has one top-level `Backups/` folder. In Paymenter's **Available Extensions**,
open **Ready to Install / Upload** and upload the ZIP. You can also extract that
folder to `extensions/Others/Backups` yourself and open the same tab.
Choose **Install** for Backups, then enable it on the extension's edit page and save.
Uploading files or running the install hook alone does not create the extension row.
Check that both schedules are off before setup.

## Upgrade an installed copy

Keep the previous ZIP, a verified backup, the private data folder and the recovery
keys safe. Pause the scheduler and workers and start no backup by hand. Then clear
any search in History and wait until no page shows **Starting** or **Running**. If
the page can't read the backups, assume one is running. A backup that has started
keeps running after the pause and fails when its code changes. Leave **Queued** and
**Waiting** backups. Upload the new ZIP through **Available Extensions**.
Paymenter replaces the existing folder and keeps the installed row. Leave the
extension installed. Uninstalling disconnects the settings even though private state
and the S3 prefix survive.

Check the version, enabled state, data folder, schedules and history before
restarting jobs. After the next scheduled tick, run the [health check](#health-check)
and check [readiness](#installation-readiness-and-installer-handoff). A backup that
waited too long expires, and a newer scheduled one replaces it. Look in History and
start one by hand if you still need it. Before going
back to an older release, read the [credential warning](#credentials). For a lost
site or database follow [recovery](RECOVERY.md#restore-a-backup).

## Data folder and first save

Choose an owner-private data folder outside the app and every web root. The default is
`paymenter-backups-private` beside the app, mode 0700, owned by the site user. In
Backups settings, list every other public web folder on this account, one full path per
line. Check the hosting quota, the PHP-FPM user and `open_basedir`.

Name the site's real CLI PHP in the PHP path setting when it is not the system one.
Blank program paths detect trusted programs; a path you enter is used as given. Paths
are checked in a short Python child, so a web pool whose `open_basedir` excludes system
program folders still works.

Open **System > Backups**. The Backups tab lists what is still needed; Settings edits
everything in one form. Set the data folder and program paths before the first save if
the defaults don't fit. The first save creates the data folder and the installation ID;
after that the data folder can't be moved. To store new backups elsewhere, change
**Backup folder**. If the saved path itself is wrong, [correct
it](CLI.md#fix-the-saved-data-folder). Both schedules start off, with local storage on.
Once the checks pass, hourly database and weekly full backups are a good start.

The Backups page is the only web settings editor; the native Extensions page only
enables, disables and uninstalls. If the saved list of public web folders is damaged,
enter the complete list again in Backups settings and confirm it; leave it empty only
if the account has no other public web folder.

## Scheduler and job locks

Find what starts Paymenter’s scheduler and workers before changing anything.
Check the site account, application path and lock files. There must be exactly
one scheduler running every minute. Backups never installs or changes jobs.

Full backups need an exclusive `flock` around each job. Saving Backups settings
creates `scheduler.lock` and `queue.lock` as 0600 files in the data folder.
For Artisan, run PHP directly under the lock with `schedule:run` or a bounded
`queue:work` such as `queue:work --stop-when-empty --max-time=50`. Long-running
commands like `schedule:work`, `queue:listen` and Horizon cannot pause for a
full backup, even with a lock. Shared locks, file descriptor locks and compound
shell commands are unsupported.

Before switching jobs, identify the launcher and prevent automatic restarts.
For `queue:listen`, Horizon, `schedule:work` or an unbounded `queue:work`, let
the current job finish, then stop the process gracefully. Check that it has
exited and stays stopped before starting its replacement.

- **Cron**. Find the entry in the site user’s crontab. Compare it with the
  examples under **Help**, **Scheduler and queue worker**. Keep the correct
  paths and options for this installation. Accepted forms include
  `flock PATH php APP/artisan schedule:run` and `cd APP && flock PATH php artisan schedule:run`.
  The same forms work with a bounded worker. Recognized lock options include
  `-x`, `-n`, `-w N` and `-E N`. Cron requires `\%` for a literal percent,
  even inside quotes. In a terminal, use a single `%`.
- **Systemd timer**. Find the timer and service in the system or site user’s
  manager. Check the service’s `ExecStart` for the direct command above using
  absolute paths, without the cron timing fields. In `ExecStart`, write a literal
  percent sign as `%%` even inside quotes. The service must exit between
  runs. Check its restart policy as well as its command.
- **Supervisor**. Check the configured command, working directory, account and
  restart policy. A continuously restarted worker still prevents a full backup.
  Switch to a bounded, locked job in cron or a timer.
- **Started by hand or unknown**. Check the running process, its parent, user
  and working directory. A running process alone does not tell Backups what
  started it. For a one-off job, wait for it to finish and check that it stays
  stopped. For a continuous process, follow the shutdown steps above.

Check the job list again after the scheduler refreshes it. Database backups
need no lock setup while no discovered job takes a lock and `job_lock_paths`
is empty. Once one job is locked, lock every bounded worker too.

A site that starts its scheduler from a guarded script instead of Artisan sets the
operating system variable `PAYMENTER_BACKUPS_GUARDED_SCHEDULER` to that script's
absolute path, for example `/opt/paymenter/scheduler.php`. A Laravel `.env` entry is not
enough. Set it for the PHP web service, scheduler and cron, and the Backups CLI: in a
container's environment (`ENV PAYMENTER_BACKUPS_GUARDED_SCHEDULER=/opt/paymenter/scheduler.php`),
a systemd `Environment=` line, or `export` before a terminal command. Restart the
affected services. The launcher must be exactly
`flock PATH /usr/local/bin/php /opt/paymenter/scheduler.php`, with no other arguments.
The script must be owned by root, not group or world writable, with no symlink in its
path; the path uses letters, numbers, spaces or `_@%+=:,./-`, without dot segments or
repeated or trailing slashes. Remove old cron entries when you switch scripts: an
unknown PHP launcher keeps refusing full backups.

## Health check

After the first save, add a separate cron job as the site user:

```cron
*/5 * * * * /path/to/php /path/to/app/artisan backups:observe >> /path/to/private/observer.log 2>&1
```

Keep it outside `schedule:run`, the queue workers and their locks, so it notices when
either stops. It never starts backup work. It mails Paymenter's system email address,
so set that to the staff mailbox and turn on system mail, then run `backups:observe`
once as the site user and check its exit status. Mail goes out when a backup fails for
good or a copy misses its schedule and recovery window; one message per incident, and
a failed send retries on the next check. Don't delete the incident ledger to silence
an alert: a healthy check closes it. Another extension can read the open incidents from
`Reads::needsStaff()`. Rotate `observer.log` with the host's log
rotation.

An incident ledger it can't read is started again, so an open incident can be mailed once more. If
`incidents.json` in the data folder is a link or a folder, remove that by hand.

It cannot mail about a stopped host, cron service, database, PHP or missing data folder
(`Reads::needsStaff()` does tell the last one): watch the
job's exit status and output with the host's own monitoring. A crash between the mail
server accepting a message and the ledger recording it can repeat that message.

## S3

Follow [Set up a private backup bucket](STORAGE.md) to choose a provider, limit
the server key, save the recovery key and test storage before scheduling.

S3 needs TLS. Encryption is on by default. The first save with encrypted uploads
enabled creates a random recovery key or uses the passphrase you supply.
Local backups continue while the key awaits confirmation. A failed upload keeps
the local copy. When you rotate keys, uploads continue with the active key until
you confirm its replacement.

Local backups, recovery kits and staff downloads are plaintext. They contain `.env`,
APP_KEY, the database and Passport keys, but never S3 credentials. Turning encryption
off needs a fresh acknowledgement on that save.

## Credentials

Credentials are write-only on the page, or sent as JSON on stdin to `config set`. If
the credential file can't be read after APP_KEY was lost, restore the old APP_KEY or
previous keys first. Otherwise move the old file out of the data folder yourself, then
save new credentials; Backups never overwrites it.

Before going back to an older release, copy the encrypted credential file to a private
place. Some releases from before archive encryption replace the whole file when S3
settings are saved, which erases the recovery keys. Save no S3 settings there.

## What a backup covers

Both types need no concurrent updates, migrations or schema changes. A backup covers
the app and its database, not host, cron, Redis, external object storage or provider
state. A database backup is a transactional InnoDB snapshot, not a snapshot of files.
Read [RECOVERY](RECOVERY.md) before using a backup or acknowledging an unclear run.

## Installation readiness and installer handoff

**Server checks** on the Backups tab shows the cron job, health check, programs, data folder
and stores separately. **Storage** shows S3 and its last test, which counts only for the
current destination and recovery key; S3 that isn't selected doesn't block local schedules.

An external installer can use:

```sh
/path/to/php /path/to/app/artisan backups:readiness --prepare --kind=database
```

Use `--kind=full` for the full schedule. Omit `--prepare` for a read-only check, and
omit `--kind` to require both types. It prints JSON and exits 0 when the selected type
is ready, 1 otherwise. `schema_version: 1` holds `ready`, `checks` (each with `state`,
`code`, `next_step`) and `schedules` (`full` and `database`, each with `ready`,
`blockers`, `next_steps`). A start-up failure returns `ready:false`, `error` and
`next_step` instead. Don't parse the prose. It never installs anything or turns on a
schedule.

`--prepare` creates the installation ID, the suggested lock files and owner-private
local storage, and writes, reads and removes its own small probe file. It never changes
existing unsafe permissions. It checks the byte budget and free-space reserve, not the
future archive size, hosting quota, capture or restore.

The cron job check needs a tick from Paymenter's scheduled event within five minutes;
a manual `tick --execute` doesn't count. The health check must have run within
15 minutes with this installation's ledger. Incident mail unsent for 15 minutes shows as
`staff-mail-not-configured` on that check, a warning that never stops a schedule, so
read the check itself, not only `ready` or the exit status. A manual run proves it ran
once, not that the cron job exists.

Commission in this order: prepare with schedules off; fix any tool or storage item;
set up Paymenter's scheduler and the health check cron job; run `backups:observe` once;
set up and test S3 and save its recovery key, if you use it; check readiness for the
type; then turn on that schedule in Settings. An installer can also send JSON on stdin
to `artisan backups:config-set` (for example `{"database_schedule":"hourly"}`), which
passes the same readiness gate as Save. A refusal leaves the schedule unchanged and
names the next step. S3 keys must be saved and the destination tested before a
separate save turns on a schedule.

This is commissioning, not a proof of full backup, download or restore.
