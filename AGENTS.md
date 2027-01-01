# Development guide

## Start here

From the repository root with Docker and Python 3.10+:

- `tools/test prepare` builds the Linux test environment. Repeat after changing the test image, SDK or Paymenter pin.
- `tools/test` checks the current checkout, including native installation and encrypted restore, offline.
- `python3 tools/build_release.py` writes the upload ZIP and its checksum to `dist/`.

For a single file or host dependencies, see [CONTRIBUTING.md](CONTRIBUTING.md).
Keep the stock release pinned only in `paymenter.version`.

## Docs

- [README.md](README.md): what Backups does, requirements, first install and use.
- [CONTRIBUTING.md](CONTRIBUTING.md): set up, run the tests and submit a change.
- [docs/INSTALL.md](docs/INSTALL.md): before installing or commissioning a server: data folder, scheduler locks, health check, S3.
- [docs/CLI.md](docs/CLI.md): before using the terminal or changing a setting, its default or a command.
- [docs/RECOVERY.md](docs/RECOVERY.md): before restoring, recovering a stopped run or changing anything a restore depends on.
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): before changing storage, secrets, cleanup, encryption or recovery.
- [docs/SCHEDULING.md](docs/SCHEDULING.md): before changing when backups run, job locks, the billing window or what a capture holds.
- [docs/ADMIN-UI.md](docs/ADMIN-UI.md): before changing the Backups page or its words.
- [docs/MAINTENANCE.md](docs/MAINTENANCE.md): before a dependency change or a release.

## Where code lives

Page words in quotes.
- `src/paymenter_backups/` is the Python engine: `engine.py` capture and restore ("Create backup"), `requests.py` queued work, `slots.py` schedule times, `cli.py` and `key_cli.py` the terminal and its keys.
- `disk.py` local byte budget and free space, `storage.py` S3 settings and upload ("Encrypt backups in S3"), `retrieval.py` "Get from S3", `retention.py` "Cleanup" and "Delete", `history.py` the list of backups.
- `artifacts.py` opens local backups and decides which copies are recoverable, `remote_artifacts.py` handles encrypted S3 uploads and recovery, and `encryption.py` encrypts and decrypts the streams.
- `commissioning.py` checks readiness, `observation.py` checks for incidents, and `native_writer.py` manages the settings writer process and its children.
- `presentation.py` builds the overview the page and terminal show: codes, sizes, times and the billing window ("Full backups").
- `extension/Backups/` is the Paymenter side: `Admin/Pages/Backups.php` the page, `Admin/Pages/Concerns/` its sections, forms and actions ("Download recovery key": `ManagesRecoveryKeys.php`).
- `Messages.php` holds the page's shared words; `Messages/` turns engine codes and statuses into words.
- `Settings.php` and `SettingsWriter.php` hold the settings the page saves.

## Rules

Keep Paymenter application files, native schema, themes, and root Composer
dependencies upstream. Native settings contain non-secret configuration; durable
state and encrypted credentials belong in an owner-private directory outside the
application and all web roots. Use disposable fixtures and fake credentials.
Keep deployment credentials and private operational logs outside the repository.

Keep administrator UI brand neutral and use native Filament components. The host
application owns appearance, including colors, typography and shared admin styles.
Do not add extension-specific branding or theme overrides.

Paymenter must stay upgradable without extension releases. Follow [Keeping Paymenter upgradable](docs/ARCHITECTURE.md#keeping-paymenter-upgradable): no container rebinding, native route remaps, global hooks or version gates.

Test behavior: data and who sees it, status, actions, links, refusal reasons, escaping,
legal and consent words, accessible names. Do not pin other copy; words are reviewed,
and a reword must not break a test.

A test stays only if its failure means lost or mixed data, a wrong restore, a
leaked secret, wrong access, or a weekly flow that stops working.

Recovery or consistency changes need the matching doc updated and meaningful isolated
tests. A release needs passing checks, reproducible ZIPs and the exact-ZIP restore
drill on PHP 8.3 and 8.4 ([maintenance](docs/MAINTENANCE.md)). Host and provider
checks are separate.

Use Conventional Commits. Before committing, verify the effective Git author,
committer, and signing configuration; preserve contributor attribution.
