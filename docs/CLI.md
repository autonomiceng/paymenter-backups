# Command line

Run commands on the server as the site user, over ordinary SSH from elsewhere. The
shipped engine loads its own pinned SDK. Never put credentials in command arguments.

```sh
python3 -I /path/to/Backups/runtime/cli.py \
  --app /srv/paymenter --private-root /srv/paymenter-backups-private \
  --php /usr/bin/php --bridge /srv/paymenter/extensions/Others/Backups/bridge.php \
  status
```

A source checkout uses `bin/paymenter-backups` with the same arguments. Global flags
come before the command. Defaults: the app is the working directory, the private root
is `paymenter-backups-private` beside the app, the bridge is
`extensions/Others/Backups/bridge.php` in the app, and PHP is `/usr/bin/php`: name the
site's real CLI PHP. Every command prints JSON. A failure prints a safe error code,
with an optional field and detail, to stderr and exits 1. `--version` and `--help`
need no application.

| Workflow | Behavior |
| --- | --- |
| `config show` | Cold read, redacted runtime configuration |
| `config validate` | Cold read and configuration validation |
| `config check` | JSON stdin `{"settings":{…}}`; validates proposed settings, writes nothing |
| `config set` | JSON stdin; native nonsecret writes through audited Eloquent |
| `init` | Explicitly provision private installation identity and policy |
| `readiness [--prepare]` | Installation checks and per-type schedule blockers; prepare private/local storage without enabling schedules |
| `schedule show [--kind full\|database]` | Per-type schedule configuration and next slots |
| `schedule set --kind full\|database` | JSON stdin; frequency/time/weekdays/timezone, database every_hours/minute |
| `schedule enable`, `schedule disable` | Optional --kind; unqualified disable disables both; ambiguous set/enable refuse |
| `plan` | Admission assessment and consistency scope |
| `run` | Plan only |
| `run --execute` | Foreground full backup (`full-quiesced`), then delivery if configured. `remote_delivered: true` follows S3 readback |
| `run --execute --mode database-online` | Transactional SQL snapshot only |
| `list`, `status` | Offline durable runs, recovery state and requests. A record that can't be read is `{family, id, code}`: last in `list`, under `unreadable` in `status` |
| `overview [--offline]` | Whitelisted backups, tasks and readiness; no archive paths, manifests or results. Offline, `in_s3` and `s3_usable` repeat the last recorded upload or check, not what S3 holds now |
| `verify ID [--show]` | Offline whole archive, gzip trailer and payload verification |
| `verify ID --record` | Same check under the run lock; records the identity that enables admin download |
| `deliver ID` | Idempotent S3 delivery; repairs missing/corrupt remote markers; prepares an unfinished upload again after a destination change |
| `retention plan`, `retention apply` | Preview or explicitly delete verified owned artifacts |
| `delete ID [--location local\|s3\|all] [--execute]` | Preview or remove selected copies, protecting a survivor at each location |
| `retrieve ID [--execute]` | Preview or retrieve and verify an S3-only backup for local download |
| `destination-test` | Owned local/S3 probe, readback, cleanup |
| `requests create --action ACTION` | Durable admin-style request; JSON stdin arguments, including `delete` |
| `requests list`, `requests cancel ID` | Inspect or cancel pending/deferred requests. `requests list` ends with the records that can't be read, as `list` does |
| `tick --execute` | Check-in (readiness counts only the scheduled event's), guarded recovery, then launch one eligible request; stops while maintenance is active; leaves the billing guard unchanged |
| `recover` | Offline recovery preview |
| `recover --execute`, `recover --auto` | Guarded offline recovery |
| `recover acknowledge --run ID` | Record operator resolution, preserve every app file |
| `set-aside runs/ID`, `set-aside requests/ID` | Move one damaged record into `set-aside/` in the data folder. Refuses a readable record, running work and maintenance mode. `next` says what to do |
| `export ID --output /private/new-kit` | Copy verified archive and recovery instructions |
| `encryption-key generate\|import\|acknowledge\|discard-pending\|status` | Prepare, activate or inspect the independent S3 recovery key |
| `recovery-key export --output /private/new-key.json [--fingerprint FULL]` | Export one recovery secret and its identity to a new private file |
| `credentials-rewrap` | Re-encrypt the S3 credentials and archive keys under the current APP_KEY |

`run --execute` and `list` include a `warning` if Paymenter had an unfinished database
update at capture. The backup is still saved. See [recovery](RECOVERY.md) before using it.

`status`, `list`, `overview --offline`, `verify`, `recover`, `set-aside` and `requests` work without
PHP, Laravel, the database or S3. Reads never create private state; `init`,
`config set`, `readiness --prepare` or `run --execute` create it. `export` and
`recovery-key export` read the current web folders from the database first and
refuse if they can't, so they need the live database. Native database TLS options
refuse with `database-tls-unsupported`; don't remove a TLS requirement to get past it.

## Saving settings

`config set`, the page's Save and `artisan backups:config-set` share one ten-second
lock; `busy` means nothing was written. S3 keys go to a new private file, and the
transaction that writes the changed rows also names that file, so a stopped save leaves
the old settings and keys or the new ones, never a mix. Only where there were no keys
before can a stopped first save leave its keys with the old settings. After the commit,
key files no row names are deleted; a refused save deletes its own. Only the writer's
checks before its transaction refuse for certain. Any later failure, including one after
the commit, is `config-write-outcome-unknown`: check the current settings and repeat
`config set` with the intended settings and keys.

Pipe secrets from your secret manager rather than saving JSON in shell history:

```sh
printf '%s\n' '{"settings":{"no_concurrent_ddl_acknowledged":true}}' |
  bin/paymenter-backups --app /srv/paymenter config set
printf '%s\n' '{"frequency":"weekly","time":"02:15","weekdays":[0,3],"timezone":"UTC"}' |
  bin/paymenter-backups --app /srv/paymenter schedule set --kind database
secret-manager-command |
  bin/paymenter-backups --app /srv/paymenter config set
printf '%s\n' '{"run_id":"RUN-ID"}' |
  bin/paymenter-backups --app /srv/paymenter requests create --action verify
```

The credential envelope is `{"credentials":{"access_key":"…","secret_key":"…",
"session_token":"…"}}`; `session_token` is optional. Clearing the S3 keys keeps the
recovery keys. Capture stops with `credentials-unreadable` when the file can't be read:
fix APP_KEY or restore the file before you enter credentials again.

Request arguments: `run_id` for `verify`, `deliver` and `delete`; `execute` (`true` is
required for `retention` deletion and for `delete`); `location` (`local`, `s3` or
`all`) for deletion; `mode` (`full-quiesced` or `database-online`) for `run`; `actor`,
a numeric administrator ID for the audit. An identical waiting manual request returns
the one already waiting. A `delete` is refused while another request for that backup is
active.

## Settings

Keys, defaults and rules shared by the page, `config set` and the engine. Stored rows
with other keys are ignored.

| Keys | Defaults | Rules |
| --- | --- | --- |
| full_schedule / full_time / full_weekdays | off / 03:00 / [6] | off,daily,weekly; HH:MM; JSON weekdays 0-6, nonempty for weekly |
| database_schedule / database_time / database_weekdays | off / 02:00 / [0,1,2,3,4,5,6] | off,hourly,daily,weekly; HH:MM; JSON weekdays, nonempty for weekly |
| database_every_hours / database_minute | 1 / 0 | hourly: N in 1,2,3,4,6,8,12; minute 0-59 |
| schedule_timezone | UTC | shared valid timezone |
| keep_local / upload_s3 | true / false | booleans; at least one true |
| retention_keep_full / retention_keep_database | 7 / 24 | positive integers |
| s3_retention_policy_full / s3_retention_policy_database | local-count / local-count | local-count,count,age,keep-all |
| s3_retention_keep_full / s3_retention_keep_database | 30 / 168 | positive integers |
| s3_retention_days_full / s3_retention_days_database | 90 / 90 | positive integers |
| full_host_assumptions_acknowledged | false | boolean; full only |
| no_concurrent_ddl_acknowledged | existing false default | boolean; both kinds |
| s3_encryption / gpg | true / empty | boolean / optional absolute executable path |
| job_lock_paths | [] | absolute JSON list; empty means derive |
| python,php,dump,mysql,tar,gzip | empty | optional absolute paths; empty means detect |
| plaintext_offsite_acknowledged | false | required for plaintext S3; freshly submitted when disabling encryption |
| local_path / extra_docroots | empty / [] | absolute path, empty means `PRIVATE_ROOT/backups`; absolute JSON list of every other web folder on the account |
| local_byte_budget / minimum_free_bytes | 10 GiB / 1 GiB | bytes; the budget is positive, the free-space reserve may be 0 |
| capture_timeout / lock_timeout / billing_margin_seconds | 300 / 15 / 120 | seconds |
| request_max_age | 86400 | seconds a queued task waits before it expires; an upload to S3, and a database backup that has started waiting for jobs, never expire |
| s3_region / s3_bucket / s3_endpoint | us-east-1 / empty / empty | bucket required for S3; endpoint empty for AWS, else an `https://` URL without credentials, query or fragment |
| s3_prefix / s3_path_style | paymenter / false | folder in the bucket, without empty, `.` or `..` parts; boolean |
| s3_timeout / s3_retries | 30 / 3 | positive integers |
| automatic_retention | true | false means cleanup runs only on `retention apply` |

Weekdays run from Monday 0 to Sunday 6. Size the byte budget against the real hosting
quota: free space on the disk is not a quota.

## Backups and copies

`delete ID` previews both copies; `--location local` or `--location s3` removes one.
It never changes cleanup settings.

```sh
bin/paymenter-backups --app /srv/paymenter delete RUN-ID
bin/paymenter-backups --app /srv/paymenter delete RUN-ID --execute
bin/paymenter-backups --app /srv/paymenter delete RUN-ID --location local --execute
```

`overview` is the page's status source. Each run has a status (`ready`, `damaged`,
`running`, `failed`, `attention`, `interrupted`, `deleting`, `delete-interrupted` or
`deleted`), size, locations, and either `download: ready` or `verify` when a new check
is needed.

For an S3-only backup, `retrieve ID` previews and `retrieve ID --execute` verifies it
and publishes a copy in the current backup folder within the disk limits. An
interrupted transfer keeps its original folder. `verify ID --record` checks the local
copy, or the S3 copy when there is none.

To keep seven full backups here and 90 days of full backups in S3:

```json
{"settings":{"retention_keep_full":7,"s3_retention_policy_full":"age","s3_retention_days_full":90}}
```

Use `_database` in place of `_full` for database backups. Here and in S3, cleanup applies
the same limits separately to backups marked **Database update unfinished**. These never
replace a backup made before the update. Failed uploads, damaged
copies and fresh retrievals can go over the count for a while. If S3 bucket rules also
expire objects, keep at least two complete full backups for longer than the time
between scheduled full backups.

S3 without encryption needs `upload_s3=true`, `s3_encryption=false`, an HTTPS endpoint
(blank means AWS for the region), region, bucket, prefix, path-style choice and
`plaintext_offsite_acknowledged=true`. The installation UUID is always added to the
prefix. Credentials and their permissions: [installation](INSTALL.md#s3).

## Fix the saved data folder

If the saved data-folder path is relative, contains `..` or names a symlink, correct it
here. Use the existing folder that holds `installation.json`; never pick a new one.
First run `status` with that `--private-root` and confirm `initialized: true` and the
known installation UUID. Then put the same folder in both the flag and the settings:

```sh
printf '%s\n' '{"settings":{"private_root":"/srv/paymenter-backups-private"}}' |
  python3 -I /srv/paymenter/extensions/Others/Backups/runtime/cli.py \
    --app /srv/paymenter --private-root /srv/paymenter-backups-private \
    --php /usr/bin/php config set
```

That keeps the UUID and the encrypted credentials and moves no files. If `status`
can't show the known UUID, stop: `config set` can start a fresh folder, and a guessed
path doesn't prove the old installation's identity.

## Schedules

```sh
printf '%s\n' '{"frequency":"hourly","every_hours":2,"minute":15,"timezone":"UTC"}' |
  bin/paymenter-backups --app /srv/paymenter schedule set --kind database
printf '%s\n' '{"frequency":"weekly","time":"03:00","weekdays":[6]}' |
  bin/paymenter-backups --app /srv/paymenter schedule set --kind full
bin/paymenter-backups --app /srv/paymenter schedule show
bin/paymenter-backups --app /srv/paymenter schedule disable --kind full
bin/paymenter-backups --app /srv/paymenter schedule disable
```

Without `--kind`, `set` and `enable` pick the only schedule that is on, or refuse with
`schedule-kind-required`; they never turn both on. Enabling a schedule that is off
uses daily for full and hourly for database. How slots, catch-up and DST work:
[scheduling](SCHEDULING.md#schedules).

Refresh the billing guard from a terminal before the scheduler has ticked:

```sh
php /srv/paymenter/artisan backups:guard
```

## Recovery keys

After `init`, `encryption-key generate` creates a pending random key, or pipe
`{"passphrase":"…"}` from your secret manager into `encryption-key import`. Export the
pending key to a new file in an owner-private folder outside the app and every web
root, save it off this server, confirm it, then test the destination:

```sh
bin/paymenter-backups --app /srv/paymenter encryption-key generate
bin/paymenter-backups --app /srv/paymenter recovery-key export --output /srv/private-export/recovery-key.json
printf '%s\n' '{"fingerprint":"FULL-FINGERPRINT-FROM-GENERATE"}' |
  bin/paymenter-backups --app /srv/paymenter encryption-key acknowledge
bin/paymenter-backups --app /srv/paymenter destination-test
```

Confirming takes the exact full pending fingerprint. While a new key is pending, the
active key stays in use. `--fingerprint` exports an older key. Import accepts an
exported record and keeps its fingerprint. `discard-pending` removes only the pending
key. Run `credentials-rewrap` before you remove a previous APP_KEY: it keeps every key
and the S3 credentials. Repeat `destination-test` after changing the destination,
turning on encryption or activating a new key. Restoring with a key:
[recovery](RECOVERY.md).
