"""Archives stay owner-only, a run id never picks a path, a download needs a current check, delete keeps a verified survivor
and output never lands inside the app or web root."""
import hashlib
import io
import json
import os
import pathlib
import sys
import tarfile
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from paymenter_backups import artifacts, storage
from paymenter_backups import cli
from paymenter_backups.common import BackupError, State, atomic_json, read_json
from paymenter_backups.config import DEFAULTS, normalize
from paymenter_backups.engine import verify
from paymenter_backups.retention import delete_plan, delete_run
from paymenter_backups.storage import prefix


def write_backup(state, directory, run_id, payload=None, created_at=1):
    """A real archive with its manifest and journal, fully verified, without running a capture."""
    payload = payload or b"CREATE TABLE fixture(id INT);\n"
    manifest = {
        "schema_version": 1, "installation_uuid": state.uuid,
        "run_id": run_id, "mode": "database-online", "created_at": created_at,
        "payloads": {"database.sql": {"sha256": hashlib.sha256(payload).hexdigest(), "size": len(payload)}},
    }
    archive = directory / (run_id + ".tar.gz")
    with tarfile.open(archive, "w:gz") as output:
        for name, data in (("database.sql", payload), ("manifest.json", json.dumps(manifest).encode())):
            member = tarfile.TarInfo(name)
            member.size = len(data)
            output.addfile(member, io.BytesIO(data))
    archive.chmod(0o600)
    manifest["archive"] = {"sha256": hashlib.sha256(archive.read_bytes()).hexdigest(), "size": archive.stat().st_size}
    manifest_path = directory / (run_id + ".manifest.json")
    atomic_json(manifest_path, manifest)
    state.run_path(run_id).mkdir(mode=0o700)
    state.save({"run_id": run_id, "installation_uuid": state.uuid, "mode": "database-online",
                "created_at": created_at, "phase": "complete", "local_complete": True,
                "service_recovered": True, "remote_delivered": False,
                "archive_path": str(archive), "manifest_path": str(manifest_path)})
    with state.lock():
        verify(state, run_id, record=True)
    return archive, manifest_path


class AdminArtifactContracts(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="backup-admin-test-")
        self.addCleanup(temporary.cleanup)
        # No test here cuts the power, so none waits for the disk.
        patched = patch.object(os, "fsync")
        patched.start()
        self.addCleanup(patched.stop)
        self.base = pathlib.Path(temporary.name)
        self.app = self.base / "app"
        (self.app / "public").mkdir(parents=True)
        self.state = State(self.app, self.base / "private")
        self.directory = self.state.root / "artifacts"
        self.directory.mkdir(mode=0o700)
        self.envelope = {"settings": dict(DEFAULTS)}
        normalize(self.envelope["settings"])

    def backup(self, run_id, payload=None, created_at=1):
        return write_backup(self.state, self.directory, run_id, payload, created_at)

    def test_archive_and_manifest_require_exact_0600(self):
        archive, manifest = self.backup("owned")
        for target in (archive, manifest):
            for mode in (0o400, 0o700, 0o644):
                with self.subTest(file=target.name, mode=oct(mode)):
                    target.chmod(mode)
                    try:
                        with self.assertRaises(BackupError):
                            with artifacts.open_archive(self.state, "owned"):
                                pass
                    finally:
                        target.chmod(0o600)

    def test_run_ids_never_select_paths(self):
        self.backup("owned")
        for run_id in ("../owned", "/owned", "owned/../../public", "owned\x00", ""):
            with self.subTest(run_id=run_id), self.assertRaisesRegex(BackupError, "invalid-run-id"):
                with artifacts.open_archive(self.state, run_id):
                    pass
        with self.assertRaisesRegex(BackupError, "run-not-found"):
            with artifacts.open_archive(self.state, "missing"):
                pass

    def test_delete_refuses_when_only_survivor_is_corrupt(self):
        first, _ = self.backup("first", created_at=1)
        survivor, _ = self.backup("survivor", created_at=2)
        with survivor.open("ab") as output:
            output.write(b"corruption")
        with self.assertRaisesRegex(BackupError, "delete-no-verified-survivor"):
            delete_run(self.state, self.envelope, "first")
        self.assertTrue(first.exists())
        self.assertNotIn("delete_intent", artifacts.journal(self.state, "first"))

    def remote_objects(self, *run_ids):
        self.envelope["settings"].update(destination="s3", s3_bucket="fixture-only-bucket")
        base = prefix(self.state, self.envelope)
        objects = {}
        for run_id in run_ids:
            item = artifacts.journal(self.state, run_id)
            item.update(remote_delivered=True, remote={"bucket": "fixture-only-bucket",
                        "archive_key": base + run_id + ".tar.gz", "manifest_key": base + run_id + ".manifest.json",
                        "scope": storage.remote_scope(self.state, self.envelope)})
            self.state.save(item)
            objects[item["remote"]["archive_key"]] = pathlib.Path(item["archive_path"]).read_bytes()
            objects[item["remote"]["manifest_key"]] = json.dumps(read_json(item["manifest_path"]), sort_keys=True, indent=2).encode() + b"\n"
        return base, objects

    def test_delete_keeps_latest_remote_copy(self):
        self.backup("first", created_at=1)
        latest, _ = self.backup("latest", created_at=2)
        self.remote_objects("first", "latest")
        self.assertEqual(delete_plan(self.state, self.envelope, "latest")["refusal"], "delete-latest-remote-copy")
        with patch.object(storage, "client") as client:
            with self.assertRaisesRegex(BackupError, "delete-latest-remote-copy"):
                delete_run(self.state, self.envelope, "latest")
            client.assert_not_called()
        self.assertTrue(latest.exists())

    def test_delete_removes_only_verified_owned_remote_objects_manifest_first(self):
        first, _ = self.backup("first", created_at=1)
        latest, _ = self.backup("latest", created_at=2)
        base, objects = self.remote_objects("first", "latest")
        marker = base + "lastmanifest.json"
        foreign = "another-installation/foreign.tar.gz"
        objects.update({marker: b"latest marker", foreign: b"foreign object"})
        trace = []

        class Remote:
            def get_object(self, *, Bucket, Key):
                self_bucket = Bucket
                if self_bucket != "fixture-only-bucket":
                    raise AssertionError("wrong bucket")
                return {"Body": io.BytesIO(objects[Key])}

            def delete_object(self, *, Bucket, Key):
                if Bucket != "fixture-only-bucket":
                    raise AssertionError("wrong bucket")
                trace.append(Key)
                del objects[Key]

        with patch.object(storage, "client", return_value=Remote()):
            result = delete_run(self.state, self.envelope, "first")
        self.assertTrue(result["deleted"])
        self.assertEqual(trace, [base + "first.manifest.json", base + "first.tar.gz"])
        self.assertFalse(first.exists())
        self.assertTrue(latest.exists())
        self.assertIn(base + "latest.tar.gz", objects)
        self.assertIn(base + "latest.manifest.json", objects)
        self.assertEqual(objects[marker], b"latest marker")
        self.assertEqual(objects[foreign], b"foreign object")

    def test_stream_requires_current_full_verification_before_any_output(self):
        archive, _ = self.backup("owned")
        archive.touch()
        with tempfile.TemporaryFile() as output:
            with self.assertRaisesRegex(BackupError, "verification-required"):
                artifacts.stream(self.state, "owned", output.fileno())
            self.assertEqual(output.tell(), 0)

    def test_delete_retry_rechecks_survivor_after_partial_failure(self):
        first, first_manifest = self.backup("first", created_at=1)
        survivor, _ = self.backup("survivor", created_at=2)
        unlink = os.unlink

        def fail_archive_once(path, *args, **kwargs):
            if os.fspath(path) in (str(first), first.name):
                raise OSError("fixture failure after manifest removal")
            return unlink(path, *args, **kwargs)

        with patch.object(os, "unlink", fail_archive_once):
            with self.assertRaisesRegex(BackupError, "delete-local-delete-failed"):
                delete_run(self.state, self.envelope, "first")
        self.assertFalse(first_manifest.exists())
        self.assertTrue(first.exists())
        self.assertIn("delete_intent", artifacts.journal(self.state, "first"))
        with survivor.open("ab") as output:
            output.write(b"corruption after first deletion attempt")
        with self.assertRaisesRegex(BackupError, "delete-no-verified-survivor"):
            delete_run(self.state, self.envelope, "first")
        self.assertTrue(first.exists())


class AdminConfigContracts(unittest.TestCase):
    def envelope(self):
        settings = dict(DEFAULTS, full_weekdays=[0], job_lock_paths=[], extra_docroots=[])
        return {"settings": settings, "tools": {name: sys.executable for name in ("python", "php", "dump", "mysql", "tar", "gzip")}}

    def test_config_check_refuses_output_inside_app_or_public_root_before_writes(self):
        with tempfile.TemporaryDirectory(prefix="backup-config-test-") as temporary:
            base = pathlib.Path(temporary)
            app = base / "app"
            (app / "public").mkdir(parents=True)
            other_public = base / "other-public"
            other_public.mkdir()
            state = State(app, base / "private")
            envelope = self.envelope()
            envelope["app"] = str(app)
            envelope["settings"]["extra_docroots"] = [str(other_public)]
            args = SimpleNamespace(app=str(app), private_root=str(state.root))
            for output in (app / "backups", app / "public" / "backups", other_public / "backups"):
                with self.subTest(output=output):
                    with patch.object(cli, "bridge", return_value=envelope):
                        with self.assertRaises(BackupError):
                            cli.check_config(args, state, {"settings": {"local_path": str(output)}})
                    self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
