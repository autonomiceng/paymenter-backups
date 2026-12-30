# Administrator interface

What the Backups page must say and must never do. The engine rules it relies on are in
[ARCHITECTURE.md](ARCHITECTURE.md).

## Downloads hold secrets

Download is for staff with the `admin.extensions.update` permission. It saves a
plain, unencrypted `.tar.gz`. A full backup includes `.env`, with APP_KEY and
database credentials, plus Passport keys and customer data. S3 encryption applies
only to S3 copies when **Encrypt uploads** is on; it does not encrypt staff
downloads, including copies retrieved from S3.

Save downloads in a private folder outside web roots. Encrypt them before keeping
or sharing them, store that key or passphrase separately, and remove temporary
plain copies after use. Never attach them to tickets or commit them to a repository.

## People and jobs

| Person | First question | Page answer |
| --- | --- | --- |
| First-time administrator | How do I set this up? | "Not set up" and one button to Settings. After the first save, Needs attention names each blocker with its next step or the relevant server instructions. Never a count. |
| Returning administrator | Do we have a good recent backup, and where? | One status under the title, then the newest verified backup of each type on this server and in S3, with its age and the next run. |
| Administrator on a bad day | How do I get it back? | **Restore steps** follows [RECOVERY.md](RECOVERY.md) with this shop's paths filled in. A backup marked **Database update unfinished** offers **Inspect backup** instead, with steps to make a private copy only. A database backup is paired only with a full backup that has the same updates. |
| Administrator cleaning up | Can I remove this one safely? | A Delete dialog that says what each choice leaves behind and refuses when it would remove the last verified backup. |
| Administrator losing the server | Can I still restore from S3? | A recovery key dialog that shows, downloads and confirms the key before encrypted uploads start. |

## Layout

One page with three native tabs: Backups, Settings and Help. **Create backup** is the
only header action. Backups starts with the newest verified copies or why they cannot be shown.
Next come any problems, then history, Storage and Server checks. Server instructions
stay folded under a heading that names who can carry them out. Settings is one form with
one Save: Schedule, This server, S3, How many to keep and Advanced. Help starts with what
to keep outside this server and how to restore; the rest is closed until someone needs it.

A backup marked **Database update unfinished** stays in History for inspection. It
does not replace the newest verified copy on this server or in S3, clear an overdue
warning or count as the backup left after a manual deletion.

The status under the title never claims more than the engine has proven. It says "Backed
up" only when every scheduled type has a verified backup and an S3 copy, neither is overdue,
and nothing needs attention. When settings are unreadable or the S3 test failed, copies there
show "Unchecked" above the date. When the engine can't start, the page says so and names the
folder that holds the backup files instead of showing an empty list.

A failed backup shows its cause under the title unless a setup problem already covers it. History still finds the cause in a search. If settings cannot be read,
readable copies and history stay available without guessing the schedule or storage policy.

Server advice identifies the affected job, file or setting. If the launcher is unknown,
say so. Link to [the job guide](INSTALL.md#scheduler-and-job-locks) once per section.
Keep the preview visible only when the instructions are closed.

Keep Upload to S3 available for failed uploads with a ready local copy. Only
delivery can check which files already reached S3 and which it still needs.
A later passing storage test clears generic connection advice and keeps the
specific reason for the last failed upload.

Needs attention shows each cause once, with its fix, broken things first. Actions shown
there take the place of the same actions under Storage or the schedule. It uses the
engine's readiness items and never rebuilds policy. Waiting states (the billing window, a
busy job lock, another task) and missing S3 key or encryption setup never block a backup
on this server; uploads wait instead. Server checks stay closed while everything passes.

Create backup opens on a type that can run when possible. Both types can be selected.
The choice shows either the contents, destination, start time and any copies cleanup may
delete, or one warning with the reason and a link to setup. A blocked type has no submit
button. Submission checks readiness again.

A row offers Restore steps or Inspect backup and at most one button for what the backup needs now: Get from
S3, Upload to S3 or Verify. Everything else, Download included, is in its menu.

Dates use the viewer's time zone with the zone written, or UTC without JavaScript. On a
phone each backup is one block with its buttons under it, and nothing scrolls sideways.

The page uses Paymenter's admin theme and native Filament components, and loads no
fonts, CDN assets or JavaScript frameworks. An optional shared admin skin may style its
sheet and row classes; without it the page stays plain Filament.

## Words

Write for a hosting administrator who knows backups but not this engine. Use the
industry words: cron job, maintenance mode, access key ID, secret access key, endpoint,
path-style address, folder in bucket, recovery key. Fixed action names: Restore steps, Inspect backup,
Upload to S3, Get from S3, Run cleanup, Verify, Create backup.

Each sentence does one job. Never repeat an explanation in a description, helper and
status line. Don't describe the interface ("click X to Y"). Errors say what happened and
what to do, and never apologise. A failed backup's Details separate the two: "What went
wrong" and "What to do". Name what the person sees ("the site stays online"),
not internals. Details may show a safe error code labelled "Error code"; stderr and JSON
never appear. The only private paths shown are the data folder, a record there that can't be read, the
backup folder and, in Restore steps or Inspect backup, the backup file itself. An empty path setting names what is in use in the text
under it; a gray placeholder reads as a saved value. Keep every page word in the
extension's message classes.

"Starts within a minute" appears only while the cron job checked in within five minutes
and no other task is active. Otherwise the page says when the cron job last ran.

## Colors

Plain Filament keeps its semantic colors; the optional skin maps each history status to
a tone, and unknown words keep the native look. Color never carries meaning alone.

| Meaning | Filament color | Used for |
| --- | --- | --- |
| Verified, done, ready | success | Verified backups, completed tasks, ready types, detected items that pass |
| Waiting, in progress, advisory | info | Queued and running tasks, waiting types, advisory items |
| Needs a person | warning | What blocks a backup, retries, verification needed |
| Broken | danger | Failed backups and tasks, damaged archives, interrupted full backups |
| Historical, off, unknown | gray | Deleted backups, cancelled tasks, types without a schedule |

## Rules

1. **No heavy work in PHP-FPM.** The page writes durable requests; the tick runs
   capture, checks, uploads, retrievals, cleanup and deletes.
2. **Only the overview.** The page reads the engine's whitelisted `overview`. It never
   gets manifest paths, raw crontab lines, process identities, request
   results, stderr or secrets. A backup kept on this server comes with its file's path,
   because the restore command needs it, and each run with a mark for the updates its database
   had, so the page never pairs it with files from before an update. Table data is rebuilt on each request and never kept in a
   public Livewire property.
3. **One Save, checked before writing.** Save checks every field and every entered
   secret group in one pass, so one response shows every problem, then runs the engine's
   `config check`, then writes only changed rows. The rows and the keys change in one
   database transaction, so a Save that fails or stops leaves the old settings and keys
   or the new ones. Only a stopped first Save, with no keys before it, can leave its keys
   with the old settings ([saving settings](CLI.md#saving-settings)).
4. **Secrets are write-only.** S3 keys and the passphrase are cleared on every response,
   including failed saves. Fields show and hide in the browser, so choosing an option
   never clears typed secrets; when a response does clear them, an inline note asks for
   them again. Every secret field has a button that shows what is being typed; a stored
   secret is never sent back, so there is nothing to show. The fields use
   `one-time-code`: browsers offer to save a `new-password` field as a login.
5. **The recovery key never enters Livewire state.** It renders only in the confirmed
   dialog and is read once for that request. The confirmation puts a one-time grant in
   the session, bound to the administrator and the key's full fingerprint, valid for 30
   seconds and then two minutes on that component; a direct link shows nothing. The
   page stops polling while any dialog is open. The value and Copy keep its exact UTF-8
   bytes, spaces included. Download is a five-minute signed link opened by a server
   action. **I saved it** is only in that dialog and confirms the key the dialog opened
   with, so one left open can't confirm a newer key.
6. **Guards never default.** A damaged list of public web folders keeps refusing until
   the complete list is entered and confirmed, even an empty one. Other damaged rows
   show defaults, are named in a warning and are rewritten by the next Save.
7. **The data folder stays.** The page refuses to change an initialized data folder: a
   new one would start a new identity without the saved keys and history. When the
   engine can't start, Save writes only changed program paths, the data folder and the
   public web folders.
8. **Copies.** Download needs a recorded check; an S3-only copy is fetched with Get from
   S3 first. Delete previews what it removes and needs a verified backup left in each
   place. Upload to S3 is not offered for a missing or damaged encrypted copy.
9. **Native editor.** Paymenter's Extensions page keeps enable, disable and uninstall. It
   shows no Backups settings, and its Save changes no configuration or private state.

## Filament

- Action confirmations render once, before the tabs, from the extension's page view.
  Filament 5 returns only the `action-modals` partial when an action mounts, so a
  confirmation opened from Settings would otherwise stay hidden inside the Backups tab.
- Download links and the recovery key download are SPA exceptions, so the browser saves
  the file instead of navigating to it.
- Commands are escaped Filament `Text`. Over HTTPS, click, Enter or Space copies them;
  over HTTP, Help says copying needs HTTPS. A long command wraps in its box, at spaces
  where it can.
- The page polls every 5 seconds while a task is queued or running, and from the start
  time of the next scheduled backup until it appears, for at most three minutes. One
  element at the top polls, not the table, so a failed read or a closed dialog never ends
  the updates. After ten minutes in which every read failed, it stops and offers **Check
  again**. It pauses on the other tabs and while a typed secret is not saved, which a
  response would clear.
- **Set up in AWS** shows `extension/Backups/resources/aws-setup.sh` with the installation
  ID filled in. STORAGE.md holds the same script; a test compares them. The secret key it
  makes appears only in the administrator's CloudShell. The first save makes the ID,
  because an ID fixes the data folder for good; opening the dialog never makes one.

## Health check alerts

A copy is late after the next scheduled slot following the last usable copy, plus a
recovery window: at least 15 minutes, or three capture attempts with their timeouts and
retry delays. Offsite adds the S3 timeout times its retries, plus five minutes. A
schedule that is off is never late, and a stopped scheduler matters only while a
schedule is on; its check-in has five minutes' grace. Failed or expired backup requests
alert on the next health check run; deferred retries stay quiet until the copy is late.
A failed engine read keeps open incidents and alerts on the first health check run at
least four minutes after it began.

## States

- A run or task record that can't be read is the first row, with its ID, and the other
  backups stay listed. Backups, cleanup and queued tasks wait until it is fixed, because
  it may hold unfinished work. Needs attention names its file and what to do with it.
- Every destructive action asks first, with a danger button that repeats its name.
- Restore steps, the output of `restore.py` and the restore guide give one rule for opening a copy: account
  for what came later first. None of them says how to enter it, because that can bill or email a customer.
- With no backups, the page says there is nothing to restore from and what to do first.
- When the engine can't start, the page gives the reason, says that no backup runs until it
  is fixed, and names the backup folder and the restore guide.
