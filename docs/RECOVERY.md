# Restore and recovery

- [Restore a backup](#restore-a-backup): get the shop back, on this server or a new one.
- [Recovery keys](#recovery-keys-and-encrypted-s3-copies) and [stopped backups](#recover-a-stopped-backup).

Keep these outside the server, because this page can't help without them: the link to this
page, the recovery key, and your own login to the S3 provider. The S3 keys saved in
Paymenter are lost with the server. Also note your installation ID (in Help)
and now and then the ID of your newest verified full backup (under its Details). Names in the bucket are a
time in UTC and don't say which backups are full.

A backup holds customer data, `.env` with its passwords and APP_KEY, and the Passport keys.
Backups on the server, downloads and exports aren't encrypted. Keep them private.

## Restore a backup

`restore.py` turns a backup into a **closed copy** in a new folder and its own new, empty database. It
never changes the old shop and doesn't need it. The copy's `.env` has no database, app key or
passwords, so nothing that runs in the copy can charge, renew or email anyone. You open it
yourself, once you have accounted for everything that happened after the backup.

### 1. Get the files

| | Where the backup is |
|---|---|
| The admin area works | **Download** on the backup. Or use the file in the backup folder, as below. |
| The shop is down | The backup folder, by default `/srv/paymenter-backups-private/backups` for a shop in `/srv/paymenter`: `RUN.tar.gz` and `RUN.manifest.json`. |
| The server is lost | Your bucket, under `FOLDER/INSTALLATION-ID/`. Get all three files of one backup: `RUN.tar.gz.gpg`, `RUN.recovery.json.gpg` and `RUN.manifest.json`. |

**To undo an update, restore only the full backup made just before the update.**
Leave out any newer database backup. Account for later orders and payments before reopening.

For other restores, get a **full backup** and any newer database backup. A database backup
has no Paymenter files. Keep each `.manifest.json` beside its backup so the command can
check the whole file. A backup uploaded without encryption is a plain `.tar.gz`.

**Database update unfinished** means Paymenter's files called for a database change that
hadn't run when the backup was made. The backup is still saved. You can make a closed copy
to recover records. Keep it closed until the files and database match. Use the current
restore command and helper below. Older versions can mistake this warning for a damaged backup.

If Backups can’t read the migrations table or the `database/migrations` folder, it tries the
check once more. If the check still fails, the backup fails and the usual failure alert applies.

The command is in the extension, at `extensions/Others/Backups/runtime/restore.py`. Without the
old server, download it with its helper into one folder:

```sh
curl -fL --remote-name-all https://raw.githubusercontent.com/autonomiceng/paymenter-backups/main/extension/Backups/runtime/{restore,verify_recovery}.py
```

The server needs Python 3.10 or newer, the PHP version the shop ran on, GNU tar, the MariaDB
client, and GnuPG for encrypted backups. Use a database server of the same kind and version
or newer.

### 2. Make the copy

1. If this server sets `DB_` values, APP_KEY, or the cache, session or queue driver outside
   `.env`, for PHP-FPM, a service or a container, remove them for the copy. They win over the
   copy's `.env`, even while it's closed.
2. As root, make a folder for the site's user, outside every website. For a user `paymenter`:
   `install -d -o paymenter -g paymenter /srv/paymenter-copy`
3. Create a new, empty database only for this copy, and a user with all rights on that database
   and no other. Every restore needs its own.
4. If a cron job or queue worker already uses the new folder, stop it.
5. As the site's user, run:

```sh
python3 -I restore.py RUN.tar.gz --to /srv/paymenter-copy/app
```

Add `--database NEWER.tar.gz` to take the database from a newer database backup. The command
compares the database updates in the two, and refuses if Paymenter or an extension was updated in
between: old files don't fit a newer database. It says what to use instead. It can't notice an update
that changed no database table, or a new APP_KEY. And files uploaded after the full backup aren't in
the copy, even when the newer database lists them.

Name the `.tar.gz.gpg` file for a backup from S3; the command asks for its recovery key. Add
`--php /path/to/php` if `php` isn't the shop's version.

The command checks every byte first and stops if anything is damaged, incomplete or doesn't
belong together. It refuses a used folder, a folder inside a website, and a database that isn't
empty. If it stops, run it again. Use another new database if the import had begun. Only if it's
killed does a private folder, `.app.restoring`, stay beside the copy until the next run.

At the end it shows the newest order, invoice, completed payment and cancellation in the copy. Check there that
it's the right backup. There is no preview, because a sign-in already queues an email. To see the
pages, make a second copy with its own database for that, and delete it afterwards.

### 3. Make it the shop

The copy starts in Paymenter's own maintenance mode, and only you end it. That holds visitors,
payment notifications, the usual cron job and queue worker, and backups. It doesn't hold a cron
job that calls `app:cron-job`, or a worker started with `--force`, so start neither before step 6.
The command prints these steps with your paths.

1. **Stop the old shop everywhere:** its cron job, its queue worker and its website
   (`php artisan down`).
2. **Give the copy its settings.** First check again for settings outside `.env`: if PHP-FPM, a
   service or a container sets `DB_` values, APP_KEY, or the cache, session or queue driver,
   remove them for the copy. They win over its `.env`. Then
   `mv /srv/paymenter-copy/app.env /srv/paymenter-copy/app/.env`. Only the site's user can read
   this file, so PHP must run as that user.
3. **Point the shop's web address** at `/srv/paymenter-copy/app/public`.
4. **Sign in with the private link** the command printed. It gets only you past maintenance
   mode. In Backups, Settings, the data folder must be
   `/srv/paymenter-copy/app-backups-private`. Once Backups is set up, it's inside Advanced. If
   it's another folder, the web server still gives the shop its old database: stop.
5. **[Account for what came later](#account-for-what-came-later).**
6. **End maintenance mode:** `php artisan up` in the new folder. Then start one cron job and one
   queue worker there, as in
   [Paymenter's installation guide](https://paymenter.org/docs/installation/install). Write both new. The
   old lines and services run the old shop, or load its settings. The Backups page later suggests
   lines with its [lock files](INSTALL.md#scheduler-and-job-locks).
7. **Check** in the admin area that the cron job ran. Then set up Backups again: its schedules
   and S3 uploads are off and it has a new data folder and installation ID. For encrypted
   uploads, create a new recovery key and save it. Keep the old one for the old backups.

### Account for what came later

**Keep the shop closed, with no cron job or queue worker, until you have accounted for every order,
payment, refund, cancellation and renewal since shortly before the copy ends. Compare each with the
copy first, and add only what is missing. If you can't, leave it closed and ask for help.**

The copy doesn't know what happened after it ends. Once it runs, it can charge a customer again, bill a
service they cancelled, or suspend one they paid for.

If the old shop's database still opens, look there first. Check these too, because it can miss what
happened once the shop broke:

| Compare | Where the truth is |
|---|---|
| Payments and refunds | Your payment provider. In the copy's Invoice Transactions, match the transaction ID, the amount and the status, and check the invoice's balance: one from just before the copy ends may be in it already. Paid at the provider but not Succeeded in the copy isn't accounted for yet. Don't add it a second time: the shop stays closed until that is settled. |
| Domains: registrations, renewals and transfers | Your registrar. If you use paymenter-domains, follow the steps below before recording any payment. |
| Services set up, suspended or ended | The servers they run on |
| Orders, new customers and invoices | The emails the shop sent. Compare the newest invoice number too: the copy counts on from its own, and can give a new invoice a number a customer already has. |
| Cancellations, automatic payment turned off, account credit | No provider knows about these. Look in your emails, including those about tickets. If you have no record, ask the customer before their service is due. |

**If you sell domains with paymenter-domains**

1. **Before recording any payment**, open **Domains > Settings > Registrars**. A payment can
   send the same renewal again and cost you twice. Open **Registrar requests** on every account,
   even paused ones showing **Off**. Choose **Turn off** wherever offered and note those accounts.
   If you can't confirm all will stay off, keep the shop closed and ask your site administrator.
2. Check each registrar's orders and pending transfers from shortly before the copy ends through
   now. Include work already under way. Search by domain in **Domains > Registrar requests**.
   Match the account, request type, status and any new expiry. Leave matches alone. Check every
   unfinished request against the registrar too, even older ones marked **Not sent**. If unsure
   whether one went through or could still complete, keep the shop closed and ask the registrar.
3. Import a completed registration or transfer only if the domain and request are both missing.
   Verify the sale and customer. On the account, choose **Import domains**, then **Import**.
   Choose **Review import**, check expiry and renewal settings, then choose **Import domain**.
   If blocked, ask your site administrator to check import settings and permissions. Import
   reuses a service or creates an order and annual service without buying the domain again.
   The original request, invoice and payment are still missing if the backup lacked them.
4. **Keep the shop closed and requests off** if a completed renewal is missing or a completed
   order still shows as waiting. This also applies to missing or incorrect invoices or payments,
   even after import. **Record nothing on the affected invoice, even if it includes hosting.**
   There's no safe button for this. Ask the Domains maintainer to help settle the records.
5. Check transfers waiting for an auth code. Check pending refunds with your payment provider.
   Even with requests off, the worker can close overdue transfers and issue refunds. Customers
   can still pay some renewal invoices. Keep the shop closed if anything doesn't match.
6. Before starting the worker, have your site administrator set up shared cache and shared
   sessions for this copy alone. The file settings prevent turning requests back on.
   Have them set the queue retry time to at least 900 seconds.
7. Finish the checks below, including `--next`. Once everything is settled, reopen for hosting
   at [part 3, step 6](#3-make-it-the-shop) with requests off. After the worker runs, recheck
   **Registrar requests** for each account you noted, one at a time. Confirm that every request
   that could go out is still needed and was never sent. Only then choose **Turn on**.
   If refused, review **System checks** on that account with your site administrator.

**Adding what is missing can bill or email someone too.** In Paymenter, a new order makes an invoice, and
a payment can renew a service or make an extension send its request, such as a domain registration. So
don't enter anything unless you know what it sets off, and don't press a button that charges, refunds or
registers. The payment provider or registrar can tell you what happened. For how to add it, ask the
extension's maker or the Paymenter community.

Look once more before you open the shop. This only reads the copy. It counts the services due
soon or overdue, the unpaid invoices and the queued tasks. The cron job may act on one or pass it over:

```sh
python3 -I restore.py --next /srv/paymenter-copy/app
```

Emails from your own sign-in and changes are in that list too. A task's name doesn't say which customer
it's for, or whether the old shop already did it. If you can't tell, leave the worker off and ask.
Extensions can keep more work of their own: look at their pages in the admin area.

### What a restore leaves out

- Logs, cache and sessions. Everyone signs in again.
- Uploads and invoice PDFs that changed during the backup. The command lists them.
- Redis. The copy keeps cache, sessions and the queue in files and the database. A worker
  started as `queue:work redis` would still take the old shop's tasks.
- Cron jobs, web server settings and anything else outside Paymenter's folder and database.
- Database routines, events, views and triggers. A backup refuses to run when it sees any.

Restore only backups your own shop made. The command finds damage, not bad intent: a backup is
your site's code, and it runs.

Practise once before you need it: follow parts 1 and 2. Then delete the copy, `app.env`,
`app-backups-private` and the database.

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
S3 uploads are enabled. Use **Show recovery key** or its **Download**,
save it outside this server, then choose **I saved it**. Acknowledgement binds the exact fingerprint shown; a changed key
refuses confirmation. A pending first key cannot authorize uploads. Rotation
prepares a new pending key while the acknowledged active key remains in use;
acknowledgement activates the replacement under the short run lock and retains
the old key as retired. Prepared deliveries keep their original key. Keep every
exported recovery key:
older copies, bucket versions and offline exports still need their original
keys. APP_KEY rewrapping preserves all archive keys and the S3 credentials;
complete it before removing a previous APP_KEY.

The standalone CLI provides `encryption-key generate|import|acknowledge|
discard-pending|status`, `recovery-key export --output /absolute/private/file`
with optional `--fingerprint FULL-FINGERPRINT`, and `credentials-rewrap`.
Passphrases retain their exact UTF-8 bytes, including leading and trailing
spaces. The administrator dialog shows and copies those same bytes; preserve
all whitespace when saving or entering a recovery secret.

**Recovery key missing.** On the server as the site user, use the function in
**Help**, **Command line**. Check `paymenter_backups encryption-key status`
first. An import cannot start while a key awaits confirmation
(`archive-key-pending-exists`). Save that key outside the server and check its
fingerprint. If it is the key you need, confirm it instead of importing it
again. Confirming a pending key makes it active for new uploads. If it was
created by mistake, discard it only after checking that its saved copy is
safe and it is not needed. See [recovery key commands](CLI.md#recovery-keys).

Once no key is pending, run `paymenter_backups encryption-key import < /private/key.json`
with the original JSON file from `recovery-key export`. Keep the original key
for all earlier backups that use it.

For a text download from the page, make a private JSON file outside all web folders
(mode 0600). Set `passphrase` to the exact recovery secret and `fingerprint` to an
object with `scheme`, `salt`, `iterations` (a number) and `value` from the download’s
Fingerprint scheme, Fingerprint salt (hex), Fingerprint iterations and Fingerprint.
Keep the original download and remove the temporary JSON file after import.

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
If the database is down, copy the backup from the backup folder.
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

`restore.py` checks the public descriptor and both encrypted files, accepts a decryption only
with `DECRYPTION_INFO` for AES256 with MDC, `DECRYPTION_OKAY` and a complete end, and then checks
the archive against the decrypted recovery document. GnuPG can write most of a file before it
finds damage, so never use output from a decryption that failed. `verify_recovery.py --help`
shows the same checks for files you decrypt yourself.

### Recovery key mismatch

The server's saved recovery key failed its check. The page cannot show or
export that key. A matching fingerprint identifies the file to try, but it
doesn't prove that the key on the server is intact.

1. Find the **original** recovery file saved outside the server. Compare the
   first 16 characters of its **Fingerprint** line with the value on the
   Backups tab. For a JSON export, use the start of `fingerprint.value`.
   A new key awaiting confirmation can have a different fingerprint.
2. To check an earlier copy, the server owner can [restore a backup](#restore-a-backup)
   encrypted with that key. Use the original recovery secret at the prompt,
   a new folder and a new empty database. Stop after making the closed copy.
   Leave the live shop and its credentials alone.
3. For future uploads, keep all earlier keys. If the active key failed and
   there is no pending key, use **Settings → S3 → Create new key**. Save the
   new key outside the server before confirming it. If a key is pending,
   check it first as described [above](#recovery-keys-and-encrypted-s3-copies).
   Changing keys does not repair earlier copies or uploads already prepared
   with the old key. Import cannot replace an existing key with the same fingerprint.

## Local and S3 copies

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

Fully deleted historical records remain unchanged and do not cause provider
calls.

## Recover a stopped backup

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

If the record of the backup that stopped the site can't be read, put it back from a backup of the server
and run `recover --run RUN-ID --execute`. Without a copy, reopen the site by hand only when you know that
this backup closed it, nothing of the backup still runs and nobody else needs the site closed, such as for
an update or a restore. Otherwise leave it closed. To reopen, run this in the Paymenter folder as the site
user, then [set the record aside](#a-record-that-cant-be-read):

```sh
php artisan up && test ! -e storage/framework/down && rm -f storage/framework/maintenance.php
```

### A record that can't be read

Backups, cleanup and queued tasks wait until this is solved. The Backups page names the record and
shows the command below for it, ready to copy.

1. **A backup's record:** first try to put the file back from a backup of the server, with permissions
   600. Backups then run again, and you are done. Without a copy, go on with step 3.
2. **A task's record:** don't put back an older copy. It could start a task that was cancelled or
   finished since, such as a deletion. A scheduled backup can start again within a minute after step 3.
   If it must not, turn off its schedule first.
3. Run this as the site user, with `runs/ID` for a backup or `requests/ID` for a task:

   ```sh
   python3 -I /path/to/Backups/runtime/cli.py --app /srv/paymenter \
     --private-root /srv/paymenter-backups-private set-aside runs/ID
   ```

4. Do what it prints as `next`. The Backups page hides deleted backups. **Show deleted** above the list
   shows what a deletion already removed.

The command moves the file into `set-aside/` in the data folder. A long name may be shortened.
The file keeps its exact bytes, including any byte order mark that prevented the normal reader
from opening it. The command refuses while a backup task runs, while the site is in maintenance
mode or if the record can be read, and says why.
