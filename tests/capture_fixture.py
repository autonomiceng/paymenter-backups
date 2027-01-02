"""An application with fake PHP and database tools, one job lock and a billing guard, for capture tests."""
import importlib.util
import json
import os
import pathlib
import shlex
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from paymenter_backups.common import State, atomic_json, identity
from paymenter_backups.config import DEFAULTS, billing_fingerprint, normalize
from paymenter_backups.maintenance import MARKERS

# The command somebody restores with on a server without Backups. It shares no code with the engine.
SPEC = importlib.util.spec_from_file_location("standalone_restore", pathlib.Path(__file__).resolve().parents[1] / "extension/Backups/runtime/restore.py")
restore = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(restore)

EMPTY_SYSTEMCTL = str(pathlib.Path(__file__).resolve().parent / 'fixtures' / 'empty-systemctl')


def fixed_reply(path, output):
    """A tool that only prints. A shell starts far sooner than Python."""
    path.write_text("#!/bin/sh\nprintf '%s\\n' " + shlex.quote(output) + "\n")
    path.chmod(0o700)
    return str(path)


def no_disk_waits(test):
    """No unit test cuts the power, so none waits for the disk."""
    patched = patch.object(os, "fsync")
    patched.start()
    test.addCleanup(patched.stop)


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
        no_disk_waits(self)
        self.base = pathlib.Path(self.temporary.name)
        self.app = self.base / "app"
        (self.app / "storage/framework").mkdir(parents=True)
        (self.app / "database/migrations").mkdir(parents=True)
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
        self.envelope["tools"]["systemctl"] = EMPTY_SYSTEMCTL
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
