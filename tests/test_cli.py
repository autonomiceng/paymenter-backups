"""The command line works without PHP or the database, survives a stopped capturer, takes secrets on stdin and never leaves the app key out."""
import json
import os
import pathlib
import signal
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

import capture_fixture
from paymenter_backups.common import BackupError
from paymenter_backups.engine import capture, export
from paymenter_backups.cli import dispatch, parser
from paymenter_backups.process import group_members


def process_cmdline(pid):
    try:
        return pathlib.Path(f"/proc/{pid}/cmdline").read_text(errors="replace")
    except (FileNotFoundError, ProcessLookupError):
        return ""


class CLITests(unittest.TestCase):
    def setUp(self):
        self.fixture = capture_fixture.Fixture()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = pathlib.Path(__file__).resolve().parents[1]
        self.command = [sys.executable, "-I", str(self.root / "bin/paymenter-backups"),
            "--app", str(self.fixture.app), "--private-root", str(self.fixture.state.root),
            "--php", "/does/not/exist", "--bridge", "/does/not/exist"]

    def cli(self, *arguments, input=None, command=None):
        result = subprocess.run((command or self.command) + list(arguments),
                    input=json.dumps(input).encode() if input is not None else None,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        return json.loads(result.stdout)

    def test_independent_status_list_verify_and_recover_without_php_database(self):
        self.fixture.settings["mode"] = "database-online"
        journal = capture(self.fixture.state, self.fixture.envelope)
        self.assertTrue(self.cli("verify", journal["run_id"])["verified"])
        self.assertEqual(self.cli("list")[0]["run_id"], journal["run_id"])
        broken = self.fixture.state.run_path(journal["run_id"][:-4] + "0000")
        broken.mkdir(mode=0o700)
        (broken / "journal.json").write_text("{")
        (broken / "journal.json").chmod(0o600)
        listed = self.cli("list")
        self.assertEqual([listed[0]["run_id"], listed[1]["id"]], [journal["run_id"], broken.name], "An unreadable record is named, and the others are still listed")
        (broken / "journal.json").unlink()
        broken.rmdir()
        self.assertFalse(self.cli("status")["unresolved"])
        self.assertEqual(self.cli("recover", "--execute"), [])

    def start_slow_capture(self):
        fixture = self.fixture
        fixture.envelope["tools"]["dump"] = str(fixture.script("slowdump", "import sys,time\nprint('-- dump',flush=True)\ntime.sleep(60)"))
        fixture.settings["capture_timeout"] = 60
        envelope_path = fixture.base / "envelope.json"
        envelope_path.write_text(json.dumps(fixture.envelope))
        script = "import sys,json;sys.path.insert(0,sys.argv[1]);from paymenter_backups.common import State;from paymenter_backups.engine import capture;capture(State(sys.argv[2],sys.argv[3]),json.load(open(sys.argv[4])))"
        capturer = subprocess.Popen([sys.executable, "-I", "-c", script, str(self.root / "src"), str(fixture.app), str(fixture.state.root), str(envelope_path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        def stop():
            if capturer.poll() is None:
                capturer.kill()
            capturer.wait()
        self.addCleanup(stop)
        deadline = time.time() + 5
        journal = None
        while time.time() < deadline:
            journals = fixture.state.journals()
            if journals and journals[0]["phase"] == "capturing" and any("slowdump" in process_cmdline(group["pid"]) for group in journals[0]["groups"]):
                journal = journals[0]
                break
            time.sleep(.02)
        self.assertIsNotNone(journal)
        return capturer, journal

    def test_capturer_sigterm_keeps_service_online_and_records_interruption(self):
        capturer, journal = self.start_slow_capture()
        capturer.send_signal(signal.SIGTERM)
        capturer.wait(timeout=6)
        final = self.fixture.state.journals()[0]
        self.assertTrue(final["service_recovered"])
        self.assertEqual(final["error"], "capture-interrupted")
        self.assertFalse((self.fixture.app / "storage/framework/down").exists())
        self.assertFalse(any(group_members(group) for group in journal["groups"]))

    def test_actual_capturer_sigkill_needs_no_service_recovery(self):
        fixture = self.fixture
        dump = fixture.envelope["tools"]["dump"]
        capturer, journal = self.start_slow_capture()
        capturer.kill()
        capturer.wait()
        deadline = time.time() + 3
        while any(group_members(group) for group in journal["groups"]) and time.time() < deadline:
            time.sleep(.02)
        self.assertFalse((fixture.app / "storage/framework/down").exists())
        self.assertEqual(self.cli("recover"), [])
        self.assertEqual(self.cli("recover", "--auto"), [])
        self.assertFalse((fixture.app / "storage/framework/down").exists())
        self.assertFalse(self.cli("status")["unresolved"])
        # The next capture reclaims the raw work the killed one left.
        payload = fixture.state.run_path(journal["run_id"]) / "payload"
        self.assertTrue(payload.exists())
        fixture.envelope["tools"]["dump"] = dump
        capture(fixture.state, fixture.envelope)
        self.assertFalse(payload.exists())

    def test_config_and_schedule_writes_stdin_and_safe_show(self):
        fixture = self.fixture
        from paymenter_backups.common import atomic_json
        atomic_json(fixture.state.root / 'scheduler.json', {'last_tick_at': time.time(), 'scheduled_tick_at': time.time()})
        atomic_json(fixture.state.root / 'incidents.json', {'schema_version': 1,
            'installation_uuid': fixture.state.uuid, 'checked_at': time.time(), 'active': {}})
        native_settings = fixture.base / "settings.json"
        native_settings.write_text("{}")
        fixture.envelope.update(schema_version=1, owner_uid=os.getuid(), private_root=str(fixture.state.root))
        envelope_path = fixture.base / "envelope.json"
        envelope_path.write_text(json.dumps(fixture.envelope))
        bridge = fixture.base / "bridge.py"
        bridge.write_text(f"""import json, pathlib, sys
if sys.argv[1] == 'credentials-stage':
    print(json.dumps(dict(error='config-coordination-required')), file=sys.stderr)
    sys.exit(1)
env = json.loads(pathlib.Path({str(envelope_path)!r}).read_text())
env['settings'].update(json.loads(pathlib.Path({str(native_settings)!r}).read_text()))
print(json.dumps(env))
""")
        (fixture.app / "artisan").write_text("import json,pathlib,sys\np=pathlib.Path(" + repr(str(native_settings)) + ")\nd=json.loads(p.read_text());d.update(json.load(sys.stdin));p.write_text(json.dumps(d))\nprint(json.dumps({'ok':True}))\n")
        command = self.command[:-4] + ["--php", sys.executable, "--bridge", str(bridge)]
        self.assertTrue(self.cli("config", "set", input={"settings": {"capture_timeout": 20}}, command=command)["updated"])
        self.assertEqual(json.loads(native_settings.read_text())["capture_timeout"], 20)
        refused = subprocess.run(command + ["config", "set"], input=b'{"credentials":{"clear":true}}',
                                 capture_output=True, timeout=10)
        self.assertNotEqual(refused.returncode, 0)
        failure = json.loads(refused.stderr)
        self.assertEqual(failure["error"], "config-write-failed")
        self.assertEqual(failure["detail"]["writer_cause"], "config-coordination-required")
        # The fixture guard includes a billing instant one hour from now. Keep
        # this CLI roundtrip outside it at every UTC time the suite is run.
        schedule_time = time.strftime("%H:%M", time.gmtime(time.time() + 12 * 3600))
        self.cli("schedule", "set", "--kind", "full", input={"time": schedule_time, "weekdays": [0, 2]}, command=command)
        self.cli("schedule", "enable", "--kind", "full", command=command)
        self.assertEqual(self.cli("schedule", "show", command=command)["schedules"]["full"]["schedule"], "daily")
        # A failing reserve check must never trap staff with schedules On.
        saved = self.cli('config', 'set', input={'settings': {'minimum_free_bytes': 2**62}}, command=command)
        self.assertTrue(saved['updated'])
        self.assertEqual(saved['local_storage_error'], 'disk-reserve-exceeded')
        self.cli("schedule", "disable", command=command)
        self.assertEqual(self.cli("schedule", "show", command=command)["schedules"]["full"]["schedule"], "off")
        shown = json.dumps(self.cli("config", "show", command=command))
        self.assertNotIn("fake-canary-secret", shown)

    def test_tar_options_cannot_exclude_app_key(self):
        with patch.dict(os.environ, {"TAR_OPTIONS": "--exclude=.env", "GZIP": "--bad-flag", "MYSQL_PWD": "bad-env-secret"}):
            journal = capture(self.fixture.state, self.fixture.envelope)
        import tarfile, io
        with tarfile.open(journal["archive_path"], "r:gz") as archive:
            inner = archive.extractfile("./app.tar").read()
        with tarfile.open(fileobj=io.BytesIO(inner)) as archive:
            self.assertIn(b"APP_KEY=", archive.extractfile("./.env").read())

    def test_fresh_docroot_policy_refuses_private_root_probe_and_export(self):
        fixture = self.fixture
        public = fixture.base / "public_html"
        public.mkdir()
        from paymenter_backups.common import State
        with self.assertRaisesRegex(BackupError, "private-root-inside-docroot"):
            State(fixture.app, public / "private", extra_docroots=[str(public)])
        self.assertFalse((public / "private").exists())
        fixture.settings["extra_docroots"] = [str(public)]
        fixture.envelope.update(schema_version=1, owner_uid=os.getuid(), private_root=str(fixture.state.root))
        fixture.settings["local_path"] = str(public / "artifacts")
        args = parser().parse_args(["--app", str(fixture.app), "--private-root", str(fixture.state.root), "destination-test"])
        with patch("paymenter_backups.cli.load", return_value=fixture.envelope):
            with self.assertRaisesRegex(BackupError, "destination-inside-docroot"):
                dispatch(args)
        self.assertFalse((public / "artifacts").exists())
        fixture.settings["local_path"] = ""
        fixture.settings["mode"] = "database-online"
        journal = capture(fixture.state, fixture.envelope)
        with self.assertRaisesRegex(BackupError, "export-destination-unsafe"):
            export(State(fixture.app, fixture.state.root, initialize=False), journal["run_id"], public / "kit")


if __name__ == "__main__":
    unittest.main()
