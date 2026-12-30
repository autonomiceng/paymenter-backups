#!/usr/bin/env python3
"""Restore a backup into a new folder and its own new, empty database, as a closed copy.

  restore.py BACKUP --to FOLDER
  restore.py --next FOLDER

BACKUP is a full .tar.gz, or a .tar.gz.gpg from S3 with its .recovery.json.gpg and .manifest.json beside it.

A closed copy has no database, app key or passwords in its .env, so no cron job, worker or command can
charge, renew or send anything from it. Its real settings wait in FOLDER.env. The copy is also in
maintenance mode, and stays in it once you give it the settings: what happened after the backup has to be
accounted for first. The command ends with those steps and never does them itself. --next only reads: it
says again what would run once the copy is open.

Needs Python 3.10+, the shop's PHP, GNU tar, the MariaDB client, and GnuPG for a backup from S3. It never
needs the old shop.
"""
import argparse
import contextlib
import datetime
import fcntl
import getpass
import json
import os
import pathlib
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import zlib

sys.dont_write_bytecode = True
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import verify_recovery as recovery

WEB_ROOTS = ("public", "public_html", "httpdocs", "httpsdocs", "htdocs", "wwwroot")
CLOSED_ENV = """# Closed by restore.py. The real settings are in the .env file beside this folder.
APP_KEY=
DB_CONNECTION=mariadb
DB_HOST=closed.invalid
DB_DATABASE=closed
DB_USERNAME=closed
DB_PASSWORD=closed
CACHE_STORE=file
SESSION_DRIVER=file
QUEUE_CONNECTION=database
"""
# Redis isn't in the backup, and on the same server the copy would share the old shop's.
STORES = {"CACHE_STORE": "file", "SESSION_DRIVER": "file", "QUEUE_CONNECTION": "database", "APP_MAINTENANCE_DRIVER": "file"}
HANDOVER = """
Restored to {target}
{contents}
The copy is closed: nothing in it can reach the database, a payment provider or a mail server.

To make it the shop, in this order:
1. Stop the old shop everywhere: its cron job, its queue worker and its website.
2. Give the copy its settings:  mv {folder}.env {folder}/.env
3. Point the shop's web address at {target}/public, with PHP running as {user}.
   First, if PHP-FPM, a service or a container sets DB_ values, APP_KEY, or the cache, session or queue
   driver, remove them for the copy. They win over its .env.
4. This private link gets you past maintenance mode. Sign in:
   {address}/{secret}
   In Backups, Settings, the data folder must be {private}
   If it's another one, the shop still uses the old database. Stop here.
5. Account for what came later. The copy ends at {end}.
   Keep the shop closed, with no cron job or queue worker, until you have accounted for every order,
   payment, refund, cancellation and renewal since shortly before then. Compare each with the copy
   first, and add only what is missing. If you can't, leave it closed and ask for help.
   What to compare, and where to look: {guide}
   To see again what is newest and open in it:  {next}
6. Only then open it:  cd {folder} && {php} artisan up
   Then start one cron job and one queue worker there. Write both new: the old ones run the old shop.
7. In the admin area, check that the cron job ran. Then set up Backups again: its schedules and
   S3 uploads are off.
"""
GUIDE = "https://github.com/autonomiceng/paymenter-backups/blob/main/docs/RECOVERY.md#account-for-what-came-later"


class Stop(Exception):
    """A sentence for the person restoring."""


def ask(label, default=""):
    return input(label + (f" [{default}]" if default else "") + ": ").strip() or default


def ask_secret(label):
    if sys.stdin.isatty():
        return getpass.getpass(label + ": ")
    line = sys.stdin.readline()
    if not line:
        raise EOFError
    return line.rstrip("\n")


def when(manifest):
    return datetime.datetime.fromtimestamp(manifest["created_at"], datetime.timezone.utc).strftime("%b %d, %Y, %H:%M UTC")


def program(package, *names):
    found = next(filter(None, map(shutil.which, names)), None)
    if found is None:
        raise Stop(f"{package} isn't installed on this server.")
    return found


def last_line(data):
    return (data.decode(errors="replace").strip().splitlines() or ["no message"])[-1][:300]


def need_space(folder, size):
    free = shutil.disk_usage(folder).free
    if free < size * 1.05:
        raise Stop(f"{folder} has {free >> 20} MiB free. This needs about {int(size * 1.05) >> 20} MiB.")


# The backup

def decrypt(source, target, secret):
    """Accept only a complete AES-256 decryption; GnuPG can write output before it finds damage."""
    gpg = program("GnuPG", "gpg")
    # A short path: the agent's socket has a length limit.
    home = tempfile.mkdtemp(prefix="gpg-")
    try:
        with tempfile.TemporaryFile() as status:
            result = subprocess.run([gpg, "--no-options", "--homedir", home, "--batch", "--pinentry-mode", "loopback", "--no-symkey-cache",
                                     "--rfc4880", "--passphrase-fd", "0", "--status-fd", str(status.fileno()), "--output", str(target),
                                     "--decrypt", str(source)], input=secret.encode() + b"\n", pass_fds=(status.fileno(),), capture_output=True)
            status.seek(0)
            tokens = [line.split()[1:] for line in status.read().splitlines() if line.startswith(b"[GNUPG:] ")]
    finally:
        for action in (["--kill", "gpg-agent"], ["--remove-socketdir"]):
            with contextlib.suppress(OSError):
                subprocess.run([shutil.which("gpgconf") or "gpgconf", "--homedir", home, *action], capture_output=True)
        shutil.rmtree(home, ignore_errors=True)
    names = {token[0] for token in tokens if token}
    infos = [token[1:] for token in tokens if token and token[0] == b"DECRYPTION_INFO"]
    if (result.returncode or not {b"DECRYPTION_OKAY", b"END_DECRYPTION"} <= names or {b"BADMDC", b"ERRMDC", b"NODATA"} & names
            or not infos or any(info[:2] != [b"2", b"9"] or len(info) > 2 and info[2] != b"0" for info in infos)):
        raise Stop(f"{source.name} can't be decrypted. Check the recovery key. Each backup needs the key it was made with.")


def checked(path, scratch, keys):
    """Return the readable archive and its manifest once every byte matched."""
    path = pathlib.Path(path)
    if not path.is_file():
        raise Stop(f"{path} isn't there.")
    try:
        if path.name.endswith(".gpg"):
            return checked_encrypted(path, scratch, keys)
        with tarfile.open(path) as archive:
            inside = next((member for member in archive if member.name.removeprefix("./") == "manifest.json"), None)
            recovery.require(inside is not None and inside.size <= recovery.MANIFEST_LIMIT)
            manifest = recovery.decode(archive.extractfile(inside).read())
        beside = path.with_name(path.name.removesuffix(".tar.gz") + ".manifest.json")
        if path.name == "backup.tar.gz" and not beside.is_file():
            beside = path.with_name("manifest.json")  # The names in an exported kit.
        outer = json.loads(beside.read_text())["archive"] if beside.is_file() else {"sha256": "0" * 64, "size": path.stat().st_size}
        recovery.manifest_schema({**manifest, "archive": outer}, manifest["run_id"], manifest["installation_uuid"])
        with recovery.file_reader(path) as stream:
            if beside.is_file():
                recovery.check_bytes(stream, outer)
            else:
                print(f"{beside.name} isn't beside the backup, so it's checked only against itself.")
            recovery.check_archive(stream, manifest)
        return path, manifest
    except EOFError:
        raise Stop(f"{path.name} ends too early: the download isn't complete. Download it again.") from None
    except (recovery.VerificationError, tarfile.TarError, zlib.error, ValueError, KeyError, TypeError):
        raise Stop(f"{path.name} is damaged, or isn't a backup made by Backups. Download it again or use another one.") from None


def checked_encrypted(path, scratch, keys):
    base = path.name.removesuffix(".tar.gz.gpg")
    described, sealed = path.with_name(base + ".manifest.json"), path.with_name(base + ".recovery.json.gpg")
    for needed in (described, sealed):
        if not needed.is_file():
            raise Stop(f"{needed.name} isn't beside the backup. Get all three files of this backup from S3.")
    recovery.verify(argparse.Namespace(descriptor=described, archive_ciphertext=path, recovery_ciphertext=sealed, recovery=None, archive=None))
    fingerprint = recovery.read_document(described, recovery.DESCRIPTOR_LIMIT)["key"]["value"]
    if fingerprint not in keys:
        keys[fingerprint] = ask_secret(f"Recovery key {fingerprint[:16]}")
    need_space(scratch, path.stat().st_size)
    opened, plain = scratch / (base + ".recovery.json"), scratch / (base + ".tar.gz")
    decrypt(sealed, opened, keys[fingerprint])
    decrypt(path, plain, keys[fingerprint])
    recovery.verify(argparse.Namespace(descriptor=described, archive_ciphertext=path, recovery_ciphertext=sealed, recovery=opened, archive=plain))
    return plain, recovery.read_document(opened, recovery.DOCUMENT_LIMIT)["manifest"]


@contextlib.contextmanager
def payload(archive, name):
    with tarfile.open(archive) as outer:
        yield outer.extractfile(next(member for member in outer if member.name.removeprefix("./") == name))


def updates(archive, prefix):
    """The database changes that Paymenter and its extensions had made when this backup ran."""
    names, inside, start = set(), False, f"INSERT INTO `{prefix}migrations` ".encode()
    with payload(archive, "database.sql") as dump:
        for line in dump:
            inside = inside or line.startswith(start)
            if inside:
                names.update(re.findall(rb"\(\d+,'([^']+)',\d+\)", line))
                inside = not line.rstrip().endswith(b";")
    if not names:
        raise Stop(f"{archive.name} doesn't say which updates it holds, so nothing shows that these two backups fit. Restore a full backup without --database.")
    return names


def unpack(archive, folder):
    """Return the unpacked app, with every link inside it."""
    folder.mkdir()
    with payload(archive, "app.tar") as stream, tempfile.TemporaryFile() as errors:
        tar = subprocess.Popen(["tar", "--acls", "--xattrs", "-xpf", "-", "-C", str(folder)], stdin=subprocess.PIPE, stderr=errors)
        with contextlib.suppress(BrokenPipeError):
            shutil.copyfileobj(stream, tar.stdin, recovery.CHUNK)
        with contextlib.suppress(BrokenPipeError):
            tar.stdin.close()
        if tar.wait():
            errors.seek(max(0, errors.seek(0, 2) - 4096))
            raise Stop("Unpacking failed: " + last_line(errors.read()))
    app = folder if (folder / "artisan").is_file() else next((path.parent for path in folder.glob("*/artisan")), folder)
    if not (app / "artisan").is_file() or not (app / ".env").is_file() or (app / ".env").is_symlink():
        raise Stop("This backup has no Paymenter folder with an .env file in it.")
    for parent, folders, files in os.walk(app):
        for link in (pathlib.Path(parent, name) for name in folders + files if os.path.islink(os.path.join(parent, name))):
            goal = pathlib.Path(os.readlink(link))
            if goal.is_absolute():
                # It named a place in the old folder. The same place in the copy is the longest ending that exists here.
                inside = next((app.joinpath(*goal.parts[start:]) for start in range(1, len(goal.parts))
                               if os.path.lexists(app.joinpath(*goal.parts[start:]))), None)
                if inside is None:
                    raise Stop(f"{link.relative_to(app)} links to {goal}, which isn't in this backup.")
                link.unlink()
                link.symlink_to(os.path.relpath(inside, link.parent))
            if not pathlib.Path(os.path.normpath(link.parent.resolve() / os.readlink(link))).is_relative_to(app.resolve()):
                raise Stop(f"{link.relative_to(app)} links to {goal}, outside the copy.")
    return app


# Settings and the database

def ask_copy(php, app, code, *arguments):
    """Let the copy's own code read its files, so they mean what Paymenter sees."""
    code = 'require $argv[1]."/vendor/autoload.php"; ' + code + ' echo "\\n".json_encode($answer, JSON_THROW_ON_ERROR);'
    try:
        result = subprocess.run([php, "-d", "display_errors=stderr", "-d", "error_reporting=1", "-r", code, str(app), *map(str, arguments)],
                                capture_output=True, env={"PATH": os.environ.get("PATH", os.defpath)})
    except FileNotFoundError:
        raise Stop(f"{php} isn't on this server. Name the shop's PHP with --php.") from None
    if result.returncode:
        raise Stop(f"{php} can't run this Paymenter. Name the shop's PHP with --php. It said: {last_line(result.stderr or result.stdout)}")
    return json.loads(result.stdout.splitlines()[-1])


def dotenv(php, app, path):
    return ask_copy(php, app, "$answer = Dotenv\\Dotenv::parse(file_get_contents($argv[2]));", path)


def table_prefix(php, app, path, connection):
    """Paymenter keeps it in a file of its own, which may read it from .env."""
    return ask_copy(php, app, "foreach (Dotenv\\Dotenv::parse(file_get_contents($argv[2])) as $key => $value) { $_SERVER[$key] = $value; } "
                    'new Illuminate\\Foundation\\Application($argv[1]); $all = require $argv[1]."/config/database.php"; '
                    '$answer = $all["connections"][$argv[3]]["prefix"] ?? "";', path, connection)


def write_env(source, target, changes):
    """Replace every line of these keys, so an earlier or later duplicate can't win."""
    names = "|".join([*changes, "DB_URL", "DATABASE_URL"])
    kept = re.sub(rf"^[ \t]*(?:export[ \t]+)?(?:{names})[ \t]*=.*\n?", "", source.read_text(), flags=re.M).rstrip("\n")
    target.write_text(kept + "\n" + "".join(f'{key}="' + re.sub(r'([\\"$])', r"\\\1", value) + '"\n' for key, value in changes.items()))


def text(value):
    return "CONVERT(X'" + value.encode().hex() + "' USING utf8mb4)"


class Database:
    def __init__(self, env, folder, prefix):
        self.name, self.prefix = env["DB_DATABASE"], prefix
        self.tool = program("The MariaDB client", "mariadb", "mysql")
        place = {"socket": env["DB_SOCKET"]} if env["DB_SOCKET"] else {"host": env["DB_HOST"], "port": env["DB_PORT"]}
        # The password stays out of the process list.
        self.options = pathlib.Path(folder) / "client.cnf"
        self.options.touch(0o600)
        self.options.write_text("[client]\n" + "".join(
            f'{key}="' + value.replace("\\", "\\\\").replace('"', '\\"') + '"\n'
            for key, value in {**place, "user": env["DB_USERNAME"], "password": env["DB_PASSWORD"]}.items()))

    def run(self, sql="", source=None):
        with tempfile.TemporaryFile() as errors:
            client = subprocess.Popen([self.tool, f"--defaults-file={self.options}", "--default-character-set=utf8mb4", "-N", "-B", self.name],
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors)
            with contextlib.suppress(BrokenPipeError):
                shutil.copyfileobj(source, client.stdin, recovery.CHUNK) if source else client.stdin.write(sql.encode())
            with contextlib.suppress(BrokenPipeError):
                client.stdin.close()
            output = client.stdout.read()
            client.stdout.close()
            if client.wait():
                errors.seek(0)
                raise Stop("The database refused: " + last_line(errors.read(65536)))
            return output.decode().strip()


def ask_database(old, folder, prefix):
    """Ask until the answers lead to an empty database this user can fill."""
    port = old.get("DB_PORT") or "3306"
    usual = old.get("DB_SOCKET") or (old.get("DB_HOST") or "localhost") + ("" if port == "3306" else ":" + port)
    while True:
        print("\nThe copy's own new, empty database:")
        where = ask("Host, host:port or socket path", usual)
        host, _, port = where.partition(":")
        env = {"DB_CONNECTION": old.get("DB_CONNECTION") or "mariadb", "DB_HOST": "localhost" if where.startswith("/") else host,
               "DB_PORT": port or "3306", "DB_SOCKET": where if where.startswith("/") else "",
               "DB_DATABASE": ask("Database name"), "DB_USERNAME": ask("User"), "DB_PASSWORD": ask_secret("Password")}
        try:
            database = Database(env, folder, prefix)
            # The same kinds of objects a backup looks for. An old event would run in the copy's data.
            found = database.run(" UNION ALL ".join(f"SELECT '{kind}', COUNT(*) FROM information_schema.{kind} WHERE {schema}_schema=DATABASE()" for kind, schema in
                                                    (("tables", "table"), ("routines", "routine"), ("events", "event"), ("triggers", "trigger"))) + ";")
            found = [line.replace("\t", ": ") for line in found.splitlines() if not line.endswith("\t0")]
            if found:
                raise Stop(f"{database.name} isn't empty ({', '.join(found)}). It may be the shop's database, or left from a restore that didn't finish. Use a new one.")
            database.run("CREATE TABLE restore_check (id INT) ENGINE=InnoDB;")
            try:
                database.run("LOCK TABLES restore_check WRITE; UNLOCK TABLES;")
            finally:
                database.run("DROP TABLE restore_check;")
            return env, database
        except Stop as stop:
            print(f"\n{stop}", file=sys.stderr)


def import_database(database, archive, private):
    """Fill the database and let go of the old shop's backup settings and folders."""
    with payload(archive, "database.sql") as source:
        database.run(source=source)
    mine = f"settingable_type LIKE '%Extension' AND settingable_id IN (SELECT id FROM {database.prefix}extensions WHERE extension='Backups')"
    for name, value in {"full_schedule": "off", "database_schedule": "off", "upload_s3": "0", "keep_local": "1", "local_path": "",
                        "job_lock_paths": "[]", "private_root": str(private)}.items():
        database.run(f"UPDATE {database.prefix}settings SET value={text(value)} WHERE `key`='{name}' AND {mine};")


def contents(database):
    """The newest records, to compare with what happened since, and what is open for the cron job and queue. Only reads."""
    prefix = database.prefix
    def newest(table, name="NULL", only="TRUE"):
        return database.run(f"SELECT CONCAT(IFNULL(NULLIF({name},''),CONCAT('#',id)),', ',DATE_FORMAT(created_at,'%b %d, %Y')) FROM {prefix}{table} WHERE {only} ORDER BY id DESC LIMIT 1;") or "none"
    def completed():
        # Paymenter also keeps payments that failed or are still processing. Before it had this column, it kept only completed ones.
        known = database.run(f"SELECT COUNT(*) FROM information_schema.columns WHERE table_schema=DATABASE() AND table_name='{prefix}invoice_transactions' AND column_name='status';")
        return "TRUE" if known == "0" else "status='succeeded'"
    lines = []
    try:
        lines += [f"  Newest order: {newest('orders')}", f"  Newest invoice: {newest('invoices', 'number')}",
                  f"  Newest completed payment: {newest('invoice_transactions', 'transaction_id', completed())}", f"  Newest cancellation: {newest('service_cancellations')}"]
    except Stop as stop:
        lines = [f"  The newest records can't be read. {stop}"]
    lines.append("Open in it, besides what extensions keep themselves, such as domains. The cron job and queue worker go through\nthese. They may act on one or pass it over:")
    try:
        days = database.run(f"SELECT value FROM {prefix}settings WHERE `key`='cronjob_invoice' AND settingable_type IS NULL;")
        days = int(days) if days.isdigit() else 7
        due, unpaid = database.run(f"SELECT (SELECT COUNT(*) FROM {prefix}services WHERE status IN ('active','suspended') AND "
                                   f"expires_at < NOW() + INTERVAL {days} DAY), (SELECT COUNT(*) FROM {prefix}invoices WHERE status='pending');").split("\t")
        waiting = database.run(f"SELECT COUNT(DISTINCT invoice_id) FROM {prefix}invoice_transactions WHERE NOT ({completed()}) AND invoice_id IN (SELECT id FROM {prefix}invoices WHERE status='pending');")
        tasks = [line.split("\t") for line in database.run(
            f"SELECT IFNULL(SUBSTRING_INDEX(JSON_UNQUOTE(JSON_EXTRACT(payload,'$.displayName')),CHAR(92),-1),'without a name') AS task, COUNT(*) FROM {prefix}jobs GROUP BY task ORDER BY task;").splitlines()]
        total = sum(int(count) for _, count in tasks)
        lines += [f"  Active or suspended services due within {days} days or overdue: {due}", f"  Unpaid invoices: {unpaid}"
                  + (f", {waiting} with a payment that is processing or failed here. Your payment provider may say it was paid" if waiting != "0" else ""),
                  f"  Queued tasks: {total}" + (f" ({', '.join(f'{count} {task}' for task, count in tasks)})" if tasks else "")]
    except (Stop, ValueError) as error:
        lines.append(f"  It can't be counted, so there may be work waiting. {error if isinstance(error, Stop) else ''}".rstrip())
    return "\n".join(["In it:", *lines])


# The command

@contextlib.contextmanager
def workspace(target):
    """A private folder beside the copy. What a killed run left there is removed by the next one."""
    scratch = target.with_name(f".{target.name}.restoring")
    if scratch.is_symlink() or scratch.exists() and not (scratch / "lock").is_file():
        raise Stop(f"{scratch} is in the way.")
    scratch.mkdir(mode=0o700, exist_ok=True)
    with (scratch / "lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Stop(f"Another restore into {target} is running.") from None
        try:
            for left in scratch.iterdir():
                if left.name != "lock":
                    shutil.rmtree(left) if left.is_dir() and not left.is_symlink() else left.unlink()
            yield scratch
        finally:
            shutil.rmtree(scratch, ignore_errors=True)


def new_folder(path):
    target = pathlib.Path(os.path.abspath(path))
    private, settings = target.with_name(target.name + "-backups-private"), target.with_name(target.name + ".env")
    for folder in (target, private):
        if folder.is_symlink() or folder.exists() and (not folder.is_dir() or any(folder.iterdir()) or os.path.ismount(folder)):
            raise Stop(f"{folder} is already in use. Choose a new folder.")
    if os.path.lexists(settings):
        raise Stop(f"{settings} is already there, with the settings of an earlier copy. Choose a new folder.")
    site = next((parent for parent in target.resolve().parents if parent.name in WEB_ROOTS
                 or any((parent / name).is_file() for name in ("artisan", "index.php", "index.html", ".htaccess"))), None)
    if site:
        raise Stop(f"{target} is inside a website, {site}. Choose a folder outside it.")
    user = getpass.getuser()
    if not target.parent.exists():
        raise Stop(f"{target.parent} isn't there. As root: install -d -o {user} {shlex.quote(str(target.parent))}")
    if not target.parent.is_dir() or not os.access(target.parent, os.W_OK | os.X_OK):
        raise Stop(f"{user} can't write to {target.parent}. Choose a folder inside one that {user} owns.")
    return target, private, settings


def what_is_next(args):
    """Read the copy again, before or after it got its settings."""
    target = pathlib.Path(os.path.abspath(args.next))
    settings = next((path for path in (target.with_name(target.name + ".env"), target / ".env") if path.is_file()), None)
    if settings is None or not (target / "artisan").is_file():
        raise Stop(f"{target} isn't a restored copy.")
    env = {"DB_CONNECTION": "mariadb", "DB_SOCKET": "", "DB_HOST": "localhost", "DB_PORT": "3306", **dotenv(args.php, target, settings)}
    with tempfile.TemporaryDirectory(prefix="restore-next-") as folder:
        prefix = table_prefix(args.php, target, settings, env["DB_CONNECTION"])
        print(f"Database {env['DB_DATABASE']}. {contents(Database(env, folder, prefix))}")


def restore(args):
    outside = [key for key in os.environ if key.startswith("DB_") or key in ("APP_KEY", *STORES)]
    if outside:
        raise Stop(f"This server sets {', '.join(outside)} outside .env, and that wins over any copy's .env. Remove it for the copy first.")
    target, private, settings = new_folder(args.to)
    program("The MariaDB client", "mariadb", "mysql")
    with workspace(target) as scratch:
        print(f"Nothing may run in {target} yet. If a cron job or queue worker already uses that folder, stop it now.\nChecking the backup...", flush=True)
        keys = {}
        archive, manifest = checked(args.backup, scratch, keys)
        if "app.tar" not in manifest["payloads"]:
            raise Stop("This backup has only the database. Name a full backup, then this one with --database.")
        data, newest = checked(args.database, scratch, keys) if args.database else (archive, manifest)
        if newest["installation_uuid"] != manifest["installation_uuid"]:
            raise Stop("These two backups are from different shops.")
        if newest["created_at"] < manifest["created_at"]:
            raise Stop("The database backup is older than the full backup. Use a full backup made before it, or only the full one.")
        print(f"Files from {when(manifest)}. Database from {when(newest)}.", flush=True)
        pending = manifest.get("pending_migrations") or newest.get("pending_migrations")
        if pending:
            print("Warning: The database update was unfinished. Paymenter's files may not work with this database. "
                  "To go back, use only the full backup made just before the update.", flush=True)
        for path in manifest.get("unstable_paths", [])[:10]:
            print(f"This file changed during the backup and may be incomplete: {path}")
        need_space(scratch, manifest["payloads"]["app.tar"]["size"])
        app = unpack(archive, scratch / "app")

        old = dotenv(args.php, app, app / ".env")
        prefix = table_prefix(args.php, app, app / ".env", old.get("DB_CONNECTION") or "mariadb")
        if args.database and updates(archive, prefix) != updates(data, prefix):
            raise Stop("Paymenter or an extension was updated between these two backups, so these files don't fit this database. "
                       f"Use a full backup made after that update. Or leave out --database: the full backup has its own, from {when(manifest)}.")
        env, database = ask_database(old, scratch, prefix)
        opened = scratch / "env"
        write_env(app / ".env", opened, {**env, **STORES})
        written = dotenv(args.php, app, opened)
        if any(written.get(key) != value for key, value in env.items()):
            raise Stop("Paymenter can't read these database answers from an .env file. Use a password without unusual characters.")
        (app / ".env").write_text(CLOSED_ENV)
        for cached in (app / "bootstrap/cache").glob("*.php"):
            if cached.name not in ("packages.php", "services.php"):
                cached.unlink()
        # Paymenter's own maintenance mode says that nobody accounted for what came later yet. Only `artisan up` ends it.
        secret = secrets.token_urlsafe(24)
        (app / "storage/framework/maintenance.php").unlink(missing_ok=True)
        (app / "storage/framework/down").write_text(json.dumps({"except": [], "redirect": None, "retry": None, "refresh": None,
                                                                "secret": secret, "status": 503, "template": None}))

        print(f"Filling {database.name}...", flush=True)
        try:
            import_database(database, data, private)
            address = bytes.fromhex(database.run(f"SELECT HEX(value) FROM {prefix}settings WHERE `key`='app_url' AND settingable_type IS NULL;")).decode()
            holds = contents(database)
            private.mkdir(mode=0o700, exist_ok=True)
            if target.exists():
                target.rmdir()
            opened.rename(settings)
            app.rename(target)
        except (Stop, OSError, KeyboardInterrupt) as error:
            if not target.exists():
                settings.unlink(missing_ok=True)
            raise Stop(f"{str(error) or 'Stopped.'}\n{database.name} isn't empty any more. Start again with another empty database.") from None
    if pending:
        print(f"Restored to {target}\n{holds}\nKeep this copy closed until the database update is complete.")
        return
    print(HANDOVER.format(target=target, folder=shlex.quote(str(target)), private=private, contents=holds, end=when(newest), secret=secret, user=getpass.getuser(), php=shlex.quote(args.php),
                          next=shlex.join([sys.executable, "-I", os.path.abspath(__file__), "--next", str(target), "--php", args.php]),
                          address=(address or old.get("APP_URL") or "https://YOUR-SHOP").rstrip("/"), guide=GUIDE))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("backup", metavar="BACKUP", nargs="?")
    parser.add_argument("--to", metavar="FOLDER", help="a new folder for the copy, outside every website")
    parser.add_argument("--next", metavar="FOLDER", help="only show what is newest and open in a restored copy")
    parser.add_argument("--database", metavar="BACKUP", help="take the database from this newer backup")
    parser.add_argument("--php", default="php", help="the PHP the shop runs on")
    args = parser.parse_args(argv)
    if args.next is None and not (args.backup and args.to) or args.next is not None and (args.backup or args.to or args.database):
        parser.error("name a BACKUP and a new folder with --to, or only a copy with --next")
    os.umask(0o077)
    for name in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(name, signal.default_int_handler)
    try:
        if os.geteuid() == 0:
            raise Stop("Run this as the user that owns the site, not as root.")
        (restore if args.next is None else what_is_next)(args)
    except Stop as stop:
        print(f"\n{stop}", file=sys.stderr)
        return 1
    except OSError as error:
        print(f"\n{error.strerror or error}{': ' + str(error.filename) if error.filename else ''}.", file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print("\nStopped.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
