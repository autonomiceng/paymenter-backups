# Recovery and restore

These archives contain private customer data, `.env` with DB credentials and
APP_KEY, and Passport signing keys. Keep artifacts owner-private. Local archives,
admin downloads and ordinary recovery exports remain plaintext. New encrypted S3
copies protect both the archive and the full recovery manifest; their public
descriptor exposes transport metadata only. S3 credential
files live outside the app and are excluded from every archive and recovery kit.
APP_KEY encryption protects a separately leaked credential file; a compromised
application UID can read APP_KEY and has access to the credentials.

## Recovery keys and encrypted S3 copies

Encryption uses the fixed `openpgp-symmetric-aes256-seipd-v1` format: binary
GnuPG AES256, salted iterated SHA256 S2K (mode 3, count 65011712), no additional
compression, and SEIPD v1/MDC. APP_KEY wraps the local credential file; it is
independent of the archive recovery secret. Neither APP_KEY nor S3 credentials
can replace a lost recovery secret.

Generate a recovery key (32 random bytes encoded as 64 lowercase hexadecimal
characters) or import an exact passphrase of at least 20 characters and at most
1024 UTF-8 bytes, without control characters. No trimming or normalization is
performed. On the Backups page, Save creates the first pending key when encrypted
S3 uploads are enabled. Use **Show recovery key** or **Download recovery key**,
save it outside this server, then confirm **I saved this recovery key outside
this server**. Acknowledgement binds the exact fingerprint shown; a changed key
refuses confirmation. A pending first key cannot authorize uploads. Rotation
prepares a new pending key while the acknowledged active key remains in use;
acknowledgement activates the replacement under the short run lock and retains
the old key as retired. Prepared deliveries keep their original key. Keep every
exported recovery key:
older copies, bucket versions and offline exports still need their original
keys. APP_KEY rewrapping preserves all archive keys and the S3 credentials and
drops a site password saved by an earlier version; complete it before removing a
previous APP_KEY.

The standalone CLI provides `encryption-key generate|import|acknowledge|
discard-pending|status`, `recovery-key export --output /absolute/private/file`
with optional `--fingerprint FULL-FINGERPRINT`, and `credentials-rewrap`.
Passphrases retain their exact UTF-8 bytes, including leading and trailing
spaces. The administrator dialog shows and copies those same bytes; preserve
all whitespace when saving or entering a recovery secret.
**Recovery key missing.** Ask your server administrator to import the original
key and fingerprint using `encryption-key import`. This restores **Get from S3**.
Import reads JSON stdin containing `passphrase` and optional exported
`fingerprint` parameters; acknowledgement reads JSON stdin containing the full
`fingerprint`. Importing an exported identity preserves its scheme, salt,
iteration count and value. These operations require an initialized private
root and preserve the installation, privacy and credential-store checks without
requiring billing settings. Recovery-key export writes a new owner-private file
and refuses overwrite. The admin download uses a five-minute signed link, checks
extension-edit permission and records secret-free audit evidence before release;
the attachment uses no-store and no-referrer headers.
Both `export` and `recovery-key export` need the live Paymenter database.
If the database is down, follow [step 2 under Full restore](#full-restore-into-an-isolated-new-hostpath) in RECOVERY.md.
Both commands check current native document
roots through the cold PHP/PDO bridge and refuse if those boundaries cannot be
read or validated, even when a cached private policy exists. They need no dump
program, billing admission or other capture readiness; the privacy read does
not open credentials. Ordinary CLI JSON returns only public metadata. Do not feed secret-bearing JSON
through shell command arguments or save it in command history.

Each encrypted copy consists of exactly three objects in its recorded provider
scope:

```text
PREFIX/INSTALLATION/RUN.tar.gz.gpg
PREFIX/INSTALLATION/RUN.recovery.json.gpg
PREFIX/INSTALLATION/RUN.manifest.json
```

The final object is a small public commit descriptor, published last and removed
first. The decrypted recovery document binds the full original manifest to the
archive ciphertext name, size, SHA256, installation, run, key fingerprint and
provider scope. The public descriptor and latest pointer alone prove neither
authenticity nor freshness. Recognized old copies remain `plaintext-v1`; their
format does not change when current settings change. Unknown formats refuse.
Missing retired keys preserve the affected copy and never imply that S3 objects
are missing. Encryption failures never fall back to plaintext uploads.

## Encrypted recovery on a fresh machine

This procedure needs only the three downloaded objects, the separately saved
recovery-key attachment, GnuPG, Python 3.10+ and the standalone
`Backups/runtime/verify_recovery.py` from the extension ZIP. It needs no running
Paymenter, original private root, APP_KEY, installation adoption or S3 SDK.
Use your provider's ordinary download tools to obtain all three objects.

Create scratch storage outside every served directory and keep the recovery
secret in your password manager, separate from the downloaded ciphertext:

```sh
umask 077
mkdir restore-private
cd restore-private
mkdir gpg-home
```

Copy the three objects and verifier here. First check bounded descriptor schema,
exact object names and ciphertext sizes/hashes. This transport check treats the
descriptor as untrusted:

```sh
python3 -I verify_recovery.py \
  --descriptor RUN.manifest.json \
  --archive-ciphertext RUN.tar.gz.gpg \
  --recovery-ciphertext RUN.recovery.json.gpg
```

Enter the separately saved secret at GnuPG's prompt. Never put it in a command
argument or environment variable. Decrypt to partial files, checking each
command's successful exit before renaming:

```sh
gpg --no-options --homedir "$PWD/gpg-home" --rfc4880 \
  --no-symkey-cache --pinentry-mode loopback --status-fd 3 \
  --output recovery.json.partial --decrypt RUN.recovery.json.gpg \
  3>recovery.status && mv -n recovery.json.partial recovery.json

gpg --no-options --homedir "$PWD/gpg-home" --rfc4880 \
  --no-symkey-cache --pinentry-mode loopback --status-fd 3 \
  --output backup.tar.gz.partial --decrypt RUN.tar.gz.gpg \
  3>archive.status && mv -n backup.tar.gz.partial backup.tar.gz
```

Require `DECRYPTION_INFO 2 9 0` (or the GnuPG version's equivalent omission of
the zero AEAD field), `DECRYPTION_OKAY` and completed decryption in both status
files, with no integrity/decryption failure. Reject AEAD, missing MDC or other
algorithms. Never use `--ignore-mdc-error`. GnuPG can emit most plaintext before
detecting a damaged final MDC: do not extract partial output or pipe decryption
directly into tar. Delete failed partial outputs before retrying.

After the recovery-document command succeeds, you can check its bindings before
decrypting the larger archive by adding `--recovery recovery.json` to the
transport-check command. This checks the recorded installation, run, key and
provider scope against the descriptor and archive ciphertext.

Then cross-check the decrypted recovery bindings and fully verify the plaintext
archive SHA256/size, gzip trailer, tar layout, embedded manifest and every
payload hash:

```sh
python3 -I verify_recovery.py \
  --descriptor RUN.manifest.json \
  --archive-ciphertext RUN.tar.gz.gpg \
  --recovery-ciphertext RUN.recovery.json.gpg \
  --recovery recovery.json --archive backup.tar.gz
```

The verifier checks content; successful GnuPG completion and the pinned-profile
status checks establish the preceding decryption proof. Proceed with the
isolated restore steps below only after both succeed. Preserve the original
APP_KEY and Passport keys within a full archive, disable copied schedules, and
assign the restored installation a new UUID. A database-only artifact supplies
SQL, not application files. Remove private scratch plaintext when finished;
terminate only the scratch home's agent if cleanup is needed:
`gpgconf --homedir "$PWD/gpg-home" --kill gpg-agent`.

Each backup tracks its local and S3 copies independently. Expiring a local copy
does not expire its S3 copy. Use **Get from S3** on the page, or `retrieve ID
--execute` from the CLI, to verify and restore a local copy before downloading.
New retrievals use the current **Backup folder**, even if the old mount
point still exists. An interrupted transfer starts again in its original folder.
Retrieval respects disk limits and protects the resulting local copy from
automatic retention for 24 hours. It never overwrites an existing archive or
manifest. Verification and retrieval require the recorded S3 destination and
working keys. A changed endpoint, region, bucket, prefix or addressing style
preserves the old copy and refuses operations in the new location.

Local-only deletion can leave S3 intact. S3-only deletion can leave the local
Download intact, including after an interruption. Whole-run deletion is recorded
only after all known copies are removed. Each affected location must retain
another fully verified backup. Cleanup reports damaged, missing and out-of-scope
copies rather than treating them as deleted or blocking unrelated retention.

For legacy unbound remote records, an explicit delivery retry with a surviving
verified local archive can establish the current destination. A missing local
manifest can be reconstructed from a recorded legacy deletion intent only after
full archive verification. If neither a safe local source nor a known provider
location survives, preserve the journal and resolve the remote location with
the operator. The extension cannot infer it safely. Fully deleted historical
records remain unchanged and do not cause provider calls.
Legacy unfinished multipart uploads without a provider binding also remain
untouched. Resolve those uploads through their original provider or an
AbortIncompleteMultipartUpload rule. The extension cannot safely abort them
by assuming the current endpoint owns them.

The engine records capture, service recovery, local completion and remote
delivery independently. A delivery error does not imply the site is down.
Use the independent CLI first:

```sh
python3 -I /path/to/Backups/runtime/cli.py --app /srv/paymenter \
  --private-root /srv/paymenter-backups-private status
python3 -I /path/to/Backups/runtime/cli.py --app /srv/paymenter \
  --private-root /srv/paymenter-backups-private recover
python3 -I /path/to/Backups/runtime/cli.py --app /srv/paymenter \
  --private-root /srv/paymenter-backups-private recover --execute
```

If another backup's record can't be read, add `--run RUN-ID` to recover one run by
itself. The schedule's log line names the unreadable record.

Recovery takes the same private run lock as capture and never relies on PID
alone. It checks recorded boot ID, process group emptiness and every maintenance
file's exact device, inode, size, mtime, ctime and SHA256. It removes only this
run's unchanged markers, down first and early-bootstrap stub second. Historical maintenance captures used this path at normal completion. New full
captures keep the site online and require no marker cleanup. Pre-existing markers remain. Matching
bytes on a new inode, an operator rewrite, uncertain process state or a missing
ownership record refuses reopening. There remains a small check/unlink race;
owner-private cooperative administration is a required assumption.

SIGINT/SIGTERM invokes bounded cleanup; Linux subprocesses have parent-death
SIGKILL with a parent recheck. A host SIGKILL can leave descendants or uncertain
ownership; recovery stays closed until verified. The native minute tick attempts
only guarded auto-recovery and skips capture while maintenance persists. It is
not an always-on watchdog; hosting/cron/app failures need an operator.

If recovery refuses, inspect the safe journal and actual processes locally.
Keep private recovery logs outside public documentation. Resolve the site
state deliberately; do not unlink files solely on matching bytes or blindly run
`artisan up`. Once the operator has resolved an uncertain checkpoint:

```sh
python3 -I /path/to/Backups/runtime/cli.py --app /srv/paymenter \
  --private-root /srv/paymenter-backups-private recover acknowledge --run RUN-ID
```

Acknowledgement records operator UID/time, touches no app files and unblocks
future admission for that journal. It does not claim artifact completion.
Failed payloads and journals remain for investigation and quota accounting.

## Full restore into an isolated new host/path

1. Isolate the destination before importing data or booting the application.
   Block outbound network access, capture or disable mail, omit scheduler
   entries, stop queue workers and prevent webhook delivery independently.
   Keep these controls in place throughout the drill.
   Preserve the destination's pre-restore files and DB. Do not overwrite the
   only working copy. Confirm this is a full-quiesced artifact; database-online
   artifacts contain only SQL and cannot supply an atomic app/files restore.
2. Verify a local backup and show its manifest.
   Find the backup ID under More actions → Details. If the site is down,
   use `overview --offline` to find the ID.
   If the database is down, copy `RUN-ID.tar.gz` and `RUN-ID.manifest.json`
   from the backup folder to private storage. With the original private
   state, run `verify RUN-ID --show` offline. Keep that output with any browser
   download as well. For a recovery kit, independently validate the archive
   SHA256 and size from manifest.json.
   The manifest inside the archive lacks the outer archive checksum.
   An archive downloaded from the admin page arrives only when its streamed
   bytes matched the recorded SHA-256; an interrupted download is incomplete
   and must not be used. Check its size and SHA-256 against the backup's
   manifest before restoring.
   Verification reads all gzip bytes including CRC/trailer and every payload
   hash. For a recognized plaintext remote copy fetch its full manifest and
   archive; for an encrypted copy complete the fresh-machine decryption and
   verifier procedure above first. Do not use ETag as SHA256.
3. Extract outer tar.gz into a private scratch directory. It contains
   `database.sql`, `app.tar` for full mode, and embedded `manifest.json`. Extract
   app.tar into a new application path with GNU tar ACL/xattr/numeric-owner
   support. Preserve symlinks, `.env`, APP_KEY, Passport keys, native storage,
   extensions and the complete upstream release. Set ownership to the new
   application UID; never serve raw outer extraction directories over HTTP.
   New online full backups omit the contents of `storage/logs`,
   `storage/framework/cache`, `storage/framework/sessions`,
   `storage/framework/views` and `storage/debugbar`, as listed in the manifest.
   Empty writable directories (also `storage/framework/cache/data`) are already
   in app.tar. Laravel rebuilds runtime data; users sign in again. Durable files
   under `storage/app`, keys, configuration and extension code remain included.
   Included uploads and invoice PDFs are copied live. Directory changes from
   new uploads do not discard the backup. A file change or removal gets one
   extra app-copy pass without another SQL dump. Check manifest `unstable_paths`:
   these files were still changing or disappearing in the last pass, so their
   copies may be incomplete or absent. New uploads may also be absent. Regenerate
   invoice PDFs from the restored database and recover needed attachments from
   another copy. Code, configuration, keys, extensions and tar read errors remain
   strict; this allowance only covers exact change/removal warnings under
   `storage/app`.
4. Create an isolated database and import database.sql using a matching MariaDB
   client. Recent MariaDB sandbox-mode comment lines can fail with older MariaDB
   or MySQL clients. This engine refuses visible routines, events, views,
   triggers and non-InnoDB tables. Visible-zero under limited current-user
   grants does not establish that hidden objects do not exist. Routines/events
   are not exported. Definer migration is outside this supported restore.
   Native database TLS configuration is presently unsupported and refuses
   capture explicitly; use a supported host/socket fixture for this restore
   drill, and configure any restored host TLS deliberately.
5. Before first boot, record invoice balances, provider references, job rows,
   mail counts and each installed extension's pending work. Use the deployment
   runbook to identify the records. Keep the restored APP_KEY for encrypted
   settings and user MFA values, and retain Passport keys. Set the isolated
   database, APP_URL and local mail, queue and cache endpoints. Use only TEST
   provider identities and detach the copied webhook identity. Update the
   native global `app_url`, which overrides the environment value.
6. Prepare the document-root symlink to app/public and the PHP runtime.
   Separately record the original values of every
   setting you change below. Keep this record apart from the step 5 checks.
   Set `full_schedule` and `database_schedule` to `off`, `keep_local` to true
   and `upload_s3` to false. A backup of a site with Backups 0.3 has no such
   settings: set `enabled` to false and `destination` to `local` instead.
   Point `private_root` and `local_path` at
   new private directories outside web roots. Correct any copied lock path
   overrides. The archive excludes host configuration, cron, Redis, remote
   object storage and provider state.
   Before starting the site, list absolute links from the restored app folder
   with `find . -type l -lname '/*' -printf '%p -> %l\n'`. Replace links to the
   old location with links to their restored targets. For Laravel's
   `public/storage`, remove the old symlink, run `php artisan config:clear`
   to drop the configuration cache copied from the old host, then run
   `php artisan storage:link` in the isolated app.
7. Boot in isolation, clear application, configuration and route caches, and
   check database contents, decryption, key loading, pending migrations and
   native login. Run the Backups CLI `init` for a new installation UUID.
   Sharing the old UUID would share the retention prefix. Adopt the old
   identity only after fully decommissioning its former installation.
8. Leave the restored database in place. Do not move, delete or edit queued
   jobs or any extension's work records. Paymenter and its extensions can keep
   pending work outside the job queue, such as payment attempts, renewals,
   refunds, notices and registrar requests, and a scheduler or worker can act
   on those records even while the related feature is turned off. The backup
   cannot tell whether a provider already completed an action, and a restored
   record of a pending send never authorizes a resend.
9. Confirm that both schedules are off and backups will stay local.
   Complete launcher discovery and confirm no jobs or schema
   changes can run. Only then set `no_concurrent_ddl_acknowledged=true`.
   Run `run --execute --mode database-online` and `verify RUN-ID` locally.
   The default full capture requires a discoverable scheduler. Keep the
   scheduler absent during this check. Compare the recorded values from
   step 5. Any unexpected change or send fails the drill.
   The drill ends here. Keep the test host isolated.

Returning a restored installation to service

1. Keep workers, the scheduler and provider traffic stopped. Record the
   provider outcome for each pending action from step 5. Use the owning
   application's recovery procedure to reconcile completed actions and verify
   they cannot run again. If an outcome is unknown or a replay cannot be
   prevented, keep jobs stopped and stop here.
2. Hand off, keeping workers and the scheduler stopped until the end of this
   step:
   - Restore production identities and settings, including the cache
     endpoint, keeping the restored, reconciled database as the production
     database connection. Leave production routing pointed away for now.
   - Clear cached configuration (`php artisan config:clear`, or rebuild it
     with `config:cache`) and restart PHP-FPM, so every process reads the
     production settings, not the drill's.
   - Put the site in maintenance mode (`php artisan down`), so the marker
     lands in the production maintenance store, then restore production
     routing.
   - Ask the server the app actually reaches which one it is, whatever mix of
     `DB_URL`, socket and host settings is in place:
     `php artisan tinker --execute="dump(DB::selectOne('select @@hostname h, @@port p, @@socket s, database() d'))"`.
     The values must be the restored instance's, not the original's.
   - Only then leave maintenance mode (`php artisan up`) and confirm a
     normal page loads. While maintenance persists the scheduler
     dispatches no Backups work, so step 3 cannot complete.
   - Allow provider traffic and start the workers and the scheduler.
3. Commission Backups as in
   [installation readiness](INSTALL.md#installation-readiness-and-installer-handoff),
   using the settings recorded in step 6. An encrypted S3 installation first
   imports and acknowledges its
   [recovery key](#recovery-keys-and-encrypted-s3-copies).

Resuming restored work or live billing was not proved.

Full mode preserves safe pre-existing maintenance files in the archive; restore
may therefore remain in maintenance intentionally. New full captures keep the site online and create no maintenance markers.
Historical full runs excluded only their newly created markers and declared those paths. No automatic restore
command mutates a destination app or database. The documented restore drill
and CI fixture use disposable applications; real hosts and S3 providers
remain deployment work.
