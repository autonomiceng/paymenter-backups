#!/usr/bin/env python3
"""Pinned native Paymenter fixture and disposable MariaDB restore tests.

No host database, live application, cron table or provider account is touched.
"""
import argparse
import base64
import contextlib
import hashlib
import json
import os
import pathlib
import re
import selectors
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

from fetch_fixture import ARCHIVE, fetch
from fixture_environment import child_environment, private_work_directory

ROOT = pathlib.Path(__file__).resolve().parents[1]
ADMIN_CONTRACT_STARTUP_TIMEOUT = 180
CHECKER = ROOT / 'tests/integration/native_checks.php'


def fixture_http():
    # A caller's proxy variables cannot send fixture requests to another host.
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def require_maria_socket_path(socket_path):
    if not isinstance(socket_path, str):
        raise TypeError('MariaDB socket path must be a string')
    return socket_path


def execute(command, cwd=None, input=None, env=None, timeout=180):
    result = subprocess.run(list(map(str, command)), cwd=cwd, input=input, env=child_environment(env), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    if result.returncode:
        # Fixture uses only fake secrets; limit diagnostics to bounded test output.
        raise RuntimeError('command failed: ' + str(command[:3]) + '\n' + result.stdout.decode(errors='replace')[-4000:] + result.stderr.decode(errors='replace')[-4000:])
    return result.stdout


def execute_env_only_database_parent(command, database_environment, cwd=None, input=None, timeout=180):
    """Launch a fresh PHP parent with DB settings absent from .env and cache."""
    expected = {'DB_CONNECTION', 'DB_HOST', 'DB_PORT', 'DB_DATABASE', 'DB_USERNAME', 'DB_PASSWORD', 'DB_PREFIX'}
    if set(database_environment) != expected:
        raise ValueError('env-only database fixture has unexpected keys')
    environment = child_environment()
    environment.update(database_environment)
    result = subprocess.run(list(map(str, command)), cwd=cwd, input=input, env=environment,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    if result.returncode:
        raise RuntimeError('env-only database command failed: ' + str(command[:3]) + '\n'
                           + result.stdout.decode(errors='replace')[-4000:]
                           + result.stderr.decode(errors='replace')[-4000:])
    return result.stdout


def launcher_bridge_source(bridge, cron, systemctl):
    # Output callbacks also run when read-settings exits inside the native bridge.
    return ('<?php ob_start(static function ($output) { $value=json_decode($output,true); '
            'if (!is_array($value) || !isset($value["tools"])) { return $output; } '
            '$value["tools"]["crontab"]=' + json.dumps(str(cron)) + '; $value["tools"]["systemctl"]=' + json.dumps(str(systemctl)) + '; '
            'return json_encode($value)."\\n"; }); require ' + json.dumps(str(bridge)) + ';')


def guarded_write(cli, arguments, **kwargs):
    """Refresh billing state before fixture captures; configuration saves do not need it."""
    if arguments and arguments[0] == 'run':
        app = cli[cli.index('--app') + 1]
        php = cli[cli.index('--php') + 1]
        execute([php, 'artisan', 'backups:guard'], cwd=app)
    return execute(cli + arguments, **kwargs)


def fixture_launcher(folder, app, php, bridge):
    """A private crontab that runs this app's schedule under a lock, and the bridge and environment that see only it."""
    folder.mkdir(mode=0o700)
    lock, cron, systemctl, seen = (folder / name for name in ('scheduler.lock', 'crontab', 'systemctl', 'bridge.php'))
    lock.touch(mode=0o600)
    cron.write_text('#!/bin/sh\ncat <<\'CRON\'\n* * * * * flock -n ' + str(lock) + ' ' + php + ' ' + str(app / 'artisan') + ' schedule:run\nCRON\n')
    shutil.copyfile(ROOT / 'tests/fixtures/empty-systemctl', systemctl)
    for program in (cron, systemctl):
        program.chmod(0o700)
    # Adapter envelope instrumentation is confined to this fixture. The
    # production bridge has no configurable crontab override.
    seen.write_text(launcher_bridge_source(bridge, cron, systemctl))
    return lock, seen, child_environment({'PATH': str(folder) + ':' + child_environment()['PATH']})


# Writes down each charge, so a second one can't go unnoticed.
DRILL_GATEWAY = """<?php
namespace Paymenter\\Extensions\\Gateways\\DrillPay;
class DrillPay extends \\App\\Classes\\Extension\\Gateway
{
    public function pay(\\App\\Models\\Invoice $invoice, $total) { return ''; }
    public function supportsBillingAgreements(): bool { return true; }
    public function charge(\\App\\Models\\Invoice $invoice, $total, \\App\\Models\\BillingAgreement $billingAgreement)
    {
        file_put_contents(%s, 'charged ' . $total . "\\n", FILE_APPEND);
        \\App\\Helpers\\ExtensionHelper::addPayment($invoice, 'DrillPay', $total, transactionId: uniqid('drill-'));
        return true;
    }
}
"""


def port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def hashes(app):
    prefixes = ['app', 'bootstrap', 'config', 'database', 'routes', 'resources', 'themes']
    result = {}
    for prefix in prefixes:
        for path in (app / prefix).rglob('*'):
            if path.is_file() and 'cache' not in path.relative_to(app).parts:
                result[str(path.relative_to(app))] = hashlib.sha256(path.read_bytes()).hexdigest()
    for name in ['composer.json', 'composer.lock', 'artisan', 'public/index.php']:
        result[name] = hashlib.sha256((app / name).read_bytes()).hexdigest()
    return result


# The data folder is thrown away with the fixture, so nothing here waits for the disk.
MARIA_NO_SYNC = ['--innodb-flush-log-at-trx-commit=0', '--skip-innodb-doublewrite', '--debug-no-sync']


@contextlib.contextmanager
def maria(work):
    data = work / 'mariadb'
    data.mkdir(mode=0o700)
    sock = work / 'db.sock'
    db_port = port()
    execute(['mariadb-install-db', '--no-defaults', '--datadir=' + str(data), '--auth-root-authentication-method=normal', '--skip-test-db'] + MARIA_NO_SYNC)
    log = (work / 'mariadb.log').open('wb')
    command = [shutil.which('mariadbd') or '/usr/sbin/mariadbd', '--no-defaults', '--datadir=' + str(data), '--socket=' + str(sock), '--pid-file=' + str(work / 'db.pid'), '--bind-address=127.0.0.1', '--port=' + str(db_port), '--log-error=' + str(work / 'server-error.log')]
    command += MARIA_NO_SYNC
    if os.getuid() == 0:
        command.append('--user=root')
    process = subprocess.Popen(command, stdout=log, stderr=log, start_new_session=True, env=child_environment())
    try:
        for _ in range(200):
            if process.poll() is not None:
                raise RuntimeError('disposable mariadb stopped')
            if sock.exists():
                try:
                    execute(['mariadb', '--no-defaults', '--socket=' + str(sock), '-uroot', '-e', 'SELECT 1'], timeout=2)
                    break
                except RuntimeError:
                    pass
            time.sleep(.1)
        else:
            raise RuntimeError('disposable MariaDB readiness timeout')
        yield require_maria_socket_path(str(sock)), db_port
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill(); process.wait()
        log.close()


@contextlib.contextmanager
def http_server(app, php, http_port, work, closed=False):
    log = (work / ('http-' + str(http_port) + '.log')).open('wb')
    process = subprocess.Popen([php, '-S', '127.0.0.1:' + str(http_port), '-t', str(app / 'public'), str(app / 'public/index.php')], cwd=app, stdout=log, stderr=log, start_new_session=True, env=child_environment())
    try:
        for _ in range(100):
            try:
                fixture_http().open('http://127.0.0.1:' + str(http_port) + '/login', timeout=1).read()
                break
            except Exception as error:
                if closed and getattr(error, 'code', None) == 503:
                    break
                if process.poll() is not None:
                    raise RuntimeError('fixture HTTP process stopped')
                time.sleep(.1)
        yield process
    finally:
        process.terminate()
        try: process.wait(timeout=5)
        except subprocess.TimeoutExpired: process.kill(); process.wait()
        log.close()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def promote_and_run(cli, private, action):
    """Launch exactly the one pending request of this action, as the tick would."""
    pending = [json.loads(path.read_text()) for path in (private / 'requests').glob('*.json')]
    pending = [item for item in pending if item['status'] == 'pending' and item['action'] == action]
    if len(pending) != 1:
        raise RuntimeError('expected one pending ' + action + ' request')
    item = dict(pending[0], status='launching', attempts=pending[0]['attempts'] + 1)
    target = private / 'requests' / (item['request_id'] + '.json')
    temporary = target.with_name('.' + target.name + '.fixture')
    temporary.write_text(json.dumps(item))
    temporary.chmod(0o600)
    temporary.replace(target)
    result = json.loads(execute(cli + ['request-worker', item['request_id'], '--execute'], timeout=300))
    if result['status'] != 'complete':
        raise RuntimeError(action + ' request did not complete: ' + str(result))
    return result


def admin_history(args, app, checker, cli, private, run, native_url, work):
    """Admin history, download, verification and per-backup delete against real archives."""
    archive = pathlib.Path(run['archive_path'])
    expected = hashlib.sha256(archive.read_bytes()).hexdigest()
    ui = [args.php, checker, app, 'ui-history']
    execute(ui + ['render', 'Verified', 'Full backup', 'Download', 'This server'])
    body = work / 'admin-download.bin'
    streamed = json.loads(execute(ui + ['download', run['run_id'], body]))
    if streamed['download'] != 'streamed' or streamed['length'] != archive.stat().st_size or hashlib.sha256(body.read_bytes()).hexdigest() != expected:
        raise RuntimeError('admin download differs from verified archive')
    if 'attachment' not in streamed['disposition'] or 'no-store' not in streamed['cache']:
        raise RuntimeError('admin download headers unsafe')
    audit = [json.loads(line) for line in (private / 'audit.jsonl').read_text().splitlines()]
    if audit[-1]['outcome'] != 'complete' or audit[-1]['run_id'] != run['run_id'] or not audit[-1]['actor']:
        raise RuntimeError('admin download not audited')
    # Real HTTP without a session never reaches the archive.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
    try:
        opener.open(native_url + '/admin/backups/download/' + run['run_id'], timeout=10)
        raise RuntimeError('unauthenticated download answered')
    except urllib.error.HTTPError as error:
        if error.code != 302 or '/login' not in error.headers.get('Location', ''):
            raise RuntimeError('unauthenticated download not redirected to login: ' + str(error.code))
    # A changed file needs a new full verification before it is served again.
    stat = archive.stat()
    os.utime(archive, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1000))
    refused = json.loads(execute(ui + ['download', run['run_id'], work / 'refused-download.bin']))
    if refused['download'] != 'refused' or (work / 'refused-download.bin').exists():
        raise RuntimeError('stale verification served bytes')
    execute(ui + ['render', 'Not verified'])
    execute(ui + ['verifyFirst', run['run_id']])
    promote_and_run(cli, private, 'verify')
    again = work / 'admin-download-again.bin'
    json.loads(execute(ui + ['download', run['run_id'], again]))
    if hashlib.sha256(again.read_bytes()).hexdigest() != expected:
        raise RuntimeError('reverified download differs')
    execute(ui + ['delete-refused', run['run_id'], 'only usable backup'])
    # Deletion requires a survivor of the same kind. Two database copies
    # exercise retention and deletion without another full capture.
    online = json.loads(guarded_write(cli, ['run', '--execute', '--mode', 'database-online'], timeout=300))
    survivor = json.loads(guarded_write(cli, ['run', '--execute', '--mode', 'database-online'], timeout=300))
    survivor_archive = pathlib.Path(survivor['archive_path'])
    survivor_digest = hashlib.sha256(survivor_archive.read_bytes()).hexdigest()
    current = json.loads(execute(cli + ['config', 'show']))['settings']
    keep = {key: current[key] for key in ('retention_keep_full', 'retention_keep_database')}
    guarded_write(cli, ['config', 'set'], input=json.dumps({'settings': {'retention_keep_full': 1, 'retention_keep_database': 1}}).encode())
    execute(ui + ['retention', 'two verified database copies, keep one'])
    guarded_write(cli, ['config', 'set'], input=json.dumps({'settings': keep}).encode())
    execute(ui + ['delete', online['run_id']])
    promote_and_run(cli, private, 'delete')
    journal = json.loads((private / 'runs' / online['run_id'] / 'journal.json').read_text())
    if not journal.get('retained_deleted') or journal['deletion']['reason'] != 'manual' or pathlib.Path(online['archive_path']).exists():
        raise RuntimeError('admin delete did not remove the selected backup')
    if hashlib.sha256(archive.read_bytes()).hexdigest() != expected:
        raise RuntimeError('admin delete changed the surviving backup')
    if hashlib.sha256(survivor_archive.read_bytes()).hexdigest() != survivor_digest:
        raise RuntimeError('admin delete changed the same-kind surviving backup')
    execute(ui + ['render', 'Verified'])
    return {'download_matches_archive': True, 'download_audited': True, 'unauthenticated_redirected': True,
            'stale_verification_refused': True, 'queued_verify_restores_download': True,
            'last_backup_delete_refused': True, 'retention_offered_with_real_backups': True, 'queued_delete_removed_selected_only': True}


@contextlib.contextmanager
def step(name):
    """Keep progress on stderr so stdout is still a single JSON result."""
    print(f'{name} started', file=sys.stderr, flush=True)
    start = time.monotonic()
    outcome = 'failed'
    try:
        yield
        outcome = 'completed'
    finally:
        print(f'{name} {outcome} in {time.monotonic() - start:.2f}s', file=sys.stderr, flush=True)


@step('Unit tests')
def installed_tests(stock, app, php, all_tests):
    """Run the unit suite or just the installed panel checks. Never count skips as a pass."""
    # The drill installs into its own app at the same time.
    fetch(app, stock)
    environment = child_environment()
    environment.update(PYTHONPATH=str(ROOT / 'src'), PHP_BINARY=str(php), PAYMENTER_TEST_APP=str(app),
                       PAYMENTER_BACKUPS_TEST_PHP=str(php))
    modules = sorted(path.stem for path in (ROOT / 'tests').glob('test_*.py' if all_tests else 'test_panel_*.py'))
    program = ("import sys, unittest; sys.path.insert(0, 'tests'); "
               "suite = unittest.defaultTestLoader.loadTestsFromNames(sys.argv[1:]); "
               "result = unittest.TextTestRunner(verbosity=2).run(suite); "
               "sys.exit(not result.wasSuccessful() or not result.testsRun or bool(result.skipped))")

    def run(part):
        # Keep test paths short for GnuPG agent sockets.
        with tempfile.TemporaryDirectory(prefix='units-') as temporary, tempfile.TemporaryFile() as output:
            try:
                return subprocess.run([sys.executable, '-B', '-W', 'error::ResourceWarning', '-c', program, *part],
                                      cwd=ROOT, env=dict(environment, TMPDIR=temporary), stdout=output,
                                      stderr=subprocess.STDOUT, timeout=900 if all_tests else 120).returncode
            finally:
                # Printed in one piece, because other checks report progress meanwhile.
                output.seek(0)
                print(output.read().decode(errors='replace'), file=sys.stderr, flush=True)

    # Two processes, each with every other file.
    parts = [part for part in (modules[::2], modules[1::2]) if part]
    with ThreadPoolExecutor(max_workers=2) as pool:
        if not parts or any(list(pool.map(run, parts))):
            raise RuntimeError('unit tests failed')


def admin_fixture_ready(owner, log_path):
    """Read newline-delimited readiness without blocking on a silent or partial line."""
    deadline = time.monotonic() + ADMIN_CONTRACT_STARTUP_TIMEOUT
    pending = b''

    def failed(reason):
        with log_path.open('rb') as log:
            log.seek(0, os.SEEK_END)
            log.seek(max(0, log.tell() - 4000))
            tail = log.read(4000).decode(errors='replace')
        return RuntimeError('UI fixture for admin contracts did not start: ' + reason +
                            '\nstdout: ' + pending[-4000:].decode(errors='replace') + '\n' + tail)

    with selectors.DefaultSelector() as selector:
        selector.register(owner.stdout, selectors.EVENT_READ)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not selector.select(remaining):
                raise failed('readiness timeout')
            # Read the descriptor directly: text readline() can still block after select().
            chunk = os.read(owner.stdout.fileno(), 4096)
            if not chunk:
                raise failed('owner stdout closed before readiness')
            pending += chunk
            while b'\n' in pending:
                line, rest = pending.split(b'\n', 1)
                if len(line) > 65536:
                    raise failed('readiness line exceeds 65536 bytes')
                try:
                    message = json.loads(line)
                except (json.JSONDecodeError, UnicodeDecodeError) as error:
                    raise failed('invalid readiness JSON') from error
                if not isinstance(message, dict) or (message.get('ready') and not isinstance(message['ready'], str)):
                    raise failed('invalid readiness message')
                if message.get('ready'):
                    return message['ready']
                pending = rest
            if len(pending) > 65536:
                raise failed('readiness line exceeds 65536 bytes')


@step('Page contracts')
def admin_contracts(release, php, workbase, archive):
    """The contracts change rows in their own disposable app and database."""
    environment = child_environment()
    # The contracts accept only a ui- fixture whose private base sits directly in TMPDIR.
    environment['TMPDIR'] = str(workbase)
    log_path = workbase / 'admin-contracts-fixture.log'
    with log_path.open('wb') as log:
        owner = subprocess.Popen([sys.executable, '-B', str(ROOT / 'tools/native_ui_fixture.py'), 'serve',
                                  '--release', str(release), '--php', str(php), '--archive', str(archive), '--ttl', '1800'],
                                 cwd=ROOT, env=environment, stdout=subprocess.PIPE, stderr=log, text=True)
        try:
            ready = admin_fixture_ready(owner, log_path)
            app = json.loads(pathlib.Path(ready).read_text())['app']
            # The recovery key Copy check runs the page's click handler in the Node that CI installs.
            node = shutil.which(os.environ.get('NODE_BINARY') or 'node')
            if not node:
                raise RuntimeError('Node required for admin contracts')
            contract_environment = dict(environment, NODE_BINARY=str(pathlib.Path(node).resolve()))
            result = subprocess.run([str(php), str(ROOT / 'tests/integration/admin_contracts.php'), app, 'all'],
                                    cwd=ROOT, env=contract_environment, capture_output=True, text=True, timeout=900)
            if result.returncode:
                raise RuntimeError('admin contracts failed:\n' + result.stdout[-4000:] + result.stderr[-4000:])
            contracts = json.loads(result.stdout)
            # The owner checks on shutdown that the contracts left the application source unchanged.
            if stop_owner(owner):
                raise RuntimeError('UI fixture for admin contracts failed on shutdown:\n' + log_path.read_text(errors='replace')[-4000:])
            return contracts
        finally:
            stop_owner(owner)
            owner.stdout.close()


def stop_owner(owner):
    """Stop a fixture owner if it still runs and return its exit status."""
    if owner.poll() is None:
        owner.terminate()
        try:
            owner.wait(timeout=60)
        except subprocess.TimeoutExpired:
            owner.kill(); owner.wait()
    return owner.returncode


class NativeDrill:
    """One disposable installation shared by the checks through the restore."""

    def __init__(self, args, work, app):
        self.args = args
        self.php = args.php
        self.work = work
        self.app = app
        self.private = work / 'private'
        self.private.mkdir(mode=0o700)
        self.bridge = app / 'extensions/Others/Backups/bridge.php'
        self.cli = [sys.executable, '-I', '-B', app / 'extensions/Others/Backups/runtime/cli.py',
                    '--app', app, '--private-root', self.private, '--bridge', self.bridge, '--php', self.php]
        self.ledger = work / 'charges.txt'
        self.app_url = 'http://127.0.0.1:1'
        self.http_port = port()
        self.native_url = 'http://127.0.0.1:' + str(self.http_port)
        self.app_key = 'base64:' + base64.b64encode(os.urandom(32)).decode()
        self.creds = {'access_key': 'ACCESS-CREDENTIAL-CANARY', 'secret_key': 'SECRET-CREDENTIAL-CANARY',
                      'session_token': 'TOKEN-CREDENTIAL-CANARY'}

    def install(self, sock):
        sock = require_maria_socket_path(sock)
        execute(['mariadb', '--no-defaults', '--socket=' + sock, '-uroot', '-e', "CREATE DATABASE paymenter_fixture; CREATE DATABASE paymenter_restore; CREATE DATABASE paymenter_again; CREATE USER 'paymenter_fixture_user'@'localhost' IDENTIFIED BY 'paymenter-fixture-password'; CREATE USER 'paymenter_fixture_user'@'127.0.0.1' IDENTIFIED BY 'paymenter-fixture-password'; GRANT SELECT,INSERT,UPDATE,DELETE,CREATE,ALTER,INDEX,DROP,REFERENCES ON paymenter_fixture.* TO 'paymenter_fixture_user'@'localhost'; GRANT SELECT,INSERT,UPDATE,DELETE,CREATE,ALTER,INDEX,DROP,REFERENCES ON paymenter_fixture.* TO 'paymenter_fixture_user'@'127.0.0.1'; GRANT SELECT,INSERT,UPDATE,DELETE,CREATE,ALTER,INDEX,DROP,REFERENCES,LOCK TABLES ON paymenter_restore.* TO 'paymenter_fixture_user'@'localhost'; GRANT SELECT,INSERT,UPDATE,DELETE,CREATE,ALTER,INDEX,DROP,REFERENCES,LOCK TABLES ON paymenter_again.* TO 'paymenter_fixture_user'@'localhost';"])
        sys.path.insert(0, str(ROOT / 'tests/integration'))
        from database_visibility import check_visibility
        visibility = check_visibility(self.work, sock)
        env = {'APP_NAME': 'Fixture', 'APP_ENV': 'local', 'APP_KEY': self.app_key, 'APP_DEBUG': 'false', 'APP_URL': self.app_url, 'APP_TIMEZONE': 'America/New_York', 'APP_MAINTENANCE_DRIVER': 'file', 'DB_CONNECTION': 'mysql', 'DB_SOCKET': sock, 'DB_HOST': 'deliberately-unused.invalid', 'DB_DATABASE': 'deliberately_unused_database', 'DB_URL': 'mysql://paymenter_fixture_user:paymenter-fixture-password@localhost/paymenter_fixture?' + urllib.parse.urlencode({'unix_socket': sock}), 'DB_USERNAME': 'root', 'DB_PASSWORD': '', 'DB_COLLATION': 'utf8mb4_unicode_ci', 'CACHE_STORE': 'file', 'QUEUE_CONNECTION': 'sync', 'SESSION_DRIVER': 'file', 'FILESYSTEM_DISK': 'local', 'MAIL_MAILER': 'log', 'TELEMETRY_ENABLED': 'false'}
        # Direct removal precedes the first Laravel bootstrap.
        for cached in (self.app / 'bootstrap/cache').glob('*.php'):
            if cached.name not in ('packages.php', 'services.php'):
                cached.unlink()
        (self.app / '.env').write_text(''.join(key + '=' + value + '\n' for key, value in env.items()))
        execute([self.php, 'artisan', 'migrate', '--force', '--seed'], cwd=self.app)
        execute([self.php, 'artisan', 'passport:keys', '--force'], cwd=self.app)
        execute([self.php, CHECKER, self.app, 'seed', self.native_url])
        upload = self.work / 'native-upload.zip'
        shutil.copy2(self.args.release, upload)
        # Record the bytes actually consumed by native installation, even
        # if a developer rebuilds the original release path during the drill.
        release_sha256 = hashlib.sha256(upload.read_bytes()).hexdigest()
        installed = json.loads(execute([self.php, CHECKER, self.app, 'upload', upload]))
        sys.path.insert(0, str(ROOT / 'src'))
        from paymenter_backups import __version__
        if installed['upgraded'] or installed['version'] != __version__:
            raise RuntimeError('fresh installation did not match the engine version')
        # Cold and public read-only workflows must leave an absent root absent.
        absent = self.work / 'never-created'
        cold_absent = json.loads(execute([self.php, self.bridge, 'read', '--app', self.app, '--private-root', absent]))
        if cold_absent['installation_uuid'] is not None or cold_absent['credentials'] or absent.exists():
            raise RuntimeError('cold read provisions absent private state')
        read_cli = self.cli.copy()
        read_cli[read_cli.index('--private-root') + 1] = absent
        for read_action in [['config', 'show'], ['plan'], ['status']]:
            execute(read_cli + read_action)
        if absent.exists():
            raise RuntimeError('public read workflow provisions absent private state')
        rejected = self.work / 'forbidden-runtime-output.json'
        with rejected.open('wb') as handle:
            regular_output = subprocess.run([self.php, str(self.bridge), 'read', '--app', str(self.app), '--private-root', str(absent)], stdout=handle, stderr=subprocess.PIPE, env=child_environment())
        if regular_output.returncode == 0 or rejected.stat().st_size or b'private-pipe-required' not in regular_output.stderr:
            raise RuntimeError('internal secret envelope permits ordinary file output')
        # Fresh native process discovers command and actual schedule.
        settings = {'private_root': str(self.private), 'python': sys.executable, 'full_time': '02:00', 'full_weekdays': '[0,2]', 'local_byte_budget': 2 * 1024**3, 'minimum_free_bytes': 1024**2, 'capture_timeout': 120, 'no_concurrent_ddl_acknowledged': True, 'full_host_assumptions_acknowledged': True}
        execute([self.php, 'artisan', 'backups:config-set'], cwd=self.app, input=json.dumps(settings).encode())
        php_alias = self.work / 'php-alias'
        php_alias.symlink_to(pathlib.Path(self.php).resolve())
        nonexecutable = self.work / 'not-executable-python'
        nonexecutable.write_text('#!/usr/bin/python3\n')
        nonexecutable.chmod(0o600)
        restricted_policy = str(self.work) + ':' + str(CHECKER.parent) + ':/tmp'
        # Laravel 13 detects Node package managers in the current directory during Artisan boot.
        open_basedir_results = json.loads(execute([self.php, '-d', 'open_basedir=' + restricted_policy,
                                                 CHECKER, self.app, 'open-basedir', php_alias, nonexecutable], cwd=self.app))
        schedule = execute([self.php, 'artisan', 'schedule:list'], cwd=self.app)
        if b'paymenter-backups-tick' not in schedule:
            raise RuntimeError('native lazy tick not discovered')
        guard = json.loads(execute([self.php, 'artisan', 'backups:guard'], cwd=self.app))
        cold = json.loads(execute([self.php, self.bridge, 'read', '--app', self.app, '--private-root', self.private]))
        expected_fp = hashlib.sha256(json.dumps(cold['billing'], sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        if cold['database']['name'] != 'paymenter_fixture' or cold['database']['host'] != 'localhost' or cold['database']['socket'] != sock:
            raise RuntimeError('cold DB_URL parser differs from native connection')
        before_tls = (self.app / '.env').read_text()
        (self.app / '.env').write_text(before_tls + 'MYSQL_ATTR_SSL_CA=/fixture/required-ca.pem\n')
        tls_preflight = subprocess.run([self.php, str(self.bridge), 'read', '--app', str(self.app), '--private-root', str(self.private)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=child_environment())
        (self.app / '.env').write_text(before_tls)
        if tls_preflight.returncode == 0 or b'database-tls-unsupported' not in tls_preflight.stderr:
            raise RuntimeError('native TLS requirement silently downgraded')
        if guard['fingerprint'] != expected_fp:
            raise RuntimeError('billing fingerprint mismatch')
        execute([self.php, self.bridge, 'credentials-write', '--app', self.app, '--private-root', self.private], input=json.dumps(self.creds).encode())
        # Exercise the native replacement path after the first Save, with encrypted credentials.
        def private_hashes():
            return {p: hashlib.sha256(p.read_bytes()).digest() for p in self.private.rglob('*') if p.is_file()}
        before_upgrade = private_hashes()
        shutil.copy2(self.args.release, upload)
        if hashlib.sha256(upload.read_bytes()).hexdigest() != release_sha256:
            raise RuntimeError('release changed during the drill')
        upgraded = json.loads(execute([self.php, CHECKER, self.app, 'upload', upload]))
        if not upgraded['upgraded'] or private_hashes() != before_upgrade:
            raise RuntimeError('native upgrade did not preserve private state')
        return visibility, open_basedir_results, release_sha256

    def check_settings(self, db_port):
        results = json.loads(execute([self.php, CHECKER, self.app, 'check'], timeout=420))
        results['native_install_and_upgrade'] = True
        if results.get('sheet_rows') != 'installed':
            raise RuntimeError('native check did not test the installed Sheet class')
        # Cached config must be honoured without providers; native URL/TZ
        # overrides intentionally differ from .env in this fixture.
        execute([self.php, 'artisan', 'config:cache'], cwd=self.app)
        cached = json.loads(execute([self.php, self.bridge, 'read', '--app', self.app, '--private-root', self.private]))
        if cached['framework']['app_url'] != self.native_url or cached['framework']['timezone'] != 'UTC':
            raise RuntimeError('cold cached native overrides differ')
        (self.app / 'bootstrap/cache/config.php').unlink()
        # Reproduce PHP-FPM/container-only DB settings: the fixture .env and
        # Laravel config cache cannot supply or mask any database field.
        dotenv_path = self.app / '.env'
        original_dotenv = dotenv_path.read_text()
        removed_db_lines = []
        for line in original_dotenv.splitlines(keepends=True):
            name = line.split('=', 1)[0].strip()
            if name.startswith('DB_'):
                removed_db_lines.append(line)
        if not removed_db_lines:
            raise RuntimeError('env-only database fixture found no DB settings to remove')
        env_directory = self.app / 'var'
        env_directory.mkdir(exist_ok=True)
        dotenv_target = env_directory / '.env'
        dotenv_target.write_text('APP_KEY=' + self.app_key + '\n')
        dotenv_target.chmod(0o644)
        if os.geteuid() == 0:
            os.chown(dotenv_target, 0, 0)
        dotenv_path.unlink()
        dotenv_path.symlink_to(dotenv_target)
        if os.geteuid() == 0:
            os.chown(dotenv_path, 0, 0, follow_symlinks=False)
        if not dotenv_path.is_symlink() or dotenv_path.stat().st_mode & 0o777 != 0o644 or dotenv_target.stat().st_size != 60:
            raise RuntimeError('symlinked minimal .env fixture differs')
        if os.geteuid() == 0 and (dotenv_path.lstat().st_uid != 0 or dotenv_target.stat().st_uid != 0):
            raise RuntimeError('symlinked minimal .env fixture ownership differs')
        if any(line.split('=', 1)[0].strip().startswith('DB_') for line in dotenv_path.read_text().splitlines()):
            raise RuntimeError('symlinked minimal .env fixture still contains DB settings')
        config_cache = self.app / 'bootstrap/cache/config.php'
        config_cache.unlink(missing_ok=True)
        env_database = {
            'DB_CONNECTION': 'mariadb', 'DB_HOST': '127.0.0.1', 'DB_PORT': str(db_port),
            'DB_DATABASE': 'paymenter_fixture', 'DB_USERNAME': 'paymenter_fixture_user',
            'DB_PASSWORD': 'paymenter-fixture-password', 'DB_PREFIX': '',
        }
        try:
            result = json.loads(execute_env_only_database_parent(
                [self.php, CHECKER, self.app, 'env-db-save'], env_database, cwd=self.app, timeout=420))
            if result.get('env_only_mariadb_save') is not True:
                raise RuntimeError('env-only MariaDB save regression did not complete')
        finally:
            dotenv_path.unlink(missing_ok=True)
            dotenv_target.unlink(missing_ok=True)
            dotenv_path.write_text(original_dotenv)
            config_cache.unlink(missing_ok=True)
        results['env_only_mariadb_save'] = True
        # Exercise public JSON-stdin credentials and concurrent direct bridge
        # writers on one encrypted file, without touching host TLS/services.
        public = guarded_write(self.cli, ['config', 'set'], input=json.dumps({'credentials': self.creds}).encode())
        if b'CREDENTIAL-CANARY' in public:
            raise RuntimeError('CLI credential mutation leaked input')
        # A write after a native previous-key read must migrate the entire
        # vault to the current key/fingerprint. Rotate back in this fixture
        # before any normal app startup.
        import hmac
        original_env = (self.app / '.env').read_text()
        rotated_key = 'base64:' + base64.b64encode(os.urandom(32)).decode()
        (self.app / '.env').write_text(original_env.replace('APP_KEY=' + self.app_key + '\n', 'APP_KEY=' + rotated_key + '\n') + 'APP_PREVIOUS_KEYS=' + self.app_key + '\n')
        try:
            guarded_write(self.cli, ['config', 'set'], input=json.dumps({'credentials': self.creds}).encode())
            rotated = json.loads(execute([self.php, self.bridge, 'read', '--app', self.app, '--private-root', self.private]))
            # The Save leaves exactly one key file, the one its row names.
            [stored_file] = self.private.glob('credentials*.json')
            stored = json.loads(stored_file.read_text())
            expected_key_fp = hmac.new(base64.b64decode(rotated_key[7:]), ('paymenter-backups-key-v1:' + stored['installation_uuid']).encode(), hashlib.sha256).hexdigest()
            if rotated['credentials'] != self.creds or stored['key_fingerprint'] != expected_key_fp:
                raise RuntimeError('previous-key write did not migrate the vault')
        finally:
            (self.app / '.env').write_text(original_env + 'APP_PREVIOUS_KEYS=' + rotated_key + '\n')
            execute([self.php, self.bridge, 'credentials-write', '--app', self.app, '--private-root', self.private], input=json.dumps(self.creds).encode())
            (self.app / '.env').write_text(original_env)
        results['previous_key_write_migrates_vault'] = True
        # Both subprocesses are blocked on the same native flock.
        concurrent_s3 = dict(self.creds, session_token='CONCURRENT-S3-CREDENTIAL-CANARY')
        import fcntl
        with (self.private / 'credentials.lock').open('r+b') as credential_lock:
            fcntl.flock(credential_lock, fcntl.LOCK_EX)
            children = []
            for _ in range(2):
                child = subprocess.Popen([self.php, str(self.bridge), 'credentials-write', '--app', str(self.app), '--private-root', str(self.private)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=child_environment())
                child.stdin.write(json.dumps(concurrent_s3).encode())
                child.stdin.close()
                child.stdin = None
                children.append(child)
            time.sleep(0.2)
            if any(child.poll() is not None for child in children):
                raise RuntimeError('credential writer bypasses shared lock')
            fcntl.flock(credential_lock, fcntl.LOCK_UN)
            for child in children:
                output, error = child.communicate(timeout=30)
                if child.returncode or b'CREDENTIAL-CANARY' in output + error:
                    raise RuntimeError('concurrent credential writer failed')
        merged = json.loads(execute([self.php, self.bridge, 'read', '--app', self.app, '--private-root', self.private]))
        if merged['credentials'] != concurrent_s3:
            raise RuntimeError('concurrent writer lost the S3 keys')
        public = execute(self.cli + ['config', 'show'])
        if b'CREDENTIAL-CANARY' in public:
            raise RuntimeError('CLI credential display leaked input')
        results['credential_writer_serialized'] = True
        execute(self.cli + ['config', 'show'])
        execute(self.cli + ['schedule', 'show'])
        # An ordinary settings Save leaves the installation, its keys and all backup work alone.
        def untouched_state():
            paths = [self.private / 'installation.json', *self.private.glob('credentials*.json'),
                     *(path for folder in ('requests', 'runs') for path in (self.private / folder).rglob('*') if path.is_file())]
            return {str(path.relative_to(self.private)): path.read_bytes() for path in paths}
        before_saves = untouched_state()
        if not any(name.startswith('credentials') for name in before_saves):
            raise RuntimeError('ordinary Save check found no encrypted credentials')
        guarded_write(self.cli, ['config', 'set'], input=json.dumps({'settings': {'retention_keep_full': 5, 'retention_keep_database': 25}}).encode())
        if untouched_state() != before_saves:
            raise RuntimeError('CLI config set changed the installation, credentials or backup work')
        # This is the installed CLI's real config.lock/tick.lock path. The
        # audited Artisan write must not recursively run init under tick.lock.
        persisted_config = json.loads(execute(self.cli + ['config', 'show']))['settings']
        if persisted_config['retention_keep_full'] != 5 or persisted_config['retention_keep_database'] != 25:
            raise RuntimeError('installed CLI config-set under tick.lock did not persist')
        if not (self.private / 'schedule.json').is_file() or not (self.private / 'policy.json').is_file():
            raise RuntimeError('installed CLI config-set did not publish policy and schedule state')
        results['installed_cli_config_set_under_tick_lock'] = True
        # Direct Artisan use keeps its normal init/update behavior.
        advisory_path = self.private / 'configuration-advisory.json'
        advisory_before = advisory_path.stat()
        execute([self.php, 'artisan', 'backups:guard'], cwd=self.app)
        execute([self.php, 'artisan', 'backups:config-set'], cwd=self.app, input=json.dumps({'retention_keep_full': '5', 'retention_keep_database': '25'}).encode())
        if untouched_state() != before_saves:
            raise RuntimeError('direct Artisan config-set changed the installation, credentials or backup work')
        advisory_after = advisory_path.stat()
        if (advisory_before.st_ino, advisory_before.st_mtime_ns) == (advisory_after.st_ino, advisory_after.st_mtime_ns):
            raise RuntimeError('direct Artisan config-set skipped normal update behavior')
        advisory = json.loads((self.private / 'configuration-advisory.json').read_text())
        if not advisory.get('valid'):
            raise RuntimeError('direct Artisan config-set no longer initializes and validates')
        results['direct_artisan_config_set_initializes'] = True
        return results

    def check_schedules(self):
        lock, fixture_bridge, execution_env = fixture_launcher(self.work / 'fixture-bin', self.app, self.php, self.bridge)
        execute([self.php, 'artisan', 'backups:guard'], cwd=self.app)
        execute([self.php, 'artisan', 'backups:config-set'], cwd=self.app, input=json.dumps({'job_lock_paths': json.dumps([str(lock)])}).encode())
        capture_cli = self.cli[:]
        capture_cli[capture_cli.index('--bridge') + 1] = fixture_bridge
        if self.args.slow_step_delay:
            print('Fixture slow step: delaying schedule writes for ' + str(self.args.slow_step_delay) + ' seconds', file=sys.stderr, flush=True)
            time.sleep(self.args.slow_step_delay)
            earlier_guard = json.loads((self.private / 'billing-guard.json').read_text())
            print('Fixture slow step: earlier billing guard age is ' + str(round(time.time() - earlier_guard['generated_at'], 1)) +
                  ' seconds', file=sys.stderr, flush=True)
        # Commission only the disposable fixture: real tick/observer receipts, fake host inventory.
        # Tick as Paymenter's scheduled event does; readiness ignores manual ticks.
        execute(capture_cli + ['tick', '--execute', '--scheduled'])
        execute([self.php, 'artisan', 'backups:observe'], cwd=self.app)
        for kind in ('full', 'database'):
            guarded_write(capture_cli, ['schedule', 'set', '--kind', kind], input=json.dumps({'frequency': 'weekly', 'time': '02:30', 'weekdays': [0, 2], 'timezone': 'UTC'}).encode())
            guarded_write(capture_cli, ['schedule', 'enable', '--kind', kind])
            guarded_write(capture_cli, ['schedule', 'disable', '--kind', kind])
            written = json.loads(execute(self.cli + ['schedule', 'show', '--kind', kind]))['schedules'][kind]
            if written['schedule'] != 'off' or written['weekdays'] != [0, 2] or written['time'] != '02:30':
                raise RuntimeError('native CLI schedule write did not persist for ' + kind)
        execute(self.cli + ['plan'])
        # Use one UTC minute throughout; retry if slow commands cross it.
        for _ in range(3):
            billing_now = time.time()
            seconds_left = 60 - billing_now % 60
            if seconds_left < 5:
                time.sleep(seconds_left)
                billing_now = time.time()
            minute_start = int(billing_now) // 60 * 60
            execute([self.php, CHECKER, self.app, 'billing', time.strftime('%H:%M', time.gmtime(minute_start))])
            current_guard = json.loads(execute([self.php, 'artisan', 'backups:guard'], cwd=self.app))
            current_plan = json.loads(execute(self.cli + ['plan']))
            if time.time() >= minute_start + 60:
                continue
            if minute_start not in current_guard['instants']:
                raise RuntimeError('billing guard omits current minute')
            if 'billing-window-protected' not in current_plan['admission_errors']:
                raise RuntimeError('current billing minute admits full hold')
            break
        else:
            raise RuntimeError('billing minute check repeatedly crossed minute boundary')
        # Keep the disposable app's real native billing time away from
        # this drill. The current-minute refusal above stays exercised.
        fixture_billing_time = time.strftime('%H:%M', time.gmtime(time.time() + 12 * 3600))
        execute([self.php, CHECKER, self.app, 'billing', fixture_billing_time])
        execute([self.php, 'artisan', 'backups:guard'], cwd=self.app)
        return capture_cli, execution_env

    def capture(self, capture_cli, execution_env):
        request = urllib.request.Request(self.native_url + '/paymenter/update', data=b'{}', headers={'Content-Type': 'application/json'})
        try:
            fixture_http().open(request, timeout=5)
            raise RuntimeError('native Livewire request missing CSRF accepted')
        except urllib.error.HTTPError as error:
            if error.code != 419:
                raise RuntimeError('unexpected native CSRF response: ' + str(error.code))
        # Incompressible fixture data makes the encrypted drill exercise
        # several upload parts rather than only small SQL documents.
        large_payload = self.app / 'isolated-restore-payload.bin'
        with large_payload.open('wb') as output:
            for _ in range(24):
                output.write(os.urandom(1024**2))
        large_payload.chmod(0o600)
        gateway = self.app / 'extensions/Gateways/DrillPay/DrillPay.php'
        gateway.parent.mkdir()
        gateway.write_text(DRILL_GATEWAY % json.dumps(str(self.ledger)))
        execute([self.php, CHECKER, self.app, 'due-service'])
        large_payload_sha256 = hashlib.sha256(large_payload.read_bytes()).hexdigest()
        guarded_write(capture_cli, ['run', '--execute', '--mode', 'full-quiesced'], env=execution_env, timeout=300)
        runs = list((self.private / 'runs').glob('*/journal.json'))
        journals = [json.loads(path.read_text()) for path in runs]
        successful = [journal for journal in journals if journal.get('local_complete')]
        if len(successful) != 1:
            raise RuntimeError('full native checkpoint incomplete: ' + str(journals))
        if not successful[0].get('updates'):
            raise RuntimeError('the backup does not record which updates its database had')
        return successful[0], large_payload_sha256

    def check_export(self, run):
        forbidden_export = self.work / 'additional-site-public' / 'forbidden-recovery-kit'
        denied_export = subprocess.run(self.cli + ['export', run['run_id'], '--output', str(forbidden_export)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=child_environment())
        if denied_export.returncode == 0 or forbidden_export.exists():
            raise RuntimeError('offline export ignores native GUI document-root policy')
        inspected = execute(self.cli + ['verify', run['run_id'], '--show'])
        fake_auth_hash = hashlib.sha1(hashlib.sha1(b'paymenter-fixture-password').digest()).hexdigest().upper().encode()
        if fake_auth_hash in inspected or b'paymenter-fixture-password' in inspected:
            raise RuntimeError('native manifest leaks SHOW GRANTS authentication hash')

    def encrypted_restore(self, run, sock, large_payload_sha256):
        """Restore from only the three uploaded files and the recovery key, with the shipped command."""
        uploaded = json.loads(execute([sys.executable, '-I', ROOT / 'tools/native_encrypted_restore.py',
            '--work', self.work, '--php', self.php, '--run', run['run_id'], '--gpg-writer', self.args.gpg_writer], timeout=600))
        tool = self.work / 'downloaded-tool'
        tool.mkdir()
        for name in ('restore.py', 'verify_recovery.py'):
            shutil.copyfile(self.app / 'extensions/Others/Backups/runtime' / name, tool / name)
        parent = self.work / 'restored'
        parent.mkdir()
        restored = parent / 'app'
        sql = ['mariadb', '--no-defaults', '--socket=' + require_maria_socket_path(sock), '-uroot', '-N', '-e']
        dump = ['mariadb-dump', '--no-defaults', '--socket=' + sock, '-uroot', '--skip-dump-date', '--skip-extended-insert']
        # The command looks for `gpg`, so that name has to run exactly the chosen one.
        reader = self.work / 'gpg-reader'
        reader.mkdir()
        (reader / 'gpg').write_text(f'#!/bin/sh\nexec {shlex.quote(os.path.abspath(self.args.gpg_reader))} "$@"\n')
        (reader / 'gpg').chmod(0o755)
        environment = {'PATH': f"{reader}:{child_environment()['PATH']}"}
        def charges():
            return self.ledger.read_text().count('charged') if self.ledger.exists() else 0
        # The old shop charges the renewal after the backup, so the backup still has it as due.
        # Its last step looks for updates, which fails without a network.
        subprocess.run([self.php, 'artisan', 'app:cron-job'], cwd=self.app, capture_output=True, timeout=120, env=child_environment())
        if charges() != 1:
            raise RuntimeError('the live shop did not charge the due service once')
        live = execute(dump + ['paymenter_fixture']), (self.app / '.env').read_bytes()
        # The live shop's own database is refused, and the command asks again.
        account = ['paymenter_fixture_user', 'paymenter-fixture-password']
        answers = [json.loads(pathlib.Path(uploaded['recovery_key']).read_text())['secret'],
                   sock, 'paymenter_fixture', *account, sock, 'paymenter_restore', *account]
        said = subprocess.run([sys.executable, '-I', str(tool / 'restore.py'), uploaded['encrypted_backup'], '--to', str(restored), '--php', self.php],
                              input='\n'.join(answers).encode() + b'\n', capture_output=True, timeout=300, env=child_environment(environment))
        if said.returncode or b"paymenter_fixture isn't empty" not in said.stderr:
            raise RuntimeError('restore command: ' + said.stdout.decode()[-2000:] + said.stderr.decode()[-2000:])
        if live != (execute(dump + ['paymenter_fixture']), (self.app / '.env').read_bytes()):
            raise RuntimeError('the restore changed the live shop')
        if hashlib.sha256((restored / 'isolated-restore-payload.bin').read_bytes()).hexdigest() != large_payload_sha256:
            raise RuntimeError('large encrypted restore payload differs')
        settings = parent / 'app.env'
        if 'APP_KEY=' + self.app_key not in settings.read_text() or self.app_key in (restored / '.env').read_text():
            raise RuntimeError('APP_KEY must be kept, and out of reach while the copy is closed')

        # Work that is due: a waiting task, a renewal and Paymenter's daily run.
        execute(sql + ["INSERT INTO paymenter_restore.jobs (queue,payload,attempts,available_at,created_at) VALUES ('default','{}',0,0,0)"])
        contents, artisan = lambda: execute(dump + ['paymenter_restore']), [self.php, 'artisan']
        def run(*commands):
            for command in commands:
                subprocess.run([self.php, *command], cwd=restored, capture_output=True, timeout=120, env=child_environment())
            return contents()
        sign_in = [CHECKER, restored, 'sign-in']
        everything = ['artisan', 'app:cron-job'], ['artisan', 'schedule:run'], ['artisan', 'queue:work', '--force', '--stop-when-empty']
        ordinary = ['artisan', 'schedule:run'], ['artisan', 'queue:work', '--once', '--sleep=0']
        closed = contents()
        if run(sign_in, *everything) != closed or charges() != 1:
            raise RuntimeError('a closed copy did work')

        # With its settings, the copy is still in maintenance mode: its cron job, worker and visitors wait.
        settings.rename(restored / '.env')
        restored_results = json.loads(execute([self.php, CHECKER, restored, 'restore']))
        if b'Pending' in execute([*artisan, 'migrate:status'], cwd=restored):
            raise RuntimeError('restored native migration pending')
        if run(*ordinary) != closed:
            raise RuntimeError('an unopened copy did work')
        self.check_private_link(restored, said.stdout.decode())
        # Signing in queues a real email. Nothing sends it until the copy is open, and --next counts it.
        def queued():
            return execute(sql + ["SELECT IFNULL(JSON_UNQUOTE(JSON_EXTRACT(payload,'$.displayName')),'') FROM paymenter_restore.jobs ORDER BY id"]).decode().splitlines()
        def said_next():
            return execute([sys.executable, '-I', tool / 'restore.py', '--next', restored, '--php', self.php]).decode()
        if queued() != [''] or 'Queued tasks: 1 (1 without a name)' not in said_next() or 'due within 7 days or overdue: 1' not in said_next():
            raise RuntimeError('restore.py --next does not say what is due: ' + said_next())
        signed_in = run(sign_in)
        waiting = queued()
        if not any(name.endswith('Mail') for name in waiting):
            raise RuntimeError('signing in queued no email, so the next check proves nothing: ' + str(waiting))
        if run(*ordinary) != signed_in or queued() != waiting:
            raise RuntimeError('the unopened copy did work after a sign-in')
        if f'Queued tasks: {len(waiting)} (' not in said_next() or contents() != signed_in:
            raise RuntimeError('restore.py --next missed the email or changed the copy: ' + said_next())
        def latest_invoice():
            return next(line for line in said_next().splitlines() if 'Newest invoice:' in line)
        original_invoice = latest_invoice()
        # The danger is real: Paymenter's daily run would charge the renewal again.
        run(['artisan', 'app:cron-job'])
        if charges() != 2:
            raise RuntimeError('a forgotten renewal was not charged again, so the next check proves nothing')
        # Match the invoice actually charged, including shops that display its ID instead of a number.
        renewal = execute(sql + ["SELECT COALESCE(NULLIF(i.number, ''), CONCAT('#', i.id)) "
                                 "FROM paymenter_restore.invoice_transactions t JOIN paymenter_restore.invoices i ON i.id=t.invoice_id "
                                 "ORDER BY t.id DESC LIMIT 1"]).decode().strip()
        current_invoice = latest_invoice()
        if not renewal or current_invoice == original_invoice or not current_invoice.strip().startswith(f'Newest invoice: {renewal}, '):
            raise RuntimeError('restore.py --next does not see the newest records: ' + said_next())
        # A payment the backup caught halfway matches the provider's by ID and amount, and its invoice is still unpaid.
        def unpaid(status):
            execute(sql + [f"UPDATE paymenter_restore.invoice_transactions SET transaction_id='drill-payment', status='{status}'; UPDATE paymenter_restore.invoices SET status='pending'"])
            said = said_next()
            return 'drill-payment' in said, re.findall(r'\d+', next(line for line in said.splitlines() if 'Unpaid invoices' in line))
        invoices, paid = execute(sql + ['SELECT (SELECT COUNT(*) FROM paymenter_restore.invoices), (SELECT COUNT(DISTINCT invoice_id) FROM paymenter_restore.invoice_transactions)']).decode().split()
        if paid == '0' or unpaid('succeeded') != (True, [invoices]) or unpaid('processing') != (False, [invoices, paid]):
            raise RuntimeError('restore.py --next takes an unfinished payment for a completed one: ' + said_next())
        self.ledger.write_text('charged 10\n')
        execute(sql[:-2] + ['paymenter_restore'], input=closed)
        # Once the renewal is accounted for, the opened shop does its other work and never charges it again.
        execute([self.php, CHECKER, restored, 'account-for-renewal'])
        execute([*artisan, 'up'], cwd=restored)
        before = contents()
        if run(*everything) == before or execute(sql + ['SELECT COUNT(*) FROM paymenter_restore.jobs']).strip() != b'0':
            raise RuntimeError('the opened shop did no work')
        if charges() != 1:
            raise RuntimeError('a renewal that was accounted for was charged again')
        self.second_restore(tool / 'restore.py', restored, account, sock, sql)
        return uploaded, restored_results, uploaded['original_checkpoint_sha256']

    def check_private_link(self, restored, said):
        """Maintenance mode turns everyone away, except whoever has the link the command printed."""
        link = next(line for line in said.splitlines() if line.startswith('   ' + self.native_url + '/')).strip()
        local = 'http://127.0.0.1:' + str(port())
        jar = urllib.request.HTTPCookieProcessor()
        owner = urllib.request.build_opener(urllib.request.ProxyHandler({}), jar, NoRedirect())
        def status(opener, address, **options):
            try:
                return opener.open(urllib.request.Request(address, **options), timeout=20).status
            except urllib.error.HTTPError as error:
                return error.code
        with http_server(restored, self.php, int(local.rsplit(':', 1)[1]), self.work, closed=True):
            if [status(fixture_http(), local + '/login'), status(fixture_http(), local + '/webhook', data=b'{}')] != [503, 503]:
                raise RuntimeError('the unopened copy answered visitors')
            if status(owner, link.replace(self.native_url, local)) != 302 or status(owner, local + '/login') != 200:
                raise RuntimeError('the private link does not get past maintenance mode')

    def second_restore(self, tool, shop, account, sock, sql):
        """The restored shop backs itself up like any other, now with a table prefix, and its exported kit restores too."""
        tables = execute(sql + ["SELECT table_name FROM information_schema.tables WHERE table_schema='paymenter_restore'"]).decode().split()
        execute(sql + ['RENAME TABLE ' + ', '.join(f'paymenter_restore.`{name}` TO paymenter_restore.`shop_{name}`' for name in tables)])
        database = shop / 'config/database.php'
        database.write_text(database.read_text().replace("'prefix' => ''", "'prefix' => 'shop_'"))
        private, bridge = shop.with_name('app-backups-private'), shop / 'extensions/Others/Backups/bridge.php'
        _, seen, environment = fixture_launcher(self.work / 'second-bin', shop, self.php, bridge)
        cli = [sys.executable, '-I', '-B', shop / 'extensions/Others/Backups/runtime/cli.py',
               '--app', shop, '--private-root', private, '--bridge', seen, '--php', self.php]
        execute([self.php, 'artisan', 'backups:guard'], cwd=shop)
        execute(cli + ['tick', '--execute', '--scheduled'], env=environment)
        guarded_write(cli, ['run', '--execute', '--mode', 'full-quiesced'], env=environment, timeout=300)
        journal, = (json.loads(path.read_text()) for path in (private / 'runs').glob('*/journal.json'))
        if not journal.get('updates'):
            raise RuntimeError('the backup of a shop with a table prefix does not record which updates its database had')
        kit, again = self.work / 'kit', shop.with_name('again')
        execute(cli + ['export', journal['run_id'], '--output', kit], env=environment)
        command = [sys.executable, '-I', tool, kit / 'backup.tar.gz', '--database', kit / 'backup.tar.gz', '--to', again, '--php', self.php]
        answers = '\n'.join([sock, 'paymenter_again', *account]).encode() + b'\n'
        # An event left in a database without tables would run in the copy's data.
        execute(sql + ["GRANT EVENT ON paymenter_again.* TO 'paymenter_fixture_user'@'localhost'; CREATE EVENT paymenter_again.leftover ON SCHEDULE EVERY 1 YEAR DO DO 1"])
        refused = subprocess.run(list(map(str, command)), input=answers, capture_output=True, timeout=300, env=child_environment())
        if refused.returncode != 1 or b"paymenter_again isn't empty" not in refused.stderr or again.exists():
            raise RuntimeError('a database with an event was not refused: ' + refused.stderr.decode()[-2000:])
        execute(sql + ['DROP EVENT paymenter_again.leftover'])
        said = execute(command, input=answers, timeout=300).decode()
        if "isn't beside" in said or "can't be" in said:
            raise RuntimeError('the kit of a shop with a table prefix did not restore whole: ' + said)
        again.with_name('again.env').rename(again / '.env')
        execute([self.php, CHECKER, again, 'restore'])
        if execute(sql + ["SELECT value FROM paymenter_again.shop_settings WHERE `key`='private_root'"]).decode().strip() != str(again) + '-backups-private':
            raise RuntimeError('the copy still has the backup folder of the shop it came from')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--release', required=True)
    parser.add_argument('--archive')
    parser.add_argument('--php', default=shutil.which('php'))
    parser.add_argument('--composer', help=argparse.SUPPRESS)  # Accepted for older callers. Stock already includes vendor.
    parser.add_argument('--all-tests', action='store_true', help='Run every unit test against the pinned app first')
    parser.add_argument('--keep', action='store_true')
    parser.add_argument('--gpg-writer', default='/usr/bin/gpg')
    parser.add_argument('--gpg-reader', default='/usr/bin/gpg')
    parser.add_argument('--skip-restore', action='store_true', help='Adapter development only; does not complete release checks')
    parser.add_argument('--slow-step-delay', type=int, default=0, metavar='SECONDS',
                        help='Pause before the schedule drill to exercise expiry of the earlier billing guard')
    args = parser.parse_args()
    if not os.path.isfile(args.gpg_reader) or not os.access(args.gpg_reader, os.X_OK):
        parser.error('--gpg-reader must be the path of a program')
    if args.slow_step_delay < 0:
        parser.error('--slow-step-delay must be nonnegative')
    workbase = private_work_directory('paymenter-backups-native-')
    work = private_work_directory('native-integration-', workbase)
    # This regression runs every full drill under deliberately hostile parent
    # configuration. Its socket/cache paths are inside this disposable workroot,
    # so even a broken boundary cannot connect to an existing database or cache.
    hostile = {
        'DB_URL': 'mysql://forbidden:forbidden@localhost/inherited_do_not_use?' + urllib.parse.urlencode({'unix_socket': str(work / 'never-a-database.sock')}),
        'DB_DATABASE': 'inherited_do_not_use',
        'DB_SOCKET': str(work / 'never-a-database.sock'),
        'DB_HOST': 'inherited.invalid',
        'DB_USERNAME': 'inherited_do_not_use',
        'DB_PASSWORD': 'INHERITED-SECRET-CANARY',
        'APP_ENV': 'production',
        'APP_KEY': 'INHERITED-INVALID-KEY-CANARY',
        'APP_URL': 'http://127.0.0.1:1',
        'APP_TIMEZONE': 'Pacific/Honolulu',
        'APP_CONFIG_CACHE': str(work / 'forbidden-config-cache.php'),
        'APP_ROUTES_CACHE': str(work / 'forbidden-routes-cache.php'),
        'MYSQL_PWD': 'INHERITED-MYSQL-PASSWORD-CANARY',
        'MYSQL_HOME': str(work / 'forbidden-mysql-config'),
        'MYSQL_UNIX_PORT': str(work / 'never-a-database.sock'),
        'CACHE_STORE': 'redis',
        'QUEUE_CONNECTION': 'redis',
        'SESSION_DRIVER': 'redis',
    }
    previous_environment = {key: os.environ.get(key) for key in hostile}
    os.environ.update(hostile)
    try:
        with step('Prepare stock app'):
            stock = pathlib.Path(args.archive).resolve() if args.archive else workbase / ARCHIVE
            app = fetch(work / 'app', stock)
            original = hashes(app)
        with contextlib.ExitStack() as stack:
            # Three apps and two databases, so the three groups cannot disturb each other.
            with ThreadPoolExecutor(max_workers=2) as pool:
                units = pool.submit(installed_tests, stock, workbase / 'units-app', args.php, args.all_tests)
                pages = None if args.skip_restore else pool.submit(admin_contracts, args.release, args.php, workbase, stock)
                with step('Install and upgrade'):
                    sock, db_port = stack.enter_context(maria(work))
                    drill = NativeDrill(args, work, app)
                    visibility, open_basedir_results, release_sha256 = drill.install(sock)
                with step('Settings checks'):
                    results = drill.check_settings(db_port)
            units.result()
            if pages is not None:
                contracts = pages.result()
            with step('Schedule and billing checks'):
                capture_cli, execution_env = drill.check_schedules()
                if hashes(app) != original:
                    raise RuntimeError('native application source/Composer changed')
            if args.skip_restore:
                print(json.dumps({'database_visibility': visibility, 'adapter_checks': results, 'restore': 'explicitly skipped', 'fixture': str(work)}))
                return
            with contextlib.ExitStack() as server:
                with step('Full capture'):
                    server.enter_context(http_server(app, args.php, drill.http_port, work))
                    run, payload_digest = drill.capture(capture_cli, execution_env)
                with step('Admin history'):
                    # Database captures need the same launcher proof as the full capture.
                    results['admin_history'] = admin_history(args, app, CHECKER, capture_cli, drill.private,
                                                             run, drill.native_url, work)
            with step('Export and manifest checks'):
                drill.check_export(run)
            with step('Encrypted restore'):
                encrypted_restore, restored_results, archive_sha256 = drill.encrypted_restore(run, sock, payload_digest)
                if hashes(app) != original:
                    raise RuntimeError('native source changed during capture')
                if (work / 'forbidden-config-cache.php').exists() or (work / 'forbidden-routes-cache.php').exists():
                    raise RuntimeError('inherited APP cache path was used')
            result = {
                'hostile_parent_environment_ignored': True, 'database_visibility': visibility,
                'adapter_checks': results, 'open_basedir': open_basedir_results, 'restore': restored_results,
                'encrypted_restore': encrypted_restore, 'full_artifact_sha256': archive_sha256,
                'release_sha256': release_sha256, 'native_login': True, 'native_migrations': 'no pending',
                'native_source_unchanged': True, 'admin_contracts': contracts,
            }
            (work / 'native-integration-last.json').write_text(json.dumps(result, indent=2) + '\n')
            print(json.dumps(result))
    finally:
        for key, previous in previous_environment.items():
            if previous is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = previous
        if not args.keep:
            shutil.rmtree(work)
            shutil.rmtree(workbase)


if __name__ == '__main__':
    main()
