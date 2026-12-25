# Contributing

Read [the architecture](docs/ARCHITECTURE.md), [scheduling](docs/SCHEDULING.md)
and [the administrator interface](docs/ADMIN-UI.md) before changing execution,
configuration, maintenance, scheduling, storage, or recovery. Keep Paymenter
application files, native schema, themes, and root Composer dependencies upstream.
Use disposable fixtures with fake credentials. Keep private data and operational
logs outside the repository.

## Set up and test

Use Linux, Python 3.10+, and PHP 8.3+. Install the pinned SDK in a virtual
environment so the S3 protocol tests run without skips:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --require-hashes -r requirements-s3.txt
PYTHONPATH=src python -W error::ResourceWarning -m unittest discover -s tests -v
python -m compileall -q src tools
```

Lint PHP files in `extension/` and `tests/integration/` on PHP 8.3 and 8.4.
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
