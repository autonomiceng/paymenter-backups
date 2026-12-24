import contextlib
import errno
import fcntl
import hashlib
import io
import json
import os
import pathlib
import select
import shlex
import signal
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from paymenter_backups import discovery
from paymenter_backups.common import BackupError, State, atomic_json, digest, identity
from paymenter_backups.config import DEFAULTS, billing_fingerprint, normalize, redact, validate
from paymenter_backups.engine import capture, changed_storage_files, check_archive, external_symlinks, inventory, verify
from paymenter_backups.maintenance import MARKERS, billing_admission, cleanup, job_lock_wait, recover
from paymenter_backups.process import group_members, process_identity, run
from paymenter_backups.requests import cancel, create, due_slots


def fixed_reply(path, output):
    """A tool that only prints. A shell starts far sooner than Python."""
    path.write_text("#!/bin/sh\nprintf '%s\\n' " + shlex.quote(output) + "\n")
    path.chmod(0o700)
    return str(path)


def engine_settings(**changes):
    """Settings as the engine reads them, with a value for one backup type or for one run set as given."""
    value = dict(DEFAULTS)
    normalize(value)
    return dict(value, **changes)


def both(**changes):
    """The same value for both backup types."""
    return {key + "_" + kind: value for key, value in changes.items() for kind in ("full", "database")}


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        # No test here cuts the power, so none waits for the disk.
        patched = patch.object(os, "fsync")
        patched.start()
        self.addCleanup(patched.stop)
        self.base = pathlib.Path(self.temporary.name)
        self.app = self.base / "app"
        (self.app / "storage/framework").mkdir(parents=True)
        (self.app / ".env").write_text("APP_KEY=fixture-canary-key\nDB_PASSWORD=fixture-canary-password\n")
        (self.app / "artisan").write_text("fixture")
        self.state = State(self.app, self.base / "private")
        self.settings = engine_settings(minimum_free_bytes=0, capture_timeout=10, no_concurrent_ddl_acknowledged=True,
                                        full_host_assumptions_acknowledged=True)
        self.envelope = {"app": str(self.app), "settings": self.settings,
                         "database": {"driver": "mysql", "name": "fixture", "user": "fixture", "password": "fake-canary-secret"},
                         "billing": {"daily_time": "00:00", "timezone": "UTC"},
                         "framework": {"app_url": "https://fixture.invalid", "maintenance_driver": "file", "queue_driver": "database", "session_driver": "file", "cache_driver": "file", "filesystem_driver": "local",
                                       "stores": {kind: {"driver": driver, "supported": True} for kind, driver in
                                                  (("maintenance", "file"), ("cache", "file"), ("session", "file"), ("queue", "database"), ("filesystem", "local"))}},
                         "tools": {"tar": "/usr/bin/tar", "gzip": "/usr/bin/gzip", "php": str(self.script("php", """import pathlib,json,sys
if sys.argv[1] == '-r': sys.exit(print('cli 8.3.35'))
app=pathlib.Path(sys.argv[1]).parent
payload={'status':503,'except':[],'secret':None,'redirect':None,'template':'fixture maintenance'}
(app/'storage/framework/down').write_text(json.dumps(payload))
(app/'storage/framework/maintenance.php').write_text('fixture early bootstrap')
""")), "dump": str(self.script("dump", "import sys\nif '--version' in sys.argv: sys.exit(print('mariadb-dump'))\nsys.stdout.write('-- stable dump\\nCREATE TABLE fixture(id INT);\\n')")),
                                   "mysql": str(self.script("mysql", "import sys\nif '--version' in sys.argv: sys.exit(print('mariadb'))\nsys.stdin.read()\nprint('tables\\t0\\nroutines\\t0\\nevents\\t0\\ntriggers\\t0\\nGRANT SELECT ON fixture.* TO fixture')"))}}
        lock = self.base / "job.lock"
        lock.touch(mode=0o600)
        self.settings["job_lock_paths"] = [str(lock)]
        cron = f"* * * * * /usr/bin/flock {lock} /usr/bin/php {self.app}/artisan schedule:run"
        self.envelope["tools"]["crontab"] = fixed_reply(self.base / "crontab", cron)
        self.envelope["tools"]["systemctl"] = fixed_reply(self.base / "systemctl", "[]")
        now = time.time()
        atomic_json(self.state.root / "billing-guard.json", {"generated_at": now,
            "fingerprint": billing_fingerprint(self.envelope["billing"]),
            "instants": [now - 86400, now + 3600, now + 172800], "timezone": "UTC", "expression": "0 0 * * *"})

    def script(self, name, body):
        path = self.base / name
        path.write_text("#!" + sys.executable + "\n" + body + "\n")
        path.chmod(0o700)
        return path

    def serve(self):
        """Serve the site as visitors see it: 503 while a maintenance marker is there."""
        app = self.app
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                try:
                    payload = json.loads((app / MARKERS[0]).read_text())
                    self.send_response(503)
                    self.end_headers()
                    self.wfile.write(payload["template"].encode())
                except FileNotFoundError:
                    self.send_response(200)
                    self.end_headers()
            def log_message(self, *args):
                pass
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(self.server.shutdown)
        self.envelope["framework"]["app_url"] = "http://127.0.0.1:" + str(self.server.server_port)

    def journal(self):
        directory = self.state.run_path("owned")
        directory.mkdir(exist_ok=True)
        journal = {"run_id": "owned", "installation_uuid": self.state.uuid, "phase": "capturing", "groups": [], "owned_markers": {}, "initial_markers": {}, "service_recovered": False}
        for relative in MARKERS:
            (self.app / relative).write_text("marker")
            journal["owned_markers"][relative] = identity(self.app / relative)
        self.state.save(journal)
        return journal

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

    def test_full_stays_online_uses_one_dump_and_requires_job_locks(self):
        # Real dump/tar children inspect HTTP availability and the held lock.
        self.serve()
        dump = pathlib.Path(self.envelope["tools"]["dump"])
        count = self.base / "dump-count"
        dump.write_text(dump.read_text() + f"\nimport fcntl,pathlib,urllib.request\n"
                        f"assert urllib.request.urlopen({self.envelope['framework']['app_url']!r}).status == 200\n"
                        f"with open({self.settings['job_lock_paths'][0]!r},'rb') as lock:\n"
                        "    try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)\n"
                        "    except BlockingIOError: pass\n"
                        "    else: raise AssertionError('backup lost its job lock')\n"
                        f"with open({str(count)!r},'a') as stream: stream.write('dump\\n')\n")
        # The maintenance driver is no capture prerequisite.
        self.envelope["framework"]["maintenance_driver"] = "cache"
        journal = capture(self.state, self.envelope)
        self.assertTrue(journal["local_complete"])
        self.assertEqual(count.read_text(), "dump\n")
        self.settings["job_lock_paths"] = []
        self.envelope["tools"]["crontab"] = fixed_reply(self.base / "no-lock", f"* * * * * /usr/bin/php {self.app}/artisan schedule:run")
        with self.assertRaisesRegex(BackupError, "job-uncoordinated"):
            capture(self.state, self.envelope)
        self.assertEqual(count.read_text(), "dump\n")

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

    def test_live_ticket_attachment_directory_change_keeps_verifying_archive(self):
        uploads = self.app / "storage/app/tickets/uploads"
        uploads.mkdir(parents=True)
        attachment = uploads / "existing.bin"
        attachment.write_bytes(b"a" * 2 * 1024**2)
        passes, dumps = self.native_storage_writer(f"directory=pathlib.Path({str(uploads)!r})\n"
            "(directory/('new-'+str(len(list(directory.iterdir()))))).write_text('attachment')\n")
        journal = capture(self.state, self.envelope)
        manifest = verify(self.state, journal["run_id"], show=True)
        self.assertGreater(len(list(uploads.iterdir())), 1)
        self.assertEqual(passes.read_text().splitlines(), ["copy"])
        self.assertEqual(dumps.read_text().splitlines(), ["dump"])
        self.assertEqual(manifest["unstable_paths"], [])
        with tarfile.open(journal["archive_path"], "r:gz") as outer:
            with tarfile.open(fileobj=io.BytesIO(outer.extractfile("./app.tar").read())) as inner:
                self.assertEqual(inner.extractfile("./storage/app/tickets/uploads/existing.bin").read(), attachment.read_bytes())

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

    def test_changed_storage_files_refuses_links_and_returns_missing_file(self):
        uploads = self.app / "storage/app/uploads"
        uploads.mkdir(parents=True)
        (uploads / "real.bin").write_bytes(b"attachment")
        (uploads / "link.bin").symlink_to("real.bin")
        os.link(uploads / "real.bin", uploads / "hard.bin")
        for name in ("link.bin", "hard.bin"):
            with self.subTest(name=name):
                with self.assertRaisesRegex(BackupError, "child-failed"):
                    changed_storage_files(self.app, ["storage/app/uploads/" + name])
        missing = "storage/app/uploads/gone.bin"
        self.assertEqual(changed_storage_files(self.app, [missing]), [missing])

    def test_extension_change_during_copy_skips_scheduled_capture_then_next_slot_succeeds(self):
        from paymenter_backups.requests import path as request_path, worker
        extension = self.app / "extensions/Others/Fixture/code.php"
        extension.parent.mkdir(parents=True)
        extension.write_text("original")
        # The real tar copies the app, then an installer changes extension code.
        changing_tar = self.script("changing-tar", f"import subprocess,sys,pathlib\n"
                                   "subprocess.run(['/usr/bin/tar',*sys.argv[1:]],check=True)\n"
                                   f"pathlib.Path({str(extension)!r}).write_text('updated')\n"
                                   "raise SystemExit(1)")
        self.envelope["tools"]["tar"] = str(changing_tar)
        request = create(self.state, arguments={"mode": "full-quiesced"}, slot="first-full-slot")
        atomic_json(request_path(self.state, request["request_id"]), dict(request, status="launching"))
        result = worker(self.state, self.envelope, request["request_id"])
        self.assertEqual((result["status"], result["error"]), ("skipped", "extension-files-changed"))
        self.assertFalse(any(run.get("capture_complete") for run in self.state.journals()))
        self.assertFalse((self.app / MARKERS[0]).exists())
        self.envelope["tools"]["tar"] = "/usr/bin/tar"
        request = create(self.state, arguments={"mode": "full-quiesced"}, slot="next-full-slot")
        atomic_json(request_path(self.state, request["request_id"]), dict(request, status="launching"))
        self.assertEqual(worker(self.state, self.envelope, request["request_id"])["status"], "complete")

    def test_copy_stop_preserves_interrupt_and_timeout_when_extensions_change(self):
        extension = self.app / "extensions/Others/Fixture/code.php"
        extension.parent.mkdir(parents=True)
        live = self.app / "storage/app/live.bin"
        live.parent.mkdir(parents=True)
        live.write_text("live data")
        passes = self.base / "stopped-copy-passes"
        for signum, code, clock_module, attempt in (
                (signal.SIGTERM, "capture-interrupted", "engine", 1),
                (signal.SIGINT, "capture-interrupted", "engine", 2),
                (None, "capture-timeout", "engine", 1),
                (None, "child-timeout", "process", 2)):
            with self.subTest(signal=signum, code=code, attempt=attempt):
                extension.write_text("original")
                passes.write_text("")
                self.envelope["tools"]["tar"] = str(self.script("stopping-tar",
                    "import os,pathlib,signal,subprocess,sys,time\n"
                    "subprocess.run(['/usr/bin/tar',*sys.argv[1:]],check=True)\n"
                    f"passes=pathlib.Path({str(passes)!r})\n"
                    "with passes.open('a') as out: out.write('copy\\n')\n"
                    f"if len(passes.read_text().splitlines()) < {attempt}:\n"
                    "    print('tar: ./storage/app/live.bin: file changed as we read it',file=sys.stderr)\n"
                    "    raise SystemExit(1)\n"
                    f"pathlib.Path({str(extension)!r}).write_text('updated')\n"
                    + (f"os.kill({os.getpid()},{int(signum)})\n" if signum is not None else "")
                    + "time.sleep(30)"))
                # Advance only the selected deadline clock after the real copy.
                # Signals use the production handler; neither snapshot nor child is mocked.
                with patch(f"paymenter_backups.{clock_module}.time", wraps=time) as clock:
                    changed_clock_calls = 0
                    def deadline_clock():
                        nonlocal changed_clock_calls
                        if signum is None and extension.read_text() == "updated":
                            changed_clock_calls += 1
                            # The first child clock read may initialize its timer.
                            if clock_module == "engine" or changed_clock_calls > 1:
                                return time.monotonic() + self.settings["capture_timeout"] + 1
                        return time.monotonic()
                    clock.monotonic.side_effect = deadline_clock
                    with self.assertRaises(BackupError) as raised:
                        capture(self.state, self.envelope)
                self.assertEqual(raised.exception.code, code)
                journal = max(self.state.journals(), key=lambda item: item["created_at"])
                self.assertEqual(journal["error"], code)
                self.assertFalse(journal["local_complete"])
                self.assertEqual(passes.read_text().splitlines(), ["copy"] * attempt)
                with open(self.settings["job_lock_paths"][0], "r+b") as contender:
                    fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)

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

    def test_failed_capture_retries_are_bounded(self):
        from paymenter_backups.requests import path as request_path, worker
        self.envelope["tools"]["dump"] = str(self.script("faildump", "raise SystemExit(1)"))
        request = create(self.state, arguments={"mode": "full-quiesced"})
        statuses = []
        for _ in range(3):
            item = json.loads(request_path(self.state, request["request_id"]).read_text())
            atomic_json(request_path(self.state, request["request_id"]), dict(item, status="launching"))
            statuses.append(worker(self.state, self.envelope, request["request_id"])["status"])
        self.assertEqual(statuses, ["deferred", "deferred", "failed"])
        self.assertEqual(len(self.state.journals()), 3)

    def test_full_capture_uses_fixture_launchers_with_invalid_host_timer(self):
        host_systemctl = self.script("host-systemctl", "print(" + repr(json.dumps([
            {"next": None, "left": None, "last": 0, "passed": 0,
             "unit": "invalid.timer", "activates": ""}])) + ")")
        host_crontab = self.script("host-crontab", "raise SystemExit(2)")
        host_tools = {"/usr/bin/systemctl": host_systemctl, "/usr/bin/crontab": host_crontab}
        host_calls = []
        is_file = pathlib.Path.is_file

        def exists(path):
            return str(path) in host_tools or is_file(path)

        def read(command, *args, **kwargs):
            if command[0] in host_tools:
                host_calls.append(command)
                command = [str(host_tools[command[0]]), *command[1:]]
            return run(command, *args, **kwargs)

        with patch("pathlib.Path.is_file", autospec=True, side_effect=exists), \
                patch("paymenter_backups.discovery.run", side_effect=read):
            with self.assertRaisesRegex(BackupError, "job-discovery-incomplete"):
                discovery.systemd(self.app, {})
            self.assertTrue(host_calls)
            host_calls.clear()
            journal = capture(self.state, self.envelope)
            self.assertTrue(journal["service_recovered"])
            self.assertEqual(host_calls, [])

    def test_online_excludes_app_and_maintenance(self):
        self.settings["mode"] = "database-online"
        journal = capture(self.state, self.envelope)
        manifest = verify(self.state, journal["run_id"], True)
        self.assertEqual(set(manifest["payloads"]), {"database.sql"})
        self.assertFalse((self.app / MARKERS[0]).exists())

    def test_online_capture_io_failure_is_not_reported_as_missing_job_locks(self):
        self.settings["mode"] = "database-online"
        save = self.state.save

        def disk_full(journal):
            if journal["phase"] == "capturing":
                raise OSError(errno.ENOSPC, "No space left on device")
            return save(journal)

        with patch.object(self.state, "save", side_effect=disk_full):
            with self.assertRaisesRegex(BackupError, "^capture-failed$"):
                capture(self.state, self.envelope)
        self.assertEqual(self.state.journals()[0]["error"], "capture-failed")

    def test_full_backup_asks_a_bounded_queue_worker_to_finish(self):
        scheduler = pathlib.Path(self.settings["job_lock_paths"][0])
        queue = self.base / "queue.lock"
        queue.touch(mode=0o600)
        self.settings["job_lock_paths"] = [str(scheduler), str(queue)]
        cron = (f"* * * * * /usr/bin/flock {scheduler} /usr/bin/php {self.app}/artisan schedule:run\n"
                f"* * * * * /usr/bin/flock {queue} /usr/bin/php {self.app}/artisan queue:work --max-time=50")
        self.envelope["tools"]["crontab"] = fixed_reply(self.base / "crontab", cron)
        finished, polled = self.base / "job-finished", self.base / "polled"
        # The command line of a real worker: a program named php runs the application's artisan file.
        (self.base / "worker").mkdir()
        php = self.base / "worker/php"
        php.symlink_to(sys.executable)
        # In the middle of a job. Asked to finish, the job runs on for a few polls. "late" listens only once the backup has polled.
        # Until it listens it is like PHP without pcntl, which catches SIGTERM and exits at once.
        (self.app / "artisan").write_text("""import os,pathlib,signal,time
asked, listens, polled = [], os.environ['LISTENS'], pathlib.Path(os.environ['POLLED'])
signal.signal(signal.SIGTERM, lambda *_: os._exit(143))
def listen():
    signal.signal(signal.SIGTERM, lambda *_: asked.append(1))
    signal.signal(signal.SIGCONT, lambda *_: None)
if listens == 'yes': listen()
print('ready', flush=True)
end = time.monotonic() + 50
while time.monotonic() < end and not asked:
    if listens == 'late' and polled.exists(): listen()
    time.sleep(0.02)
time.sleep(0.3)
pathlib.Path(os.environ['FINISHED']).write_text('asked %d' % len(asked))
""")

        def worker(*options, listens, wrapper=()):
            proc = subprocess.Popen(["/usr/bin/flock", str(queue), *wrapper, str(php), str(self.app / "artisan"), "queue:work", *options], stdout=subprocess.PIPE,
                                    start_new_session=True, env={"LISTENS": listens, "POLLED": str(polled), "FINISHED": str(finished)})
            self.addCleanup(proc.stdout.close)
            self.addCleanup(proc.wait)
            self.addCleanup(lambda: proc.poll() is None and os.killpg(proc.pid, signal.SIGKILL))
            self.assertEqual(proc.stdout.readline(), b"ready\n")
            return proc

        def left_alone(reason, *options, **how):
            staying = worker(*options, **how)
            with self.assertRaisesRegex(BackupError, f"^{reason}$"):
                capture(self.state, self.envelope)
            self.assertEqual((staying.poll(), finished.exists()), (None, False), "The worker must be alive and not asked")
            os.killpg(staying.pid, signal.SIGKILL)
            staying.wait()

        self.settings.update(mode="database-online", lock_timeout=0.3)
        with patch("paymenter_backups.maintenance.DATABASE_LOCK_WAIT", 0):
            left_alone("job-lock-busy", "--max-time=50", listens="yes")
        self.settings["mode"] = "full-quiesced"
        # Without pcntl the worker can't finish its job first, and timeout would pass the signal on to it.
        left_alone("job-lock-busy", "--max-time=50", listens="", wrapper=("/usr/bin/timeout", "--foreground", "60"))
        left_alone("continuous-worker-present", listens="yes")
        self.settings["lock_timeout"] = 3
        bounded = worker("--max-time=50", listens="late")
        from paymenter_backups import maintenance
        ask = getattr(maintenance, "ask_bounded_workers_to_finish", None)
        with patch.object(maintenance, "ask_bounded_workers_to_finish", create=True, side_effect=lambda *arguments: (ask(*arguments), polled.touch())):
            self.assertTrue(capture(self.state, self.envelope)["local_complete"], "The backup must run once the worker has left")
        self.assertEqual((bounded.wait(), finished.read_text()), (0, "asked 1"))

    def test_online_waits_for_job_lock_and_defers_without_failed_run(self):
        from paymenter_backups.requests import path as request_path, worker
        self.settings.update(mode="database-online", lock_timeout=0)
        scheduler = pathlib.Path(self.settings["job_lock_paths"][0])
        scheduler.chmod(0o600)
        queue = self.base / "queue.lock"
        queue.touch(mode=0o600)
        self.settings["job_lock_paths"].append(str(queue))
        cron = (f"* * * * * /usr/bin/flock {scheduler} /usr/bin/php {self.app}/artisan schedule:run\n"
                f"* * * * * /usr/bin/flock {queue} /usr/bin/php {self.app}/artisan queue:work --stop-when-empty")
        self.envelope["tools"]["crontab"] = fixed_reply(self.base / "crontab", cron)
        for lock in (scheduler, queue):
            with self.subTest(job=lock.name):
                before = self.state.journals()
                request = create(self.state, arguments={"mode": "database-online"})
                atomic_json(request_path(self.state, request["request_id"]), dict(request, status="launching"))
                with lock.open("r+b") as held, patch("paymenter_backups.maintenance.DATABASE_LOCK_WAIT", 0):
                    fcntl.flock(held, fcntl.LOCK_EX)
                    result = worker(self.state, self.envelope, request["request_id"])
                    self.assertEqual(result["status"], "deferred")
                    self.assertEqual(result["error"], "job-lock-busy")
                    self.assertEqual(self.state.journals(), before)
                journal = capture(self.state, self.envelope)
                self.assertTrue(journal["local_complete"])
                self.assertFalse((self.app / MARKERS[0]).exists())

    def test_online_completes_with_coordinated_scheduler_and_continuous_systemd_queue(self):
        from paymenter_backups.process import app_workers, continuous_workers
        from paymenter_backups.requests import path as request_path, worker
        self.settings.update(mode="database-online", lock_timeout=0)
        scheduler = pathlib.Path(self.settings["job_lock_paths"][0])
        scheduler.chmod(0o600)
        queue = self.base / "continuous-queue.lock"
        queue.touch(mode=0o600)
        php = self.script("continuous-php", "import time; print('ready', flush=True); time.sleep(120)")
        for locked in (False, True):
            with self.subTest(locked=locked):
                self.settings.update(job_lock_paths=[str(scheduler)] + ([str(queue)] if locked else []))
                command = f"/usr/bin/php {self.app}/artisan --quiet -q --no-interaction -n queue:work"
                if locked:
                    command = f"/usr/bin/flock {queue} " + command
                show = (f"Id=paymenter-worker.service\nUser={os.getuid()}\nWorkingDirectory={self.app}\n"
                        f"DynamicUser=no\nLoadState=loaded\nRestart=always\n"
                        f"ExecStart={{ path=/usr/bin/php ; argv[]={command} ; ignore_errors=no ; }}\n")
                self.envelope["tools"]["systemctl"] = str(self.base / "continuous-systemctl")
                pathlib.Path(self.envelope["tools"]["systemctl"]).write_text(f"""#!/bin/sh
case " $* " in
*" --user "*|*" list-timers "*) echo '[]' ;;
*" list-units "*) echo '[{{"unit": "paymenter-worker.service", "active": "active"}}]' ;;
*" list-unit-files "*) echo '[{{"unit_file": "paymenter-worker.service", "state": "enabled"}}]' ;;
*) printf '%s\\n' {shlex.quote(show)} ;;
esac
""")
                pathlib.Path(self.envelope["tools"]["systemctl"]).chmod(0o700)
                argv = [str(php), str(self.app / "artisan"), "--quiet", "-q", "--no-interaction", "-n", "queue:work"]
                if locked:
                    argv = ["/usr/bin/flock", str(queue), *argv]
                proc = subprocess.Popen(argv, cwd=self.app, stdout=subprocess.PIPE, start_new_session=True)
                try:
                    self.assertTrue(select.select([proc.stdout], [], [], 5)[0])
                    self.assertEqual(proc.stdout.readline(), b"ready\n")
                    request = create(self.state, arguments={"mode": "database-online"})
                    atomic_json(request_path(self.state, request["request_id"]), dict(request, status="launching"))
                    with scheduler.open("r+b") as held, patch("paymenter_backups.maintenance.DATABASE_LOCK_WAIT", 0):
                        fcntl.flock(held, fcntl.LOCK_EX)
                        waiting = worker(self.state, self.envelope, request["request_id"])
                    self.assertEqual((waiting["status"], waiting["error"]), ("deferred", "job-lock-busy"))
                    atomic_json(request_path(self.state, request["request_id"]), dict(request, status="launching"))
                    with patch("paymenter_backups.maintenance.DATABASE_LOCK_WAIT", 0):
                        result = worker(self.state, self.envelope, request["request_id"])
                    self.assertEqual(result["status"], "complete", result)
                    self.assertTrue(continuous_workers(self.app))
                    self.assertTrue(app_workers(self.app), "full backups must still see the live writer")
                    self.assertTrue(self.state.journals()[-1]["local_complete"])
                    self.assertIsNone(proc.poll(), "database capture must leave the queue running")
                    self.assertFalse((self.app / MARKERS[0]).exists())
                finally:
                    if proc.poll() is None:
                        os.killpg(proc.pid, signal.SIGTERM)
                    proc.wait(timeout=5)
                    proc.stdout.close()

    def test_online_refuses_finite_queue_options(self):
        self.settings["mode"] = "database-online"
        lock = self.settings["job_lock_paths"][0]
        cron = (f"* * * * * /usr/bin/flock {lock} /usr/bin/php {self.app}/artisan schedule:run\n"
                f"* * * * * /usr/bin/flock {lock} /usr/bin/php {self.app}/artisan queue:work --stop-when-empty --queue=high")
        self.envelope["tools"]["crontab"] = fixed_reply(self.base / "queue-options-crontab", cron)
        with self.assertRaisesRegex(BackupError, "^job-coordination-unverified$"):
            capture(self.state, self.envelope)
        diagnostic = json.loads((self.state.root / "job-coordination.json").read_text())
        self.assertEqual(diagnostic["error"], "job-command-unsupported")

    def test_online_waits_for_finite_queue_named_horizon(self):
        from paymenter_backups.process import app_workers, continuous_workers
        self.settings.update(mode="database-online", lock_timeout=0)
        scheduler = pathlib.Path(self.settings["job_lock_paths"][0])
        scheduler.chmod(0o600)
        queue = self.base / "finite.lock"
        queue.touch(mode=0o600)
        self.settings["job_lock_paths"].append(str(queue))
        php = self.script("worker-php", "import time; print('ready', flush=True); time.sleep(30)")
        # Real flock and /proc workers exercise both admission and the writer scan.
        with contextlib.ExitStack() as children:
            def start(*arguments):
                proc = subprocess.Popen(arguments, cwd=self.app, stdout=subprocess.PIPE, start_new_session=True)
                children.callback(proc.stdout.close)
                children.callback(proc.wait, timeout=5)
                children.callback(os.killpg, proc.pid, signal.SIGTERM)
                self.assertTrue(select.select([proc.stdout], [], [], 5)[0])
                self.assertEqual(proc.stdout.readline(), b"ready\n")
                return proc

            finite = start("/usr/bin/flock", str(queue), str(php), str(self.app / "artisan"),
                           "queue:work", "--stop-when-empty", "--queue", "horizon")
            with queue.open("r+b") as probe:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
            for prefix, artisan in (("", str(self.app / "artisan")), (f"cd {self.app} && ", "artisan")):
                with self.subTest(prefix=prefix):
                    cron = (f"* * * * * /usr/bin/flock {scheduler} /usr/bin/php {self.app}/artisan schedule:run\n"
                            f"* * * * * {prefix}/usr/bin/flock {queue} /usr/bin/php {artisan} queue:work --stop-when-empty")
                    self.envelope["tools"]["crontab"] = fixed_reply(self.base / "horizon-queue-crontab", cron)
                    with patch("paymenter_backups.maintenance.DATABASE_LOCK_WAIT", 0):
                        with self.assertRaisesRegex(BackupError, "^job-lock-busy$"):
                            capture(self.state, self.envelope)
            self.assertFalse(continuous_workers(self.app))
            self.assertTrue(app_workers(self.app, allow_continuous=True))
            horizon = start(str(php), str(self.app / "artisan"), "horizon")
            self.assertTrue(continuous_workers(self.app))
            self.assertIn(horizon.pid, app_workers(self.app))
            self.assertNotIn(horizon.pid, app_workers(self.app, allow_continuous=True))
            self.assertIsNone(finite.poll())

    def test_online_billing_window_defers_and_proven_unconfigured_hosts_still_capture(self):
        self.settings["mode"] = "database-online"
        lock = pathlib.Path(self.settings["job_lock_paths"][0])
        lock.chmod(0o600)
        crontab = self.envelope["tools"]["crontab"]
        now = time.time()
        guard_path = self.state.root / "billing-guard.json"
        guard = json.loads(guard_path.read_text())
        guard["instants"] = [now + 20, now + 172800]
        self.settings.update(job_lock_paths=[str(lock)])
        self.envelope["tools"]["crontab"] = crontab
        atomic_json(guard_path, guard)
        before = self.state.journals()
        with self.assertRaisesRegex(BackupError, "billing-window-protected"):
            capture(self.state, self.envelope)
        self.assertEqual(self.state.journals(), before)
        self.settings["job_lock_paths"] = []
        self.envelope["tools"]["crontab"] = fixed_reply(self.base / "no-jobs", "# no jobs")
        guard_path.unlink()
        self.assertTrue(capture(self.state, self.envelope)["local_complete"])
        from paymenter_backups.presentation import overview
        self.assertEqual(overview(self.state)["database_job_coordination"]["state"], "absent")

    def test_online_discovery_and_verification_failures_never_bypass_known_locks(self):
        from paymenter_backups.requests import path as request_path, worker
        self.settings.update(mode="database-online", lock_timeout=0)
        lock = pathlib.Path(self.settings["job_lock_paths"][0])
        lock.chmod(0o600)
        original_crontab = self.envelope["tools"]["crontab"]
        for failure in ("discovery", "unsafe-lock"):
            with self.subTest(failure=failure):
                self.settings.update(job_lock_paths=[str(lock)])
                self.envelope["tools"]["crontab"] = (str(self.script("broken-crontab", "raise SystemExit(2)"))
                                                       if failure == "discovery" else original_crontab)
                lock.chmod(0o600 if failure == "discovery" else 0o400)
                request = create(self.state, arguments={"mode": "database-online"})
                atomic_json(request_path(self.state, request["request_id"]), dict(request, status="launching"))
                with lock.open("rb") as held:
                    fcntl.flock(held, fcntl.LOCK_EX)
                    result = worker(self.state, self.envelope, request["request_id"])
                self.assertEqual((result["status"], result["error"]), ("deferred", "job-coordination-unverified"))
                self.assertEqual(self.state.journals(), [])
                self.assertIn("job_wait_since", json.loads(request_path(self.state, request["request_id"]).read_text()))
        # An empty override cannot make failed discovery proof of absent setup.
        self.settings["job_lock_paths"] = []
        self.envelope["tools"]["crontab"] = str(self.script("broken-crontab", "raise SystemExit(2)"))
        with self.assertRaisesRegex(BackupError, "job-coordination-unverified"):
            capture(self.state, self.envelope)

    def test_online_outlasts_a_normal_fifty_second_queue_run(self):
        # The wait must be longer than a queue run; a real process and flock prove that capture waits for the lock.
        self.settings["mode"] = "database-online"
        self.assertGreaterEqual(job_lock_wait(self.settings), 50 + 5)
        scheduler = pathlib.Path(self.settings["job_lock_paths"][0])
        scheduler.chmod(0o600)
        queue = self.base / "queue.lock"
        queue.touch(mode=0o600)
        cron = (f"* * * * * /usr/bin/flock -n {scheduler} /usr/bin/php {self.app}/artisan schedule:run\n"
                f"* * * * * /usr/bin/flock -n {queue} /usr/bin/php {self.app}/artisan queue:work --stop-when-empty --max-time=50")
        self.envelope["tools"]["crontab"] = fixed_reply(self.base / "crontab", cron)
        self.settings["job_lock_paths"].append(str(queue))
        done = self.base / "queue-finished"
        php = self.script("queue-php", f"import pathlib,time\nprint('ready', flush=True)\ntime.sleep(1)\npathlib.Path({str(done)!r}).touch()")
        proc = subprocess.Popen(["/usr/bin/flock", "-n", str(queue), str(php), str(self.app / "artisan"),
                                 "queue:work", "--stop-when-empty", "--max-time=50"], stdout=subprocess.PIPE,
                                start_new_session=True)
        try:
            self.assertTrue(select.select([proc.stdout], [], [], 5)[0])
            self.assertEqual(proc.stdout.readline(), b"ready\n")
            journal = capture(self.state, self.envelope)
            self.assertTrue(journal["local_complete"])
            self.assertTrue(done.exists())
            self.assertEqual(proc.wait(timeout=5), 0)
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=5)
            proc.stdout.close()

    def test_online_billing_reserves_the_longer_queue_wait(self):
        self.settings.update(mode="database-online", capture_timeout=300, lock_timeout=15, billing_margin_seconds=0)
        now = time.time()
        guard_path = self.state.root / "billing-guard.json"
        guard = json.loads(guard_path.read_text())
        guard["instants"] = [now + 370, now + 172800]
        atomic_json(guard_path, guard)
        with self.assertRaisesRegex(BackupError, "billing-window-protected"):
            capture(self.state, self.envelope)
        self.assertEqual(self.state.journals(), [])

    def test_waiting_flock_launcher_is_not_a_writer_but_uncoordinated_php_is(self):
        from paymenter_backups.maintenance import coordination
        self.settings["mode"] = "database-online"
        lock = pathlib.Path(self.settings["job_lock_paths"][0])
        lock.chmod(0o600)
        php = self.script("sleeping-php", "import time; print('ready', flush=True); time.sleep(20)")
        # Spawn the launcher only once Backups owns the lock, immediately before its writer scan.
        from paymenter_backups.process import app_workers
        processes = []
        def scan(app, *args, **kwargs):
            if not processes:
                waiter = subprocess.Popen(["/usr/bin/flock", str(lock), str(php), str(self.app / "artisan"), "queue:work"],
                                          stdout=subprocess.PIPE, start_new_session=True)
                processes.append(waiter)
                until = time.monotonic() + 5
                while time.monotonic() < until:
                    if any("->" in line and str(waiter.pid) in line.split()
                           for line in pathlib.Path("/proc/locks").read_text().splitlines()):
                        break
                    time.sleep(0.01)
            return app_workers(app, *args, **kwargs)
        try:
            with patch("paymenter_backups.maintenance.app_workers", side_effect=scan):
                self.assertTrue(capture(self.state, self.envelope)["local_complete"])
            self.assertTrue(select.select([processes[0].stdout], [], [], 5)[0])
            self.assertEqual(processes[0].stdout.readline(), b"ready\n")
            # Stop the cooperating process, then start a real writer without any lock.
            os.killpg(processes[0].pid, signal.SIGTERM)
            processes[0].wait(timeout=5)
            writer = subprocess.Popen([str(php), str(self.app / "artisan"), "queue:work"],
                                      stdout=subprocess.PIPE, start_new_session=True)
            processes.append(writer)
            self.assertTrue(select.select([writer.stdout], [], [], 5)[0])
            self.assertEqual(writer.stdout.readline(), b"ready\n")
            with self.assertRaisesRegex(BackupError, "job-workers-running"):
                with coordination(self.state, self.envelope):
                    self.fail("a real writer was ignored")
        finally:
            for proc in processes:
                if proc.poll() is None:
                    os.killpg(proc.pid, signal.SIGTERM)
                    proc.wait(timeout=5)
                proc.stdout.close()

    def test_online_inventory_and_dump_share_one_deadline(self):
        self.settings.update(mode="database-online", capture_timeout=1.5)
        mysql = pathlib.Path(self.envelope["tools"]["mysql"])
        mysql.write_text(mysql.read_text().replace("import sys", "import time; time.sleep(0.9); import sys"))
        dump = pathlib.Path(self.envelope["tools"]["dump"])
        dump.write_text(dump.read_text().replace("import sys", "import time; time.sleep(0.9); import sys"))
        with self.assertRaisesRegex(BackupError, "child-timeout|capture-timeout"):
            capture(self.state, self.envelope)
        self.assertFalse((self.app / MARKERS[0]).exists())
        with open(self.settings["job_lock_paths"][0], "r+b") as contender:
            fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_operator_replacement_same_bytes_refuses_release(self):
        journal = self.journal()
        path = self.app / MARKERS[0]
        replacement = path.with_name("replacement")
        replacement.write_bytes(path.read_bytes())
        os.replace(replacement, path)
        with self.assertRaisesRegex(BackupError, "maintenance-ownership-uncertain"):
            cleanup(self.state, journal)
        self.assertTrue(path.exists())
        self.assertTrue((self.app / MARKERS[1]).exists())

    def test_recovery_removes_down_then_bootstrap_and_is_idempotent(self):
        journal = self.journal()
        result = recover(self.state, execute=True)
        self.assertEqual(result[0]["action"], "recovered")
        self.assertFalse((self.app / MARKERS[0]).exists())
        self.assertFalse((self.app / MARKERS[1]).exists())
        self.assertEqual(recover(self.state, execute=True), [])

    def test_preexisting_safe_maintenance_is_preserved_in_archive(self):
        run([self.envelope["tools"]["php"], str(self.app / "artisan")], 2)
        originals = {relative: identity(self.app / relative) for relative in MARKERS}
        journal = capture(self.state, self.envelope)
        self.assertEqual({relative: identity(self.app / relative) for relative in MARKERS}, originals)
        self.assertTrue(set(verify(self.state, journal["run_id"], True)["excluded_paths"]).isdisjoint(MARKERS))

    def test_scheduled_initial_maintenance_skips(self):
        run([self.envelope["tools"]["php"], str(self.app / "artisan")], 2)
        with self.assertRaisesRegex(BackupError, "initial-maintenance-scheduled-skip"):
            capture(self.state, self.envelope, scheduled=True)

    def test_failed_dump_restores_service_retains_failure(self):
        self.envelope["tools"]["dump"] = str(self.script("faildump", "import sys;sys.exit(1)"))
        with self.assertRaisesRegex(BackupError, "child-failed"):
            capture(self.state, self.envelope)
        self.assertFalse((self.app / MARKERS[0]).exists())
        self.assertEqual(self.state.journals()[0]["phase"], "failed")
        self.assertFalse(list(self.state.root.rglob("client.cnf")))

    def test_billing_minute_and_stale_guard_refuse(self):
        now = time.time()
        guard_path = self.state.root / "billing-guard.json"
        guard = json.loads(guard_path.read_text())
        guard["instants"] = [now - 20, now + 172800]
        atomic_json(guard_path, guard)
        with self.assertRaisesRegex(BackupError, "billing-window-protected"):
            billing_admission(self.state, self.envelope, now)
        guard["generated_at"] -= 1000
        atomic_json(guard_path, guard)
        with self.assertRaisesRegex(BackupError, "billing-guard-stale"):
            billing_admission(self.state, self.envelope, now)

    def test_inventory_visible_nonzero_and_errors_refuse(self):
        defaults = self.state.root / "dummy.cnf"
        defaults.write_text("")
        for output, code in (("tables\\t0\\nroutines\\t1\\nevents\\t0\\ntriggers\\t0\\nGRANT SELECT", "unsupported-db-objects"), ("broken", "database-inventory-failed")):
            tool = self.script("inv", "print(" + repr(output.replace("\\t", "\t").replace("\\n", "\n")) + ")")
            self.envelope["tools"]["mysql"] = str(tool)
            with self.assertRaisesRegex(BackupError, code):
                inventory(self.envelope, defaults, 2, None)

    def test_inventory_reports_unsupported_driver_separately_from_missing_name(self):
        defaults = self.state.root / "dummy.cnf"
        defaults.write_text("")
        original = dict(self.envelope["database"])
        self.envelope["database"] = {**original, "driver": "pgsql"}
        with self.assertRaisesRegex(BackupError, "database-driver-unsupported"):
            inventory(self.envelope, defaults, 2, None)
        self.envelope["database"] = {**original, "driver": "mariadb", "name": ""}
        with self.assertRaisesRegex(BackupError, "unsupported-database"):
            inventory(self.envelope, defaults, 2, None)
        self.envelope["database"] = original

    def test_inventory_accepts_mariadb_driver(self):
        defaults = self.state.root / "dummy.cnf"
        defaults.write_text("")
        self.envelope["database"]["driver"] = "mariadb"
        self.envelope["tools"]["mysql"] = str(self.script(
            "mariadb-inventory", "print('tables\\t0\\nroutines\\t0\\nevents\\t0\\ntriggers\\t0\\nGRANT SELECT')"))
        result = inventory(self.envelope, defaults, 2, None)
        self.assertEqual(result["counts"], {"tables": 0, "routines": 0, "events": 0, "triggers": 0})

    def test_inventory_omits_mariadb_authentication_hashes(self):
        defaults = self.state.root / "dummy.cnf"
        defaults.write_text("")
        output = "tables\t0\nroutines\t0\nevents\t0\ntriggers\t0\nGRANT SELECT ON fixture.* TO 'user'@'host' IDENTIFIED VIA mysql_native_password USING 'canary-authentication-hash'"
        self.envelope["tools"]["mysql"] = str(self.script("inv-grants", "print(" + repr(output) + ")"))
        result = inventory(self.envelope, defaults, 2, None)
        self.assertNotIn("canary-authentication-hash", json.dumps(result))
        self.assertIn("GRANT SELECT ON fixture.*", result["current_user_grants"][0])

    def test_atime_change_does_not_change_marker_ownership(self):
        path = self.app / "marker"
        path.write_text("value")
        os.utime(path, (1, 2))
        self.assertEqual(identity(path), identity(path))

    def test_acknowledgement_preserves_operator_files(self):
        self.journal()
        before = (self.app / MARKERS[0]).read_bytes()
        result = recover(self.state, run_id="owned", acknowledge=True)
        self.assertEqual(result[0]["action"], "acknowledged")
        self.assertEqual((self.app / MARKERS[0]).read_bytes(), before)

    def test_archive_corruption_refuses(self):
        self.settings["mode"] = "database-online"
        journal = capture(self.state, self.envelope)
        with open(journal["archive_path"], "ab") as stream:
            stream.write(b"corruption")
        with self.assertRaisesRegex(BackupError, "archive-checksum-mismatch"):
            verify(self.state, journal["run_id"])

    def test_truncated_gzip_trailer_refuses_even_with_complete_tar_members(self):
        self.settings["mode"] = "database-online"
        journal = capture(self.state, self.envelope)
        manifest = verify(self.state, journal["run_id"], True)
        archive = pathlib.Path(journal["archive_path"])
        archive.write_bytes(archive.read_bytes()[:-8])
        with self.assertRaisesRegex(BackupError, "archive-unreadable"):
            check_archive(archive, manifest)

    def test_private_binding_and_outside_app(self):
        with self.assertRaisesRegex(BackupError, "private-root-inside-app"):
            State(self.app, self.app / "private")
        alternate = self.base / "another-app"
        alternate.mkdir()
        with self.assertRaisesRegex(BackupError, "installation-mismatch"):
            State(alternate, self.state.root)

    def test_external_symlink_refuses(self):
        (self.app / "bad-link").symlink_to(self.base)
        with self.assertRaisesRegex(BackupError, "external-symlink-target"):
            external_symlinks(self.app)

    def test_budget_monitor_stops_output_and_recovers(self):
        self.settings["local_byte_budget"] = 15000
        self.envelope["tools"]["dump"] = str(self.script("bigdump", "import sys,time\nfor i in range(1000):\n sys.stdout.write('x'*10000);sys.stdout.flush();time.sleep(.005)"))
        with self.assertRaisesRegex(BackupError, "local-byte-budget-exceeded|child-output-limit"):
            capture(self.state, self.envelope)
        self.assertFalse((self.app / MARKERS[0]).exists())

    def test_request_cancel_and_durable_slot(self):
        first = create(self.state, slot="2026-01-01T02:00@UTC")
        second = create(self.state, slot="2026-01-01T02:00@UTC")
        self.assertEqual(first["request_id"], second["request_id"])
        self.assertEqual(cancel(self.state, first["request_id"])["status"], "cancelled")

    def test_recovery_and_retention_preview_create_no_lock_or_state_files(self):
        from paymenter_backups.retention import retention
        before = {str(path.relative_to(self.state.root)) for path in self.state.root.rglob("*")}
        self.assertEqual(recover(self.state), [])
        self.assertEqual(retention(self.state, self.envelope)["delete"], [])
        after = {str(path.relative_to(self.state.root)) for path in self.state.root.rglob("*")}
        self.assertEqual(before, after)


class PureTests(unittest.TestCase):
    def test_dst_gap_skips_and_repeat_runs_once(self):
        import datetime
        settings = engine_settings(schedule_timezone="America/New_York", database_schedule="daily", database_time="02:30", request_max_age=86400)
        gap_end = datetime.datetime(2026, 3, 9, 0, tzinfo=datetime.timezone.utc).timestamp()
        self.assertFalse(any("2026-03-08" in slot for slot, _ in due_slots(settings, gap_end, kind="database")))
        settings["database_time"] = "01:30"
        repeat_end = datetime.datetime(2026, 11, 2, 0, tzinfo=datetime.timezone.utc).timestamp()
        self.assertEqual(sum("2026-11-01" in slot for slot, _ in due_slots(settings, repeat_end, kind="database")), 1)

    def test_native_strings_are_normalized_and_secrets_redacted(self):
        settings = dict(DEFAULTS, capture_timeout="90", upload_s3="0", full_weekdays="[0,3]")
        normalize(settings)
        self.assertEqual(settings["capture_timeout"], 90)
        self.assertFalse(settings["upload_s3"])
        self.assertEqual(settings["full_weekdays"], [0, 3])
        self.assertNotIn("canary", json.dumps(redact({"credentials": {"secret_key": "canary"}, "database": {"password": "canary"}})))
        with self.assertRaisesRegex(BackupError, "tool-path-invalid"):
            validate({"settings": settings, "tools": {"python": "python3"}})


if __name__ == "__main__":
    unittest.main()
