# Maintenance and release

The source and the ZIP are MIT. Build from the committed source and the hash-pinned SDK
lock. A dependency change must pass Python 3.10, PHP 8.3 and 8.4 lint, native
discovery, secret non-disclosure and the restore drill. Python 3.10 remains the oldest version
Backups supports on Linux. [Upstream support ended on October 1, 2026](https://peps.python.org/pep-0619/).
Test SDK updates on Python 3.10. Never update production dependencies with pip or
change root Composer files.

## Test and build

[CONTRIBUTING.md](../CONTRIBUTING.md) covers the automated Docker run on PHP 8.4.
For a host run, use the packages in [the test image](../tools/test.Dockerfile),
including Node for the recovery key Copy check, GnuPG, MariaDB server and client,
ACL tools and the PHP extensions. The archive includes Composer dependencies.
The S3 protocol tests need the pinned SDK. A skip leaves validation incomplete.
`PAYMENTER_BACKUPS_TEST_PHP` picks the PHP for unit
fixtures. `--wheelhouse /path/to/wheels` builds from cached hash-locked wheels with no
network. Build twice and compare:

```sh
python tools/build_release.py --output dist/first.zip
python tools/build_release.py --output dist/second.zip
cmp dist/first.zip dist/second.zip
```

## Native restore and browser checks

Run the exact ZIP with each supported PHP version:

```sh
python tools/native_integration.py --all-tests --release dist/first.zip --php /path/to/php
```

It verifies the official Paymenter release pinned in `paymenter.version` (downloaded
once or supplied with `--archive /path/to/paymenter.tar.gz`), creates its own MariaDB
data folder and socket, installs through the native action and uploads the same ZIP
again with saved settings and fake credentials. The drill checks same-version
replacement. Test migration from an older version separately. The unit suite, the page
contracts and the install with its settings checks run together in separate apps and
databases. Once all pass, the drill uploads an encrypted full backup, downloads its three
files and restores them with `restore.py`. It proves the live shop is unchanged, a closed or
unopened copy does no work, and a renewal charged after the backup isn't charged again once it's
accounted for. Then the restored shop backs itself up and that backup restores too. Allow disk for the
apps, the backups and private state. `--skip-restore` is for development and does not complete release checks. Repeat with
`--slow-step-delay 181` to prove each write refreshes the billing guard (its maximum
age is 180 seconds).

For separate browser checks, start a disposable fixture:

```sh
python tools/native_ui_fixture.py serve --release dist/first.zip --php /path/to/php
```

Use its `ui-fixture.json` work folder and URL with `tools/browser_ui_checks.mjs`
(`--workroot`, `--base-url`, `--package-path /path/to/playwright`, `--phase all`,
`--allow-fixture-mutations`). Install Playwright, Chromium and the
`mariadb` client separately.
Check desktop and 390 px phone widths, light and dark, keyboard order and a real
download by eye. The browser fixture uses database-only captures and loopback S3. Stop it with
`python tools/native_ui_fixture.py stop --work /path/to/ui-fixture`; check
`ui-closed.json` and that the owner process exited before you remove its files.

## Release

Compare the two ZIPs, then record the final hash and the actual test results. A change
to the candidate needs the affected checks again. Host settings, live providers and
TLS, and production recovery need their own checks. Keep fixture logs, screenshots,
keys and operational records out of Git. Clean only fixtures you own and have confirmed
dead.

## Review rules

- Keep the negative checks: every page action and the download route need native
  sign-in, CSRF and `admin.extensions.update`; settings are checked before any write;
  the drill covers download, verify and per-backup delete.
- Billing safety relies on the freshly observed native scheduler event and a matching
  cold read of the settings, never on a guessed time zone: Paymenter's settings cache
  can differ from the database rows.
- Offline recovery never needs configuration writes or Laravel.
- Keep failed or unclear runs. Record an operator's resolution with
  `recover acknowledge` instead of deleting journals to unblock capture.
