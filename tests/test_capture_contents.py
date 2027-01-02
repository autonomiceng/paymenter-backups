"""What a backup holds: the app and database a restore needs, without live runtime data or secrets in its records."""
import io
import json
import os
import pathlib
import sys
import tarfile
import unittest
from unittest.mock import patch

from paymenter_backups import observation
from paymenter_backups.common import BackupError, identity
from paymenter_backups.engine import capture, database_updates, external_symlinks, inventory, verify
from paymenter_backups.maintenance import MARKERS
from paymenter_backups.process import run
from paymenter_backups.presentation import run_entry

from capture_fixture import Fixture, restore


class CaptureContentsTests(Fixture):
    def tearDown(self):
        """Whatever a test here captured must also pass the standalone restore check, which has its own rules."""
        for journal in self.state.journals():
            if journal.get("local_complete"):
                self.assertEqual(restore.checked(journal["archive_path"], self.base, {})[1],
                                 {key: value for key, value in journal["manifest"].items() if key != "archive"})

    def test_full_capture_real_tar_roundtrip_preserves_secrets_and_symlink(self):
        (self.app / "native-link").symlink_to(".env")
        journal = capture(self.state, self.envelope)
        result = verify(self.state, journal["run_id"], True)
        self.assertTrue(journal["service_recovered"])
        self.assertFalse((self.app / MARKERS[0]).exists())
        self.assertIn("storage/logs", result["excluded_paths"])
        with tarfile.open(journal["archive_path"], "r:gz") as outer:
            inner = outer.extractfile("./app.tar").read()
        with tarfile.open(fileobj=io.BytesIO(inner)) as app_tar:
            self.assertEqual(app_tar.extractfile("./.env").read(), (self.app / ".env").read_bytes())
            self.assertTrue(app_tar.getmember("./native-link").issym())
            self.assertNotIn("./storage/framework/down", app_tar.getnames())
        raw_journal = json.dumps(journal)
        self.assertNotIn("fake-canary-secret", raw_journal)
        self.assertNotIn("fixture-canary-key", raw_journal)

    def test_full_capture_excludes_live_runtime_data_and_restores_empty_directories(self):
        runtime = ("storage/logs", "storage/framework/cache", "storage/framework/sessions",
                   "storage/framework/views", "storage/debugbar")
        for relative in runtime:
            directory = self.app / relative
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "live-data").write_bytes(b"x" * 2 * 1024**2)
        required = self.app / "storage/app/oauth-private.key"
        required.parent.mkdir(parents=True)
        required.write_bytes(b"required-key-and-upload-data" * 100000)
        extension = self.app / "extensions/Others/Fixture/code.php"
        extension.parent.mkdir(parents=True)
        extension.write_text("required extension code")
        changed = self.base / "runtime-writes"
        writer = self.script("runtime-writer", f"import os,pathlib\napp=pathlib.Path({str(self.app)!r})\n"
                             f"for relative in {runtime!r}:\n"
                             "    path=app/relative/'live-data'\n"
                             "    info=path.stat()\n"
                             "    os.utime(path,ns=(info.st_atime_ns,info.st_mtime_ns+1000000000))\n"
                             "    (path.parent/'new-request').write_text('runtime request')\n"
                             f"pathlib.Path({str(changed)!r}).write_text('wrote during tar')")
        self.envelope["tools"]["tar"] = str(self.script("live-tar", f"import os,sys\nargs=sys.argv[1:]\n"
            f"if {str(self.app)!r} in args:\n"
            f"    args=['--checkpoint=32','--checkpoint-action=exec={writer}',*args]\n"
            "os.execv('/usr/bin/tar',['tar',*args])"))
        journal = capture(self.state, self.envelope)
        manifest = verify(self.state, journal["run_id"], show=True)
        self.assertTrue(changed.exists())
        self.assertEqual(set(manifest["excluded_paths"]), set(runtime))
        restored = self.base / "restored"
        with tarfile.open(journal["archive_path"], "r:gz") as outer:
            with tarfile.open(fileobj=io.BytesIO(outer.extractfile("./app.tar").read())) as inner:
                inner.extractall(restored, filter="data")
        for relative in (*runtime, "storage/framework/cache/data"):
            directory = restored / relative
            self.assertTrue(directory.is_dir(), relative)
            self.assertFalse(any(path.is_file() for path in directory.rglob("*")), relative)
        self.assertEqual((restored / "storage/app/oauth-private.key").read_bytes(), required.read_bytes())
        self.assertEqual((restored / ".env").read_bytes(), (self.app / ".env").read_bytes())
        self.assertEqual((restored / extension.relative_to(self.app)).read_text(), extension.read_text())
        # The same real-tar mutation remains a failure for required app data.
        writer.write_text(f"#!{sys.executable}\nimport os,pathlib\npath=pathlib.Path({str(required)!r})\n"
                          "info=path.stat()\nos.utime(path,ns=(info.st_atime_ns,info.st_mtime_ns+1000000000))\n")
        with self.assertRaisesRegex(BackupError, "child-failed"):
            capture(self.state, self.envelope)

    def native_storage_writer(self, writer_body):
        passes = self.base / "app-copy-passes"
        dumps = self.base / "sql-dumps"
        dump = pathlib.Path(self.envelope["tools"]["dump"])
        if not hasattr(self, "native_dump_body"):
            self.native_dump_body = dump.read_text()
        dump.write_text(self.native_dump_body + f"\nwith open({str(dumps)!r},'a') as out: out.write('dump\\n')\n")
        writer = self.script("native-writer", f"import pathlib,os\npasses=pathlib.Path({str(passes)!r})\n" + writer_body)
        self.envelope["tools"]["tar"] = str(self.script("native-tar", f"import os,sys,pathlib\nargs=sys.argv[1:]\n"
            f"if {str(self.app)!r} in args:\n"
            f"    with open({str(passes)!r},'a') as out: out.write('copy\\n')\n"
            f"    args=['--sort=name','--checkpoint=16','--checkpoint-action=exec={writer}',*args]\n"
            "os.execv('/usr/bin/tar',['tar',*args])"))
        return passes, dumps

    def test_live_invoice_rewrites_retry_app_copy_once_and_record_persistent_changes(self):
        invoice = self.app / "storage/app/invoices/42.pdf"
        invoice.parent.mkdir(parents=True)
        invoice.write_bytes(b"p" * 2 * 1024**2)
        for persistent in (False, True):
            with self.subTest(persistent=persistent):
                passes, dumps = self.native_storage_writer(
                    f"path=pathlib.Path({str(invoice)!r})\n"
                    f"if {persistent!r} or len(passes.read_text().splitlines()) == 1:\n"
                    "    info=path.stat()\n"
                    "    with path.open('r+b') as out: out.write(b'%PDF-rewritten')\n"
                    "    os.utime(path,ns=(info.st_atime_ns,info.st_mtime_ns+1000000000))\n")
                # Reset counters shared by the wrapper between independent captures.
                passes.write_text("")
                dumps.write_text("")
                journal = capture(self.state, self.envelope)
                manifest = verify(self.state, journal["run_id"], show=True)
                self.assertEqual(passes.read_text().splitlines(), ["copy", "copy"])
                self.assertEqual(dumps.read_text().splitlines(), ["dump"])
                self.assertEqual(manifest["unstable_paths"], ["storage/app/invoices/42.pdf"] if persistent else [])
        # GNU tar also exits one when an enumerated file vanishes before read.
        removed = invoice.parent / "zzremoved.pdf"
        removed.write_text("transient PDF")
        passes, dumps = self.native_storage_writer(f"pathlib.Path({str(removed)!r}).unlink(missing_ok=True)\n")
        passes.write_text("")
        dumps.write_text("")
        journal = capture(self.state, self.envelope)
        self.assertEqual(verify(self.state, journal["run_id"], show=True)["unstable_paths"], [])
        self.assertEqual(passes.read_text().splitlines(), ["copy", "copy"])
        self.assertEqual(dumps.read_text().splitlines(), ["dump"])
        # Real GNU tar must still fail on the same warning outside storage/app.
        key = self.app / "storage/oauth-private.key"
        key.write_bytes(b"k" * 2 * 1024**2)
        self.native_storage_writer(f"path=pathlib.Path({str(key)!r})\ninfo=path.stat()\n"
            "os.utime(path,ns=(info.st_atime_ns,info.st_mtime_ns+1000000000))\n")
        with self.assertRaisesRegex(BackupError, "child-failed"):
            capture(self.state, self.envelope)

    def test_extension_unreadable_or_special_file_is_a_capture_failure(self):
        extensions = self.app / "extensions"
        extensions.mkdir()
        fifo = extensions / "installer-pipe"
        os.mkfifo(fifo)
        with self.assertRaisesRegex(BackupError, "capture-failed"):
            capture(self.state, self.envelope)
        fifo.unlink()
        iterdir = pathlib.Path.iterdir
        def unreadable(path):
            if path == extensions:
                raise PermissionError
            return iterdir(path)
        with patch("pathlib.Path.iterdir", unreadable):
            with self.assertRaisesRegex(BackupError, "capture-failed"):
                capture(self.state, self.envelope)

    def test_external_symlink_refuses(self):
        (self.app / "bad-link").symlink_to(self.base)
        with self.assertRaisesRegex(BackupError, "external-symlink-target"):
            external_symlinks(self.app)

    def test_online_excludes_app_and_maintenance(self):
        self.settings["mode"] = "database-online"
        journal = capture(self.state, self.envelope)
        manifest = verify(self.state, journal["run_id"], True)
        self.assertEqual(set(manifest["payloads"]), {"database.sql"})
        self.assertFalse((self.app / MARKERS[0]).exists())

    def test_preexisting_safe_maintenance_is_preserved_in_archive(self):
        run([self.envelope["tools"]["php"], str(self.app / "artisan")], 2)
        originals = {relative: identity(self.app / relative) for relative in MARKERS}
        journal = capture(self.state, self.envelope)
        self.assertEqual({relative: identity(self.app / relative) for relative in MARKERS}, originals)
        self.assertTrue(set(verify(self.state, journal["run_id"], True)["excluded_paths"]).isdisjoint(MARKERS))

    def test_inventory_visible_nonzero_and_errors_refuse(self):
        defaults = self.state.root / "dummy.cnf"
        defaults.write_text("")
        for output, code in (("tables\\t0\\nroutines\\t1\\nevents\\t0\\ntriggers\\t0\\nGRANT SELECT", "unsupported-db-objects"), ("broken", "database-inventory-failed")):
            tool = self.script("inv", "print(" + repr(output.replace("\\t", "\t").replace("\\n", "\n")) + ")")
            self.envelope["tools"]["mysql"] = str(tool)
            with self.assertRaisesRegex(BackupError, code):
                inventory(self.envelope, defaults, 2, None)

    def updates(self, body):
        """What a backup records when its database client does this."""
        defaults = self.state.root / "dummy.cnf"
        defaults.write_text("")
        self.envelope["tools"]["mysql"] = str(self.script("updates", "import sys\nasked = sys.stdin.read()\n" + body))
        return database_updates(self.envelope, defaults, 2, None)

    def test_a_backup_marks_which_updates_its_database_had(self):
        first = self.updates("print('create_users')")
        self.assertEqual(first, self.updates("print('create_users')"))
        self.assertNotEqual(first, self.updates("print('create_users\\ncreate_orders')"))
        # A successful empty query differs from a failed one.
        self.assertEqual(self.updates("pass"), b"")
        with self.assertRaisesRegex(BackupError, "child-failed"):
            self.updates("print('create_users')\nsys.exit(1)")
        with patch("paymenter_backups.engine.run", side_effect=BackupError("capture-interrupted")), self.assertRaisesRegex(BackupError, "capture-interrupted"):
            self.updates("pass")

    def migration_query(self, failures):
        attempts = self.base / "queries"
        self.envelope["tools"]["mysql"] = str(self.script("mysql", f"""
import pathlib, sys
if "SELECT migration" in sys.stdin.read():
    log = pathlib.Path({str(attempts)!r})
    with log.open("a") as stream:
        stream.write("x")
    if len(log.read_text()) <= {failures}:
        print("2026_01_01_000000_create_users")
        sys.exit(1)
else:
    print("tables\\t0\\nroutines\\t0\\nevents\\t0\\ntriggers\\t0\\nGRANT SELECT")
"""))
        return attempts

    def test_retry_uses_only_the_successful_query_to_check_for_pending_updates(self):
        (self.app / "database/migrations/2026_01_01_000000_create_users.php").touch()
        attempts = self.migration_query(failures=1)
        journal = capture(self.state, self.envelope)
        self.assertEqual(attempts.read_text(), "xx")
        self.assertTrue(verify(self.state, journal["run_id"], show=True)["pending_migrations"])

    def assert_failed_migration_check(self, code, kind):
        with self.assertRaisesRegex(BackupError, code):
            capture(self.state, self.envelope)
        journal, = self.state.journals()
        row = run_entry(self.state, journal, set())
        self.assertEqual((row["status"], row["error"], row["local"]), ("failed", code, False))
        self.assertNotIn("manifest", journal)
        checks = observation.check(self.state, self.envelope)["checks"]
        self.assertIn((kind + ":local", "backup-failed"), [(item["key"], item["reason"]) for item in checks])

    def test_unreadable_migration_table_fails_the_backup_after_one_retry(self):
        attempts = self.migration_query(failures=2)
        self.assert_failed_migration_check("migration-query-failed", "full")
        self.assertEqual(attempts.read_text(), "xx")

    def test_unreadable_migration_directory_also_retries_and_fails_the_backup(self):
        self.settings["mode"] = "database-online"
        (self.app / "database/migrations").rmdir()
        attempts = self.migration_query(failures=0)
        self.assert_failed_migration_check("migration-files-unreadable", "database")
        self.assertEqual(attempts.read_text(), "xx")

    def test_unfinished_update_keeps_the_backup_and_warns_only_for_missing_core_migrations(self):
        migrations = self.app / "database/migrations"
        (migrations / "2026_01_01_000000_create_users.php").touch()
        extension = self.app / "extensions/Others/Example/database/migrations"
        extension.mkdir(parents=True)
        (extension / "2026_01_02_000000_extension.php").touch()
        self.envelope["tools"]["mysql"] = str(self.script("mysql", """
import sys
if "SELECT migration" in sys.stdin.read():
    print("2026_01_01_000000_create_users")
    print("2026_01_01_000001_another_extension")
else:
    print("tables\\t0\\nroutines\\t0\\nevents\\t0\\ntriggers\\t0\\nGRANT SELECT")
"""))
        healthy = capture(self.state, self.envelope)
        self.assertNotIn("pending_migrations", healthy["manifest"])
        (migrations / "2026_01_03_000000_expand_name.php").touch()
        for mode in ("full-quiesced", "database-online"):
            self.settings["mode"] = mode
            backup = capture(self.state, self.envelope)
            self.assertEqual(backup["updates"], healthy["updates"])
            self.assertTrue(verify(self.state, backup["run_id"], show=True)["pending_migrations"])
            self.assertTrue(run_entry(self.state, backup, set())["pending_migrations"])

    def test_the_updates_are_read_with_the_table_prefix(self):
        asks = "sys.exit('FROM shop_migrations ' not in asked or print('create_users'))"
        with self.assertRaisesRegex(BackupError, "child-failed"):
            self.updates(asks)
        self.envelope["database"]["prefix"] = "shop_"
        self.assertIsNotNone(self.updates(asks))

    def test_inventory_omits_mariadb_authentication_hashes(self):
        defaults = self.state.root / "dummy.cnf"
        defaults.write_text("")
        output = "tables\t0\nroutines\t0\nevents\t0\ntriggers\t0\nGRANT SELECT ON fixture.* TO 'user'@'host' IDENTIFIED VIA mysql_native_password USING 'canary-authentication-hash'"
        self.envelope["tools"]["mysql"] = str(self.script("inv-grants", "print(" + repr(output) + ")"))
        result = inventory(self.envelope, defaults, 2, None)
        self.assertNotIn("canary-authentication-hash", json.dumps(result))
        self.assertIn("GRANT SELECT ON fixture.*", result["current_user_grants"][0])


if __name__ == "__main__":
    unittest.main()
