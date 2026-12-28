"""The restore command makes a closed copy from a good backup, or stops without leaving one."""
import gzip
import io
import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest

from test_recovery_verifier import encoded, hashed

ROOT = pathlib.Path(__file__).resolve().parents[1]
COMMAND = ROOT / "extension/Backups/runtime/restore.py"
ADDRESS = "https://shop.example.com"
# Records every statement. `answer-tables`, `fail`, `wait`, `no-count` and `no-status` in its folder change what it does.
CLIENT = """#!{python}
import pathlib, sys, time
here = pathlib.Path(__file__).parent
sql = sys.stdin.read()
with (here / 'log').open('a') as log:
    log.write(repr(sys.argv) + sql + '\\n')
if 'information_schema.columns' in sql:
    print(0 if (here / 'no-status').exists() else 1)
elif 'information_schema' in sql:
    print((here / 'answer-tables').read_text() if (here / 'answer-tables').exists() else 0)
if 'HEX(value)' in sql:
    print({address!r}.encode().hex())
if 'FROM services' in sql:
    print('41\\t52')
if 'COUNT(DISTINCT invoice_id)' in sql:
    print(0 if 'NOT (TRUE)' in sql else 73)
if 'FROM jobs' in sql:
    if (here / 'no-count').exists():
        sys.exit('ERROR 1142: denied')
    print('CreateJob\\t2\\nMail\\t61')
if 'synthetic SQL' in sql:
    (here / 'importing').touch()
    while (here / 'wait').exists():
        time.sleep(.05)
    if (here / 'fail').exists():
        sys.exit('ERROR 1005: no space')
"""
# The copy's own .env parser, reduced to what these tests write.
AUTOLOAD = r"""<?php namespace Dotenv; class Dotenv { static function parse($text) { $all = [];
foreach (explode("\n", $text) as $line) if (preg_match('/^(\w+)=(.*)$/', $line, $m)) $all[$m[1]] = preg_replace('/\\\\(.)/', '$1', trim($m[2], '"')); return $all; } }"""


class RestoreCommandTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="restore-command-test-")
        self.addCleanup(temporary.cleanup)
        self.base = pathlib.Path(temporary.name).resolve()
        self.tools, self.parent = self.base / "bin", self.base / "copies"
        self.tools.mkdir()
        self.parent.mkdir()
        client = self.tools / "mariadb"
        client.write_text(CLIENT.format(python=sys.executable, address=ADDRESS))
        client.chmod(0o755)
        self.target = self.parent / "app"
        self.full = self.backup("full", 1000)

    def app_tar(self, folder=None):
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w") as archive:
            if folder:
                archive.add(folder, ".")
                return stream.getvalue()
            for name in ("bootstrap/cache", "storage/app/public", "storage/framework/cache", "public", "vendor"):
                item = tarfile.TarInfo("./" + name)
                item.type, item.mode = tarfile.DIRTYPE, 0o755
                archive.addfile(item)
            for name, data in (("artisan", ""), ("vendor/autoload.php", AUTOLOAD), ("bootstrap/cache/config.php", "old host"),
                               (".env", "APP_KEY=base64:canary\nDB_HOST=db.internal\nDB_PORT=3310\nDB_URL=mysql://live\nDB_PASSWORD=live-canary\n")):
                item = tarfile.TarInfo("./" + name)
                item.size = len(data)
                archive.addfile(item, io.BytesIO(data.encode()))
            link = tarfile.TarInfo("./public/storage")
            link.type, link.linkname = tarfile.SYMTYPE, "/srv/old-shop/storage/app/public"
            archive.addfile(link)
        return stream.getvalue()

    def backup(self, name, created, full=True, shop="aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee", updates=("create_users", "create_orders"), folder=None):
        rows = ",\n".join(f"({number},'2026_01_01_{update}',1)" for number, update in enumerate(updates))
        dump = f"-- synthetic SQL\nINSERT INTO `migrations` VALUES\n{rows};\nINSERT INTO `other` VALUES (9,'2026_01_01_x',1);\n".encode()
        payloads = {"database.sql": dump, **({"app.tar": self.app_tar(folder)} if full else {})}
        manifest = {"schema_version": 1, "run_id": name, "installation_uuid": shop, "mode": "full-quiesced" if full else "database-online",
                    "created_at": created, "guarantee": "transactional-database-and-live-app-files" if full else "transactional-database-only",
                    "database_inventory": {"state": "visible-zero", "counts": dict.fromkeys(("tables", "routines", "events", "triggers"), 0),
                                           "current_user_grants": ["GRANT"], "grants_redaction": "omitted", "scope": "visible"},
                    "excluded_paths": [], "external_state": "excluded", "payloads": {key: hashed(data) for key, data in payloads.items()}}
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w", format=tarfile.GNU_FORMAT) as archive:
            for key, data in [*payloads.items(), ("manifest.json", encoded(manifest))]:
                item = tarfile.TarInfo("./" + key)
                item.size = len(data)
                archive.addfile(item, io.BytesIO(data))
        path = self.base / (name + ".tar.gz")
        path.write_bytes(gzip.compress(stream.getvalue(), 1, mtime=0))
        path.with_name(name + ".manifest.json").write_bytes(encoded({**manifest, "archive": hashed(path.read_bytes())}))
        return path

    def start(self, *arguments, target=None):
        process = subprocess.Popen([sys.executable, "-I", str(COMMAND), *map(str, arguments), "--to", str(target or self.target), "--php", shutil.which("php")],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   env={"PATH": f"{self.tools}:/usr/bin:/bin", "TMPDIR": str(self.base)})
        self.addCleanup(process.communicate)
        self.addCleanup(process.kill)
        process.stdin.write('\nnew_shop\nnew_user\npa"ss$ wo\\rd\n')
        process.stdin.flush()
        return process

    def run_command(self, *arguments, **options):
        process = self.start(*arguments, **options)
        output, errors = process.communicate(timeout=60)
        return process.returncode, output, errors

    def statements(self):
        log = self.tools / "log"
        return log.read_text() if log.exists() else ""

    def assert_nothing_left(self):
        self.assertEqual(list(self.parent.iterdir()), [])

    def test_the_copy_is_closed_and_points_away_from_the_old_shop(self):
        code, output, errors = self.run_command(self.full)
        self.assertEqual((code, errors), (0, ""))
        settings = self.parent / "app.env"
        closed, real = (self.target / ".env").read_text(), settings.read_text()
        for secret in ("canary", "db.internal", "new_shop"):
            self.assertNotIn(secret, closed)
        self.assertIn("APP_KEY=base64:canary", real)
        self.assertIn('DB_HOST="db.internal"\nDB_PORT="3310"', real)
        self.assertIn('DB_DATABASE="new_shop"', real)
        self.assertNotIn("live", real)
        self.assertFalse((self.target / "bootstrap/cache/config.php").exists())
        self.assertEqual(os.readlink(self.target / "public/storage"), "../storage/app/public")
        self.assertEqual(settings.stat().st_mode & 0o777, 0o600)
        # Moving the settings in doesn't open the shop: it wakes up in maintenance mode, and only this link gets past it.
        down = json.loads((self.target / "storage/framework/down").read_text())
        self.assertIn(f"{ADDRESS}/{down['secret']}\n", output)
        self.assertEqual(down["status"], 503)
        self.assertNotIn("wo\\", self.statements())
        self.assertEqual({path.name for path in self.parent.iterdir()}, {"app", "app.env", "app-backups-private"})

    def test_a_damaged_or_wrong_backup_stops_before_anything_is_written(self):
        data = self.full.read_bytes()
        cut, flipped = self.base / "cut.tar.gz", self.base / "flipped.tar.gz"
        cut.write_bytes(data[:len(data) // 2])
        flipped.write_bytes(data[:-200] + bytes([data[-200] ^ 1]) + data[-199:])
        swapped = self.backup("swapped", 1000)
        swapped.write_bytes(self.backup("other", 1000).read_bytes())
        database = self.backup("database", 2000, full=False)
        for arguments in ((cut,), (flipped,), (swapped,), (database,), (self.base / "missing.tar.gz",),
                          (self.full, "--database", self.backup("older", 500, full=False)),
                          (self.full, "--database", self.backup("updated", 2000, full=False, updates=("create_users", "create_orders", "add_total"))),
                          (self.full, "--database", self.backup("unmarked", 2000, full=False, updates=())),
                          (self.full, "--database", self.backup("foreign", 2000, full=False, shop="aaaaaaaa-bbbb-4ccc-8ddd-ffffffffffff"))):
            with self.subTest(arguments[-1].name):
                self.assertEqual(self.run_command(*arguments)[0], 1)
                self.assert_nothing_left()
        self.assertEqual(self.statements(), "")
        self.assertEqual(self.run_command(self.full, "--database", database)[0], 0)

    def test_a_backup_of_a_restored_shop_can_be_restored(self):
        self.assertEqual(self.run_command(self.full)[0], 0)
        (self.parent / "app.env").rename(self.target / ".env")
        (self.target / "storage/framework/down").unlink()
        second = self.backup("second", 3000, folder=self.target)
        self.assertEqual(self.run_command(second, target=self.parent / "again")[0], 0)
        self.assertIn('DB_DATABASE="new_shop"', (self.parent / "again.env").read_text())

    def test_what_runs_next_is_read_again_without_changing_the_copy(self):
        output = self.run_command(self.full)[1]
        for number in ("41", "52", "73", "63", "2 CreateJob", "61 Mail"):
            self.assertIn(number, output)
        (self.parent / "app.env").rename(self.target / ".env")
        (self.tools / "log").unlink()
        before = sorted(self.parent.rglob("*"))
        said = subprocess.run([sys.executable, "-I", str(COMMAND), "--next", str(self.target), "--php", shutil.which("php")], capture_output=True, text=True,
                              env={"PATH": f"{self.tools}:/usr/bin:/bin", "TMPDIR": str(self.base)})
        self.assertEqual((said.returncode, said.stderr), (0, ""))
        self.assertIn("63", said.stdout)
        self.assertEqual(sorted(self.parent.rglob("*")), before)
        self.assertNotRegex(self.statements(), "UPDATE|INSERT|DELETE|CREATE|DROP|LOCK")

    def test_a_copy_from_before_payments_had_a_state_can_be_read(self):
        (self.tools / "no-status").touch()
        code, output, _ = self.run_command(self.full)
        self.assertEqual(code, 0)
        self.assertIn("52", output)
        self.assertNotIn("73", output)
        self.assertNotIn("status='succeeded'", self.statements())

    def test_work_that_cannot_be_counted_is_never_reported_as_none(self):
        (self.tools / "no-count").touch()
        code, output, _ = self.run_command(self.full)
        self.assertEqual(code, 0)
        self.assertIn("denied", output)
        self.assertNotIn("41", output)

    def test_folders_and_databases_in_use_are_refused(self):
        site = self.parent / "site"
        (site / "public").mkdir(parents=True)
        (site / "artisan").touch()
        used = self.parent / "used"
        used.mkdir()
        (used / "file").touch()
        for target in (used, site / "copy", self.parent / "httpdocs/copy"):
            target.parent.mkdir(exist_ok=True)
            self.assertEqual(self.run_command(self.full, target=target)[0], 1)
        self.assertEqual(self.statements(), "")
        (self.tools / "answer-tables").write_text("59")
        self.assertEqual(self.run_command(self.full)[0], 1)
        self.assertFalse(self.target.exists())
        self.assertNotIn("CREATE", self.statements())
        self.assertNotIn("UPDATE", self.statements())

    def test_an_unfinished_run_leaves_no_copy_and_can_start_again(self):
        (self.tools / "fail").touch()
        self.assertEqual(self.run_command(self.full)[0], 1)
        self.assert_nothing_left()
        (self.tools / "fail").unlink()
        (self.tools / "importing").unlink()
        (self.tools / "wait").touch()
        killed = self.start(self.full)
        deadline = time.monotonic() + 30
        while not (self.tools / "importing").exists():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.05)
        self.assertIn("is running", self.run_command(self.full)[2])
        killed.send_signal(signal.SIGKILL)
        killed.wait()
        self.assertFalse(self.target.exists())
        self.assertEqual(len(list(self.parent.iterdir())), 1)
        (self.tools / "wait").unlink()
        self.assertEqual(self.run_command(self.full)[0], 0)
        self.assertEqual({path.name for path in self.parent.iterdir()}, {"app", "app.env", "app-backups-private"})


if __name__ == "__main__":
    unittest.main()
