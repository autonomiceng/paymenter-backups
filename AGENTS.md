# Development guide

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

Recovery or consistency changes need the matching doc updated and meaningful isolated
tests. A release needs passing checks, reproducible ZIPs and the exact-ZIP restore
drill on PHP 8.3 and 8.4 ([maintenance](docs/MAINTENANCE.md)). Host and provider
checks are separate.

Use Conventional Commits. Before committing, verify the effective Git author,
committer, and signing configuration; preserve contributor attribution.
