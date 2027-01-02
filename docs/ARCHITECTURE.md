# Architecture

The rules every change must keep, and the reasons the code can't show. When backups
run and what each type captures are in [SCHEDULING.md](SCHEDULING.md), the page's
rules in [ADMIN-UI.md](ADMIN-UI.md), settings and their defaults in [CLI.md](CLI.md#settings).

## Shape

- A Python engine owns backups, settings validation, scheduling, checks, storage,
  retention and recovery. The PHP extension supplies the page, a cold configuration
  bridge and the every-minute tick. The ZIP bundles a pinned S3 SDK; Paymenter's own
  Composer files stay unchanged.
- The page writes durable requests and never runs capture, checks, uploads or deletes
  inside PHP-FPM. The tick launches them. Recovery is the CLI plus the tick's guarded
  auto-recovery.
- `status`, `list`, `verify`, `recover` and `overview --offline` work without Laravel
  or the database, so they still work when the site does not.
- Configuration reads use the cold bridge: it loads only Laravel's environment and
  configuration, no service providers, and reads rows through PDO. Writes to native
  rows go through a booted Artisan command and Eloquent, so they are audited.
- Every page action and the download route need native sign-in, CSRF and the
  `admin.extensions.update` permission.

## Secrets

- Secrets enter on JSON stdin or a private pipe, never in command arguments.
- Native setting rows hold no secrets, because Paymenter's native extension editor
  loads every setting row into browser state, including undeclared ones. S3 keys and
  recovery keys live in a private file encrypted with APP_KEY. A setting row names the
  file, `credentials.json` when there is no row. If that file is missing, the only key
  file in the folder is used, so a restored database still finds the keys; with more
  than one, key reads and Saves refuse with `credentials-file-ambiguous`. Key commands
  read the row only after they take `credentials.lock`.
- That file binds the installation UUID, cipher and an APP_KEY fingerprint, and
  accepts native previous keys. A file that can't be read refuses with
  `credentials-unreadable` and is never overwritten.
- APP_KEY protects a credential file that leaks on its own. It does not protect
  against a compromised site user, which can read `.env`.
- Plaintext exports (recovery kits and recovery keys) read the current web folders from
  the native rows every time; a cached policy never authorizes one.
- The installation UUID lives in private state, survives uninstall and scopes every S3
  object. A restored or new host gets a new UUID. Adopt an old one only after its host
  is decommissioned: two installations on one prefix run competing cleanup.

## Private state and files

- Private state lives in one owner-private directory outside the application and
  every web root: directories 0700, files 0600, umask 077.
- One part of the engine turns a run ID into files. It opens the backup folder one
  component at a time without following links, and accepts only regular files owned by
  the site user, mode 0600, with one link, whose manifest names this installation and
  run. Verify, export, upload, download, cleanup and delete all go through it.
- Capture and a recorded `verify` save the archive's identity (device, inode, size,
  change times) and SHA-256 after a full check. Download and cleanup previews reuse
  that check only while the identity and manifest digest still match. When a backup
  type has a local or S3 copy due for removal, cleanup checks its local archives in
  full under the run lock. Otherwise it keeps their last check, so silent damage
  may go unnoticed until the next verification.
- Free space is not a hosting quota. Capture, upload spools and retrievals stop at the
  byte budget and free-space reserve. Reserve checks run at most once a second or per
  64 MiB, and all private history is counted again before anything is published.
- Journals are written atomically and fsynced, and hold no credentials. The run lock
  proves a run is live; PIDs, start times and boot IDs only help diagnosis.
- A queue worker holds `worker.lock` for its whole task, also between steps that take the
  run lock. `set-aside` takes both and the request lock, so it never moves a record that a
  task may still write.

## Download and delete

- The download route accepts only a run ID. The engine opens the archive once, refuses
  with `verification-required` unless it matches the recorded check, and hashes while it
  streams. It holds back the last chunk unless the bytes still match, so a refusal shows
  as an incomplete transfer. PHP never opens archive paths.
- PHP waits 30 seconds for the stream to start and 60 seconds between reads, with no
  limit on the whole transfer, so slow clients finish. On a refusal, timeout or
  disconnect it gives the engine two seconds to record it, then sends SIGTERM and, two
  seconds later, SIGKILL.
- Each download attempt is logged privately with the staff member, run, outcome and
  bytes.
- An S3-only backup is first copied here: the worker verifies it and publishes a local
  copy without overwriting any name. Automatic cleanup leaves that copy for 24 hours.
- Delete needs another fully verified backup of the same type at each location it
  removes from. It keeps one intent per location and resumes after a failure; a backup
  reads deleted only when no copy is left. The manifest goes before the archive.
- Before each local unlink, delete checks the file's full identity again. The check and
  the unlink are not atomic against another process of the same user; the
  owner-private folder is the assumption that covers it.

## Stopped runs

- SIGINT and SIGTERM run a bounded cleanup. Children die with their parent, and their
  process groups must be proven empty.
- Recovery removes only the maintenance files its own run created and that are
  unchanged, `down` first and the bootstrap stub second. Matching bytes never prove
  ownership. An unclear process or ownership state stays closed until an operator
  resolves it and records that with `recover acknowledge`.
- The tick recovers by itself only when the run lock is free, no recorded process group
  is left and every marker matches. Anything else, including a site where Laravel or
  the database can't start, is manual recovery. The tick is not a watchdog.
- After capture the site and the job locks are released first; compression, checks and
  upload follow. Only fully checked, fsynced archives are published. Failed journals
  stay as evidence; their temporary payloads are removed.
- `restore.py` and `verify_recovery.py` check a backup by their own rules and import nothing
  from the engine. A change to what capture writes must change them too, and keep the archives
  in `tests/fixtures/archives` readable. Add one there for each new manifest shape.

## S3

- The SDK runs isolated, with verified TLS, bounded retries and timeouts, and
  multipart. Request and response checksums are `when_required`, which S3-compatible
  providers accept. Only a streamed whole-object SHA-256 proves bytes, never a
  multipart ETag.
- Each upload records endpoint, region, bucket, prefix and addressing style before the
  first byte. A changed destination never rebinds an existing copy, and a copy without
  a recorded destination can't authorize deleting anything.
- Only a full check (read, decrypt, compare) proves an S3 copy, and any failure ends
  the proof, including a missing key. A size check that finds the copy missing or
  changed is a failure too; a check that gets no answer changes nothing.
- `lastmanifest.json` only helps find the newest backup. It is never moved back to an
  older run and never proves a copy.
- With S3 only, local files are removed after the upload's full proof, under the run
  lock, with an intent written first.

## Cleanup

- One rule, `artifacts.recoverable`, says whether the copy at one place can bring the shop
  back: its manifest is valid and names the recorded type, no update was unfinished, and
  nothing has begun to remove it. The overview, the overdue alert, schedule coverage and
  manual deletion ask it about each place before their own proof there. A count needs the
  last saved check. A deletion checks the copy again.
- An unfinished Delete rules out both copies of that backup, because the page offers
  neither Get from S3 nor Restore steps until the Delete ends. A stopped cleanup rules out only the copy it was removing.
- A manifest without the update marker counts. Most are from before the check or passed it,
  but older versions didn't always record a failed check. Any value but `true` makes the
  manifest invalid, for the engine and for `restore.py`.
- Cleanup groups backups by the type their manifest records. An unknown or mismatched
  type is never deleted and never counts as a survivor.
- This server keeps the newest verified N of each type, N being the local count. S3
  policies per type: `local-count` (the default) keeps the same N, `count` its own N,
  `age` every copy younger than its days (from creation, in UTC), which can leave fewer
  than N, and `keep-all` every copy.
- Cleanup applies these limits separately to backups marked **Database update unfinished**.
  Manual deletion needs another fully verified, unmarked backup of that type at that
  location. The newest S3 copy of each type is always kept.
- Cleanup runs after a successful capture or upload while automatic cleanup is on, or
  on request. It never changes bucket rules or policy and does not delete at an exact
  time. Bucket lifecycle rules can remove copies on their own.
- Cleanup hashes each excess local archive under the run lock, leaving the queue
  open. It then takes the request lock, keeps the source of any active upload
  and checks file identities again before removing the other copies.
- A copy that fails its check is listed as damaged and kept for an operator; other
  cleanup goes on.
- When only the local budget blocks a capture, automatic local cleanup runs once before
  the capture tries again.

## History

- Completed, satisfied, cancelled, expired and skipped requests move to history,
  along with fully deleted runs. These records are deleted 13
  calendar months after they finished (UTC). An entry of a backup that still has a
  copy or open work stays. This never deletes a backup.
- Failed requests stay in the active folder for the health check. Unfinished or
  unclear records stay active too. The newest passing storage test stays active
  until a newer test passes.
- Moves are crash-safe: a permanent receipt is fsynced before the rename, and request
  creation checks it, so a moved request is never created again.

## Encryption

- The S3 format is `openpgp-symmetric-aes256-seipd-v1`: GnuPG symmetric AES256 with
  MDC, salted iterated S2K (mode 3, SHA256, count 65011712), no compression.
  `runtime/restore.py` decrypts it without the old server; see [RECOVERY.md](RECOVERY.md).
- GnuPG runs with its own private home and gets secrets over pipes. It never touches
  personal GnuPG state and stops only the agent it started.
- Decryption succeeds only with exit 0, `DECRYPTION_INFO` for AES256 with MDC,
  `DECRYPTION_OKAY` and a finished decryption. Plaintext written before that is
  untrusted.
- An encrypted backup is three objects: the archive ciphertext, an encrypted recovery
  document that binds the original manifest to that ciphertext, and a public
  descriptor. They are uploaded in that order and deleted in reverse.
- An upload first encrypts into frozen private spools and checks a decryption round
  trip; retries reuse those bytes. Missing or changed spools refuse rather than
  encrypting a committed upload again. Automatic retries never move to another
  destination.
- Encrypting or decrypting has its own deadline: five minutes plus one second per
  256 KiB, at most 24 hours.
- Encryption never falls back to plaintext. A plaintext upload needs its own
  acknowledgement.

## Recovery keys

- A generated key is 32 random bytes as 64 lowercase hex characters. A passphrase keeps
  its exact UTF-8 and needs at least 20 characters, at most 1024 bytes and no control
  characters.
- Fingerprints are PBKDF2-HMAC-SHA256 with 600,000 iterations and a random salt; an
  imported key keeps its salt.
- A new key waits as pending, is shown or exported, is confirmed by its full
  fingerprint, then activates. Retired keys are kept, since old copies still need them.
  A copy whose key is missing is kept.
- A key never enters page state, journals, requests, notifications or ordinary CLI
  output. Its download is a five-minute signed link that checks the same permission and
  records an audit entry first.
- Key operations need neither billing settings nor capture readiness, so a broken
  setting can't block exporting the key.

## Storage test

The newest finished test of the current destination decides readiness, so a later
failure ends an earlier pass. A test counts only for the destination, format and active
key it used: turning on encryption or activating a new key needs a new test.

## Keeping Paymenter upgradable

Paymenter must take new upstream releases without an extension release. Ship an extension release only when an upgrade
actually breaks something.

- **Public surfaces only.** Use the extension base classes and their hooks, service providers, our own routes and tables,
  Eloquent model events and observers, Filament registration, Paymenter events, jobs, config, and the documented theme
  mechanism.
- **Never intercept Paymenter globally.** Do not rebind or subclass Paymenter services in the container, remap native
  routes, add global Livewire, middleware or request hooks (including `TrimStrings::skipWhen` or `TrimStrings::except`),
  replace database resolvers or query builders, monkeypatch, or edit core or vendor files.
- **Never gate on the Paymenter version.** No supported-version list at runtime, and no refusal, pause or banner just
  because the version changed. Disable behavior only on evidence that it is broken.
- **Guard invariants at the write.** A scoped observer refuses only the specific invalid change, logs it, and tells
  staff. Native renewals and saves continue for everything else.
- **Check required hooks, not versions.** If a feature depends on a Paymenter class, event or listener, verify it at
  boot. If one is missing, pause only that feature and show staff exactly what is missing.
- **Pin remaining internals in tests.** Where a guarantee still depends on Paymenter internals (template overrides, a
  core base class, native write paths), extend the sha256 upgrade tripwire. It runs only in tests and CI, names the
  changed files and the code that depends on them, and is never regenerated automatically. Update a hash only in the
  same reviewed change that re-checks or fixes the dependent code.
- **Qualify releases in CI.** New Paymenter releases run the full suites, the tripwire and the override-template diff.
  A green run needs no extension release.
- **Exceptions are architecture decisions.** A change that cannot follow these rules states why in its pull request and
  adds a tripwire before merge.

Known dependency on internals: historical recovery reads and removes Laravel's maintenance-mode files. Keep it covered
by the upgrade tripwire and the release-qualification run.
