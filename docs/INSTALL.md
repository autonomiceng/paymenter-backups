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
site or database follow [recovery](RECOVERY.md#full-restore-into-an-isolated-new-hostpath).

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
after that the folder moves only from the terminal ([fix the saved data
folder](CLI.md#fix-the-saved-data-folder)). Both schedules start off, with local storage
on. Once the checks pass, hourly database and weekly full backups are a good start.

The Backups page is the only web settings editor; the native Extensions page only
enables, disables and uninstalls. If the saved list of public web folders is damaged,
enter the complete list again in Backups settings and confirm it; leave it empty only
if the account has no other public web folder.

## Scheduler and job locks

Paymenter's own server setup runs `schedule:run` every minute, from cron or a systemd
timer; follow [Paymenter's installation guide](https://paymenter.org/docs/installation/install).
Backups never installs, enables or edits those jobs. Use exactly one scheduler.

Full backups need the scheduler and queue jobs to take cooperative locks. Save Backups
settings first: that creates `scheduler.lock` and `queue.lock` as 0600 files. Then
replace your scheduler and queue lines with the ones the page suggests, rather than
adding a second scheduler. Accepted forms run `flock PATH php APP/artisan
schedule:run` or `queue:work` directly, or `cd APP && flock PATH php artisan …`, with
`-x`, `-n`, `-w N` and `-E N` recognized. Shared locks, compound shell lines, fd locks
and other cron forms refuse full backups. A systemd timer service can use the same
flock command. A continuous queue service must become bounded, locked work before
full backups can run. Database backups need no lock setup while no discovered job takes a
lock and `job_lock_paths` is empty; once one job is locked, lock every bounded worker too.

Copy cron lines exactly: cron needs `\%` for a literal `%`, even inside quotes, because
it sends everything after a bare `%` to standard input. Terminal commands and systemd
use ordinary quoting.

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
an alert: a healthy check closes it. Rotate `observer.log` with the host's log
rotation.

It cannot notice a stopped host, cron service, database, PHP or data folder: watch the
job's exit status and output with the host's own monitoring. A crash between the mail
server accepting a message and the ledger recording it can repeat that message.

## S3

S3 needs TLS. Encryption is on by default. When **Upload to S3** and **Encrypt backups
in S3** are on and no recovery key exists, Save creates one, random or from the
passphrase you enter. Show or download it, save it off this server, then confirm **I
saved this recovery key outside this server**. Uploads start only after that, and need
working GnuPG; local backups go on meanwhile, and a failed upload keeps the local copy.
A replacement key stays pending while uploads use the active key. Keep every recovery
key you export: older copies still need theirs.

Local backups, recovery kits and staff downloads are plaintext. They contain `.env`,
APP_KEY, the database and Passport keys, but never S3 credentials. Turning encryption
off needs a fresh acknowledgement on that save.

Give dedicated credentials only this installation's prefix, `PREFIX/INSTALLATION-UUID/`:
list, PutObject, GetObject, DeleteObject and multipart create, upload, complete and
abort. A restored installation with a new UUID needs its own grant. Backups never
changes bucket policy. Versioning and Object Lock are your choice; under versioning a
delete only adds a delete marker.

Before scheduling, choose **Test storage** or run `destination-test`. The newest
finished test for the current settings must pass; a queued test waits while the site is
in maintenance. Test again after changing the destination, turning on encryption or
activating a new key.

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

The **Checks** rail on the Backups tab shows Tools, Cron job, Health check, Data folder,
This server and S3 separately. S3 passes once it is set up and a storage test passed for
the current destination and recovery key; S3 that isn't selected doesn't block local
schedules.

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
