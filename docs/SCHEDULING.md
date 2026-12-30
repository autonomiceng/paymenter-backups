# Scheduling and capture

When backups run, how a request is admitted and what each type captures. Setting up
the scheduler and its locks is in [installation](INSTALL.md#scheduler-and-job-locks).

## The tick

- The native tick runs every minute, even in maintenance mode. It uses no cache mutex
  (`withoutOverlapping`, `onOneServer`): the private flock decides.
- The tick is the only detached launcher. A terminal `run --execute` runs in the
  foreground. PHP-FPM, the ordinary queue and a caller holding a job lock never run a
  capture. A launcher closes inherited descriptors and starts its own session.
- While the site is in maintenance, the tick only runs guarded auto-recovery, and a
  scheduled capture skips a site that was already in maintenance.

## Schedules

- A saved schedule change starts at the next future slot. A time zone change restarts
  both schedules; any other edit only its own.
- After an outage, only the latest due slot within eight days is queued: one fresh
  backup, never a backlog. A queued task expires `request_max_age` (24 hours) after it
  was queued. An upload to S3 has no such limit; [Retries](#retries) says when one ends.
- Hourly slots skip a DST gap and run a repeated wall time once. UTC avoids both.
- Saving cancels unstarted scheduled requests of a schedule that was turned off,
  edited or replaced.
- Work is picked least recently tried first, with a 60-second retry delay; a new full
  backup wins a tie in the same tick.
- A full backup covers a waiting scheduled database slot at or before its database
  snapshot, but only while a copy of it passes a current check. Coverage is recorded
  before upload and survives a later delete. A full backup that failed, did not recover the
  shop or caught an unfinished update cannot cover a slot. Manual requests are never covered.

## Retries

- A failing capture tool gets at most three attempts within the request's age. Waiting
  for jobs uses no attempt. Database requests waiting for jobs or lock checks keep
  retrying past `request_max_age`.
- After a day without a finished capture, one warning asks staff to check the scheduler
  and queue jobs and their locks. Backups can't safely stop a job that may be changing
  data.
- A failed or timed-out database inventory check is final, with
  `database-inventory-failed`.
- A scheduled full backup whose extension files changed skips to the next full slot.
- Repeated failures need a person: another copy can't fix a failing database or export
  tool.
- A failed upload retries after 60 seconds, doubling up to one hour, with the same
  prepared bytes and destination. A changed destination ends the upload as failed,
  once: no retry moves a backup to another destination. A new **Upload to S3** or
  `deliver` prepares again for the current destination; parts already sent stay in the
  old bucket for its lifecycle rule.
- A backup still waiting for its upload is kept from automatic cleanup and counts
  toward the budget. Cancelling stops the retries but deletes neither the backup nor
  what was prepared.

## Billing window

- Paymenter bills once a day at `cronjob_time`, and a skipped daily minute does not catch
  up. So every capture that takes job locks stays clear of it.
- Each tick records the native billing event's schedule and time zone and the next
  eight days of billing times in a private guard. Full backups, and database backups
  that take job locks, need a fresh matching guard; one older than 180 seconds refuses.
  `artisan backups:guard` refreshes it from a terminal.
- No backup that takes job locks starts from `lock_timeout + capture_timeout + 30`
  seconds (full) or `max(lock_timeout, 60) + capture_timeout + 30` seconds (database)
  before the billing minute until 60 seconds after it, both widened by
  `billing_margin_seconds`. The 30 seconds cover stopping processes and releasing locks.
- A database backup checks the billing window before taking locks and again after
  waiting. Its inventory and dump share `capture_timeout`; compression, hashing and
  upload come after the locks are released.

## Job discovery

- Discovery reads the account crontab, system and user systemd timers and their
  services, and active, enabled or static services, with bounded reads. The tick caches
  it for the page at most every five minutes; the page calls data older than 15 minutes
  stale. Capture always discovers again: a cache never authorizes it.
- Without lingering, the site user's systemd manager starts at a login and stops soon after
  the last one ends. Discovery checks the manager before and after reading the jobs.
  If a login is pending or the manager changes, discovery starts over. A stopped manager
  runs nothing. Discovery skips services already listed as masked, missing or unable
  to load. The process check after locking still catches their running workers. If a
  loaded service disappears before its commands are read, discovery repeats the
  inventory once. All systemd reads share five seconds. An unreadable manager or
  incomplete list still refuses the backup.
- It lists only jobs that run as the backup's own account. A job that runs as root or
  another user and writes the site is not seen: stop it during a full backup.
- It refuses with no scheduler, failed or incomplete discovery, unsupported or unlocked
  jobs, unsafe or missing locks, or a lock list that differs from what it found. Full
  backups also refuse continuous workers.
- Locks open without being created, in a stable order, and writers are checked again
  once they are held.
- A worker is classified by the command after `artisan`, skipping only `--quiet`, `-q`,
  `--no-interaction` and `-n`.
- A queue service that systemd restarts refuses even when no worker is running now.
- Commands on the page are rebuilt from recognized tokens; raw cron, service or process
  text never enters a record.
- An unsafe guarded scheduler script stays visible as unsupported, with its guarded
  command, so the page never suggests replacing the guard with Artisan.

## Waiting for jobs

- A full backup that finds a job lock taken sends SIGTERM once to each PHP process
  running a bounded `queue:work`, then waits up to `lock_timeout`. Laravel's worker
  leaves after its current job. This needs PHP's pcntl; without it no signal is sent.
  A job longer than the wait defers the backup.
- A database backup with verified locks takes them and waits up to
  `max(lock_timeout, 60)` seconds, so it outlasts the suggested `--max-time=50` worker.
  A worker with a longer `--max-time` can defer it past that.
- Continuous workers, such as a stock systemd `queue:work`, may keep running during a
  database backup: their lifetime lock gives no boundary between jobs, so database
  backups leave them out. Full backups refuse them. Backups never stops one.
- Only a complete fresh inventory with nothing to coordinate allows a database backup
  without locks, and the page says such snapshots can overlap jobs. A snapshot can then
  hold a job's intermediate commits: it is InnoDB-consistent, not atomic across a
  multi-step job.
- Busy jobs defer the backup without a failed run or an alert.

## Full backup checks

- Database-backed framework stores must use the captured connection; file stores and the
  local disk must be inside the app. Unknown stores refuse.
- The host assumptions confirmation covers custom extensions, direct Redis, other
  connections, panel or Supervisor launchers and undeclared writers. Both types need the
  no-concurrent-schema-change confirmation: seeing no migration proves nothing.
- A service override or cached configuration that supplies a different `APP_KEY` or
  `APP_PREVIOUS_KEYS` blocks full backups, since a restore could lose encrypted
  settings. Database backups go on.
- Readiness calls busy, billing and job-lock states waiting, recovery needs-recovery,
  and other refusals needs-setup.

## Capture types

`database-online` is a transactional InnoDB SQL snapshot taken without maintenance, with
no concurrent schema changes. Its manifest says it holds no files and no provider state.

`full-quiesced` keeps its old name and archive format, but the site stays online: it
never runs `artisan down`, drains requests or checks for HTTP 503. It takes the backup
lock and the verified job locks, then one transactional SQL dump and the whole app. The
manifest guarantee is `transactional-database-and-live-app-files`: not an atomic
snapshot while pages can still write.

- The whole extension tree (paths, types, owner and mode, inode, size, change times and
  file hashes) is compared before the dump and after the app copy. A change discards
  the capture.
- Left out, and listed in the manifest: `storage/logs`, `storage/framework/cache`,
  `storage/framework/sessions`, `storage/framework/views` and `storage/debugbar`. The
  archive has those folders empty, with `storage/framework/cache/data`, so Laravel boots
  after extraction. Users sign in again.
- `storage/app` (uploads, invoices, attachments) is copied live. The app copy may exit 1
  only when every stderr line is GNU tar's `file changed as we read it` or `File removed
  before we read it` for a path inside `storage/app`. Anything else fails: other paths,
  keys or code, symlinks, hard links, mixed messages, read errors, other exit codes.
- A changed or removed file gets one more app copy under the same locks and deadline,
  without a second dump. Files still changing then are listed in `unstable_paths`.
  Invoice PDFs can be made again from the restored database.
- `--ignore-failed-read` is never used. Don't update code or schema during a capture.
- A foreground capture keeps safe maintenance files that were already there; a
  scheduled one skips the site.

## Database dump

- Client settings go in a temporary private defaults file, and `--defaults-file` is the
  first option. The dump is transactional, quick and hex-blob.
- Visible routines, events, views or triggers, and non-InnoDB tables, refuse; so does a
  failed inventory query. Seeing none is accepted with the current user's grants
  recorded, without claiming hidden objects don't exist: on MariaDB 10.6 an account
  limited to its own schema sees views but not routines, events or triggers defined by
  root. From MariaDB 10.11.16, 11.4.10 and 11.8.6 the same account also sees the trigger,
  which blocks the dump.
- Don't add dump options that need `mysql.proc` privileges. There is one dump; live
  changes never start a second.

A full backup keeps `.env` and APP_KEY, Passport keys, native storage, release and
extension files, ACLs, extended attributes and symlinks. Its work and output stay
outside the app and every web root. It is not a backup of host settings, cron, Redis,
object storage or provider actions.
