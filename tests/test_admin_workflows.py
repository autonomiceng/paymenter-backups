"""Download sends only the recorded bytes, a queued check never invents success, the overview shows only display
fields, and delete keeps a verified survivor, finishes after an interruption and waits while another worker holds the
backups."""
import json
import os
import pathlib
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

import capture_fixture
from paymenter_backups import artifacts, engine
from paymenter_backups.common import BackupError, atomic_json, read_json
from paymenter_backups.config import redact
from paymenter_backups.engine import capture
from paymenter_backups.presentation import overview
from paymenter_backups.requests import create, list_requests, worker
from paymenter_backups.retention import delete_run, retention
from test_admin_contracts import write_backup

ROOT = pathlib.Path(__file__).resolve().parents[1]


class AdminWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.fixture = capture_fixture.Fixture()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.state = self.fixture.state
        self.envelope = self.fixture.envelope
        self.fixture.settings["mode"] = "database-online"

    def backup(self, payload_bytes=None):
        if payload_bytes:
            # Random bytes keep the gzip archive larger than one stream chunk.
            self.envelope["tools"]["dump"] = str(self.fixture.script("bigdump", "import os,sys\nsys.stdout.buffer.write(os.urandom(%d))" % payload_bytes))
        journal = capture(self.state, self.envelope)
        time.sleep(0.01)
        return journal

    def prepared(self, created_at):
        """A verified backup for tests where how it was captured doesn't matter."""
        run_id = "prepared-" + str(created_at)
        write_backup(self.state, engine.destination(self.state, self.envelope), run_id, created_at=created_at)
        return self.journal(run_id)

    def journal(self, run_id):
        return read_json(self.state.run_path(run_id) / "journal.json")

    def stream_bytes(self, run_id, **kwargs):
        reader, writer = os.pipe()
        chunks = []
        try:
            import threading
            def drain():
                for chunk in iter(lambda: os.read(reader, 1 << 20), b""):
                    chunks.append(chunk)
            thread = threading.Thread(target=drain)
            thread.start()
            try:
                artifacts.stream(self.state, run_id, writer, **kwargs)
            finally:
                os.close(writer)
                thread.join()
        finally:
            os.close(reader)
        data = b"".join(chunks)
        header, _, body = data.partition(b"\n")
        return json.loads(header), body

    def cli(self, *arguments, input_bytes=None, check=True):
        command = [sys.executable, "-I", str(ROOT / "bin/paymenter-backups"), "--app", str(self.fixture.app),
                   "--private-root", str(self.state.root), "--php", "/does/not/exist", "--bridge", "/does/not/exist"]
        result = subprocess.run(command + list(arguments), input=input_bytes, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
        if check:
            self.assertEqual(result.returncode, 0, result.stderr.decode())
        return result

    def test_capture_records_identity_and_download_streams_exact_verified_bytes(self):
        journal = self.backup(3 * 1024 * 1024)
        recorded = self.journal(journal["run_id"])["verification"]
        self.assertEqual(recorded["source"], "capture")
        self.assertEqual(recorded["identity"]["inode"], os.stat(journal["archive_path"]).st_ino)
        header, body = self.stream_bytes(journal["run_id"])
        archive = pathlib.Path(journal["archive_path"]).read_bytes()
        self.assertEqual(body, archive)
        self.assertEqual(header["size"], len(archive))
        self.assertEqual(header["filename"], "paymenter-backup-" + journal["run_id"] + ".tar.gz")
        # The public helper command streams the same bytes through a pipe and audits the actor.
        result = self.cli("artifact-stream", journal["run_id"], "--actor", "7")
        self.assertEqual(result.stdout.partition(b"\n")[2], archive)
        audit = [json.loads(line) for line in (self.state.root / "audit.jsonl").read_text().splitlines()]
        self.assertEqual(audit[-1], {"at": audit[-1]["at"], "event": "download", "run_id": journal["run_id"], "actor": 7, "outcome": "complete", "bytes": len(archive)})

    def launch(self, request):
        item = read_json(self.state.root / "requests" / (request["request_id"] + ".json"))
        item["status"] = "launching"
        atomic_json(self.state.root / "requests" / (request["request_id"] + ".json"), item)
        return worker(self.state, self.envelope, request["request_id"])

    def test_a_queued_delete_waits_while_another_worker_holds_the_run_lock(self):
        older, _ = self.prepared(1), self.prepared(2)
        request = create(self.state, "delete", {"run_id": older["run_id"], "execute": True})
        with self.state.lock():
            pid = os.fork()
            if pid == 0:
                try:
                    result = self.launch(request)
                    os._exit(0 if result["status"] == "deferred" and result["error"] == "busy" else 1)
                except BaseException:
                    os._exit(2)
            _, status = os.waitpid(pid, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0)
        self.assertTrue(pathlib.Path(older["archive_path"]).exists())

    def test_stream_withholds_final_chunk_when_bytes_differ_from_record(self):
        journal = self.backup(3 * 1024 * 1024)
        archive = pathlib.Path(journal["archive_path"])
        data = bytearray(archive.read_bytes())
        data[-100] ^= 0xFF
        archive.write_bytes(bytes(data))
        # Simulate a stale record that still matches the descriptor identity.
        with patch.object(artifacts, "verification_current", return_value=True):
            with self.assertRaisesRegex(BackupError, "archive-changed-during-download"):
                self.stream_bytes(journal["run_id"])
            reader, writer = os.pipe()
            received = b""
            try:
                with self.assertRaises(BackupError):
                    import threading
                    chunks = []
                    thread = threading.Thread(target=lambda: chunks.extend(iter(lambda: os.read(reader, 1 << 20), b"")))
                    thread.start()
                    try:
                        artifacts.stream(self.state, journal["run_id"], writer)
                    finally:
                        os.close(writer)
                        thread.join()
                received = b"".join(chunks).partition(b"\n")[2]
            finally:
                os.close(reader)
        self.assertLess(len(received), len(data))
        self.assertEqual(received, bytes(data[:len(received)]))

    def test_queued_verification_records_damage_without_inventing_success(self):
        journal = self.backup()
        archive = pathlib.Path(journal["archive_path"])
        data = bytearray(archive.read_bytes())
        data[len(data) // 2] ^= 0xFF
        archive.write_bytes(bytes(data))
        request = create(self.state, "verify", {"run_id": journal["run_id"]})
        self.assertEqual(self.launch(request)["status"], "failed")
        item = self.journal(journal["run_id"])
        self.assertNotIn("verification", item)
        self.assertEqual(item["verification_error"]["code"], "archive-checksum-mismatch")
        summary = overview(self.state)
        self.assertEqual(summary["runs"][0]["status"], "damaged")
        self.assertEqual(summary["runs"][0]["download"], "verify")

    def test_overview_whitelists_presentation_fields(self):
        self.fixture.settings["mode"] = "full-quiesced"
        first = capture(self.state, self.envelope)
        failing = dict(self.envelope, tools=dict(self.envelope["tools"], dump=str(self.fixture.script("faildump", "import sys\nsys.exit(3)"))))
        with self.assertRaises(BackupError):
            capture(self.state, failing)
        create(self.state, "verify", {"run_id": first["run_id"], "actor": 3})
        offline = overview(self.state)
        text = json.dumps(offline)
        for forbidden in (str(self.state.root), str(self.fixture.app), "fake-canary-secret", "GRANT", "payload",
                          "archive_path", "manifest_path", '"pid"', "boot_id", "owned_markers", read_json(first["manifest_path"])["archive"]["sha256"]):
            self.assertNotIn(forbidden, text)
        statuses = [item["status"] for item in offline["runs"]]
        self.assertEqual(sorted(statuses), ["failed", "ready"])
        ready = next(item for item in offline["runs"] if item["status"] == "ready")
        self.assertEqual((ready["mode"], ready["download"], ready["verification_source"]), ("full-quiesced", "ready", "capture"))
        self.assertEqual(ready["size"], os.stat(first["archive_path"]).st_size)
        failed = next(item for item in offline["runs"] if item["status"] == "failed")
        self.assertEqual(failed["error"], "child-failed")
        self.assertEqual(offline["requests"][0]["action"], "verify")
        self.assertEqual(offline["requests"][0]["actor"], 3)
        self.assertFalse(offline["configuration"]["available"])
        # Configuration readiness adds booleans and nonsecret settings only.
        self.envelope["credentials"] = {"access_key": "ACCESS-CANARY", "secret_key": "SECRET-CANARY"}
        configured = overview(self.state, self.envelope)
        text = json.dumps(configured)
        self.assertNotIn("CANARY", text)
        self.assertTrue(configured["configuration"]["saved_keys"]["s3"])
        # The CLI redacts sensitive key names in all output; the overview must survive it intact.
        self.assertEqual(redact(configured), configured)
        self.assertIn("database-online", configured["configuration"]["admission"])

    def test_delete_request_removes_only_target_after_full_survivor_verification(self):
        older, newer = self.backup(), self.backup()
        keep = self.fixture.settings["retention_keep_database"]
        refused = self.cli("requests", "create", "--action", "delete", input_bytes=json.dumps({"run_id": older["run_id"]}).encode(), check=False)
        self.assertIn(b"delete-confirmation-required", refused.stdout + refused.stderr)
        self.assertEqual(list_requests(self.state), [])
        request = create(self.state, "delete", {"run_id": older["run_id"], "execute": True, "actor": 1})
        again = create(self.state, "delete", {"run_id": older["run_id"], "execute": True, "actor": 2})
        self.assertEqual(request["request_id"], again["request_id"])
        self.assertEqual(self.launch(request)["status"], "complete")
        self.assertFalse(pathlib.Path(older["archive_path"]).exists())
        self.assertFalse(pathlib.Path(older["manifest_path"]).exists())
        self.assertTrue(pathlib.Path(newer["archive_path"]).exists())
        item = self.journal(older["run_id"])
        self.assertEqual((item["retained_deleted"], item["deletion"]["reason"], item["delete_intent"]["survivor"]), (True, "manual", newer["run_id"]))
        self.assertEqual(self.journal(newer["run_id"])["verification"]["source"], "verify")
        self.assertEqual(self.fixture.settings["retention_keep_database"], keep)
        self.assertEqual([entry["status"] for entry in overview(self.state)["runs"]], ["ready", "deleted"])

    def test_interrupted_delete_persists_intent_and_resumes(self):
        older, newer = self.prepared(1), self.prepared(2)
        unlink = os.unlink
        def fault(path, *args, dir_fd=None, **kwargs):
            # Removal is relative to the verified directory descriptor.
            if dir_fd is not None and path == pathlib.Path(older["archive_path"]).name:
                raise OSError("disposable fault")
            return unlink(path, *args, dir_fd=dir_fd, **kwargs)
        with patch("os.unlink", fault):
            with self.assertRaisesRegex(BackupError, "delete-local-delete-failed"):
                delete_run(self.state, self.envelope, older["run_id"])
        item = self.journal(older["run_id"])
        self.assertIn("delete_intent", item)
        self.assertFalse(pathlib.Path(older["manifest_path"]).exists())
        self.assertEqual(overview(self.state)["runs"][1]["status"], "delete-interrupted")
        # Retention neither verifies nor counts a backup with a manual delete intent.
        self.assertEqual(retention(self.state, self.envelope)["keep"], [newer["run_id"]])
        request = create(self.state, "delete", {"run_id": older["run_id"], "execute": True})
        self.assertEqual(self.launch(request)["status"], "complete")
        self.assertFalse(pathlib.Path(older["archive_path"]).exists())
        self.assertTrue(self.journal(older["run_id"])["retained_deleted"])


if __name__ == "__main__":
    unittest.main()
