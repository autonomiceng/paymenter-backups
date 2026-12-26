# Contributing

Read [the architecture](docs/ARCHITECTURE.md), [scheduling](docs/SCHEDULING.md)
and [the administrator interface](docs/ADMIN-UI.md) before changing execution,
configuration, maintenance, scheduling, storage, or recovery. Keep Paymenter
application files, native schema, themes, and root Composer dependencies upstream.
Use disposable fixtures with fake credentials. Keep private data and operational
logs outside the repository.

## Set up and test

From the repository root, use Docker with Linux containers and Python 3.10+.
No existing Paymenter site, PHP, Composer, database or cloud account is needed.

```sh
tools/test prepare
tools/test
python3 tools/build_release.py
```

Preparation downloads the test runtime, the SDK wheels with hashes from
`requirements-s3.txt` and the official archive pinned in `paymenter.version`.
Repeat it after changing the Dockerfile or either pin. Tests use the current
checkout read-only, without external networking. They lint PHP, compile Python,
compare two ZIPs and run every unit test with the stock app and the native
install and encrypted restore drill. A skipped test fails the run. Allow several
GiB of free Docker storage for the disposable apps, MariaDB and backups.

The last command independently builds the upload ZIP and checksum in `dist/`
using PyPI. See [installation](docs/INSTALL.md) for verification and deployment.

For one unit file on a Linux host with PHP 8.3+, GnuPG and Python 3.10+:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --require-hashes -r requirements-s3.txt
PYTHONPATH=src python -W error::ResourceWarning -m unittest discover -s tests -p 'test_storage.py' -v
```

Tests using Paymenter dependencies also need `PAYMENTER_TEST_APP` pointing at
a disposable stock release and `PHP_BINARY` set to the absolute PHP CLI path.
Use `tools/test` for the complete run.
Add meaningful regression coverage for consistency, recovery, or secret-handling
changes and update the corresponding authoritative documentation.

## Build and validate

Building reproducible ZIPs, the native restore drill on PHP 8.3 and 8.4, browser
checks and release steps are in [maintenance](docs/MAINTENANCE.md).

## Submit changes

Use Conventional Commits: `<type>(scope): <description>`. Preserve your Git
identity, signing settings, and contributor attribution. Describe the behavior
changed, its validation, and remaining limits in the pull request. Contributions
are licensed under the project's [MIT license](LICENSE).
