"""A copy goes only while a verified survivor stays and the newest S3 copy always stays, Get returns the exact bytes
and a missed schedule still catches up with the settings saved last."""
import copy
import datetime
import io
import json
import pathlib
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
import test_admin_contracts as archive_fixture
from capture_fixture import both, engine_settings
from paymenter_backups import artifacts, discovery, disk, requests, retention, retrieval, storage
from paymenter_backups.common import BackupError, read_json
from paymenter_backups.engine import destination
from paymenter_backups.presentation import overview


class MissingObject(Exception):
    response = {"Error": {"Code": "NoSuchKey"}}


class ObjectStore:
    def __init__(self):
        self.objects = {}
        self.trace = []
        self.fail_put = False
        self.fail_delete_key = None
        self.bytes_read = {}

    def put_object(self, Bucket, Key, Body, **_):
        self.trace.append(("put", Bucket, Key))
        if self.fail_put:
            raise OSError("controlled upload failure")
        self.objects[(Bucket, Key)] = Body.read() if hasattr(Body, "read") else bytes(Body)
        return {}

    def get_object(self, Bucket, Key):
        self.trace.append(("get", Bucket, Key))
        if (Bucket, Key) not in self.objects:
            raise MissingObject()
        store = self

        class Body(io.BytesIO):
            def read(self, size=-1):
                data = super().read(size)
                store.bytes_read[Key] = store.bytes_read.get(Key, 0) + len(data)
                return data

        data = self.objects[(Bucket, Key)]
        return {"Body": Body(data), "ContentLength": len(data)}

    def head_object(self, Bucket, Key):
        self.trace.append(("head", Bucket, Key))
        if (Bucket, Key) not in self.objects:
            raise MissingObject()
        return {"ContentLength": len(self.objects[(Bucket, Key)])}

    def delete_object(self, Bucket, Key):
        self.trace.append(("delete", Bucket, Key))
        if Key == self.fail_delete_key:
            raise OSError("controlled interruption after manifest deletion")
        self.objects.pop((Bucket, Key), None)
        return {}


class RetentionLifecycle(unittest.TestCase):
    def setUp(self):
        self.fixture = archive_fixture.AdminArtifactContracts()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.state = self.fixture.state
        self.envelope = {"settings": engine_settings(upload_s3=True, destination="s3", s3_encryption=False, s3_bucket="fixture",
            s3_endpoint="https://first.invalid", plaintext_offsite_acknowledged=True,
            minimum_free_bytes=0, local_byte_budget=1024**3, **both(retention_keep=1, s3_retention_policy="keep-all"))}
        self.fixture.directory = destination(self.state, self.envelope)
        # Slots and copies are the subject here, never the jobs of the host that runs the test.
        patched = patch.object(discovery, "refresh_cache")
        patched.start()
        self.addCleanup(patched.stop)
        self.store = ObjectStore()
        patched = patch.object(storage, "client", return_value=self.store)
        patched.start()
        self.addCleanup(patched.stop)

    def backup(self, run_id, created_at, deliver=True):
        archive, manifest = self.fixture.backup(run_id, created_at=created_at)
        if deliver:
            storage.deliver(self.state, self.envelope, run_id)
        return archive, manifest

    def item(self, run_id):
        return artifacts.journal(self.state, run_id)

    def object(self, run_id, suffix=".tar.gz"):
        return ("fixture", storage.prefix(self.state, self.envelope) + run_id + suffix)

    def test_s3_age_expiry_preserves_local_download_bytes(self):
        self.envelope["settings"].update(both(retention_keep=3, s3_retention_policy="age", s3_retention_days=30))
        older, _ = self.backup("older", time.time() - 60 * 86400)
        self.backup("newer", time.time())
        # The pointer in S3 already names the newest copy before any cleanup runs.
        self.assertEqual(json.loads(self.store.objects[self.object("lastmanifest", ".json")])["run_id"], "newer")
        expected = older.read_bytes()
        retention.retention(self.state, self.envelope, execute=True)
        self.assertNotIn(self.object("older"), self.store.objects)
        self.assertIn(self.object("newer"), self.store.objects)
        self.assertEqual(older.read_bytes(), expected)
        with tempfile.TemporaryFile() as output:
            artifacts.stream(self.state, "older", output.fileno())
            output.seek(0)
            output.readline()
            self.assertEqual(output.read(), expected)

        # A shorter S3 policy can expire the remote copy several runs before the local one.
        self.backup("third", time.time() + 1)
        self.backup("fourth", time.time() + 2)
        upload = requests.create(self.state, "deliver", {"run_id": "older"})
        self.assertNotIn("older", retention.retention(self.state, self.envelope)["local_delete"])
        retention.retention(self.state, self.envelope, execute=True)
        self.assertEqual(older.read_bytes(), expected)
        requests.cancel(self.state, upload["request_id"])
        retention.retention(self.state, self.envelope, execute=True)
        self.assertFalse(older.exists())
        self.assertTrue(self.item("newer")["local_complete"])

    def local_copy_after_s3_expiry(self):
        self.envelope["settings"].update(both(retention_keep=2, s3_retention_policy="count", s3_retention_keep=1))
        older, _ = self.backup("older", 10)
        self.backup("newer", 20)
        retention.retention(self.state, self.envelope, execute=True)
        self.assertNotIn(self.object("older"), self.store.objects)
        return older

    def test_upload_queued_during_s3_check_keeps_its_source(self):
        older = self.local_copy_after_s3_expiry()
        expected = older.read_bytes()
        self.backup("third", 30)
        get_object = self.store.get_object

        def queue_during_read(Bucket, Key):
            if (Bucket, Key) == self.object("newer"):
                requests.create(self.state, "deliver", {"run_id": "older"})
            return get_object(Bucket, Key)

        with patch.object(self.store, "get_object", queue_during_read):
            result = retention.retention(self.state, self.envelope, execute=True)
        self.assertEqual(older.read_bytes(), expected)
        self.assertEqual(result["removed"]["s3"], ["newer"])
        self.assertEqual(result["skipped"], [])

    def test_retrieval_can_queue_while_cleanup_hashes_another_archive(self):
        remote, _ = self.backup("remote", 10)
        self.backup("older", 20)
        retention.retention(self.state, self.envelope, execute=True)
        self.assertFalse(remote.exists())
        self.backup("newer", 30)
        digest = artifacts.digest_owned

        def queue_during_hash(location, name, seen):
            requests.create(self.state, "retrieve", {"run_id": "remote"})
            return digest(location, name, seen)

        with patch.object(artifacts, "digest_owned", queue_during_hash):
            result = retention.retention(self.state, self.envelope, execute=True)
        queued = requests.list_requests(self.state)
        self.assertEqual([(job["action"], job["arguments"]["run_id"]) for job in queued], [("retrieve", "remote")])
        self.assertEqual(result["removed"]["local"], ["older"])

    def test_upload_queued_during_cleanup_verification_keeps_its_source(self):
        older = self.local_copy_after_s3_expiry()
        expected = older.read_bytes()
        self.envelope["settings"].update(both(retention_keep=1))
        verify = retention.verify

        def queue_during_check(state, run_id, record):
            if run_id == "older":
                requests.create(state, "deliver", {"run_id": run_id})
            return verify(state, run_id, record=record)

        with patch.object(retention, "verify", queue_during_check):
            retention.retention(self.state, self.envelope, execute=True)
        self.assertEqual(older.read_bytes(), expected)

    def test_s3_age_expiry_keeps_the_newest_copy_when_every_copy_is_past_the_limit(self):
        self.envelope["settings"].update(both(retention_keep=3, s3_retention_policy="age", s3_retention_days=30))
        self.backup("older", time.time() - 90 * 86400)
        self.backup("newer", time.time() - 60 * 86400)
        retention.retention(self.state, self.envelope, execute=True)
        self.assertNotIn(self.object("older"), self.store.objects)
        self.assertIn(self.object("newer"), self.store.objects)

    def test_changed_endpoint_refuses_remote_operations_with_same_bucket_and_keys(self):
        self.backup("older", 10)
        self.backup("newer", 20)
        before = copy.deepcopy(self.store.objects)
        self.envelope["settings"]["s3_endpoint"] = "https://second.invalid"
        self.store.trace.clear()
        with self.assertRaises(BackupError):
            retention.delete_run(self.state, self.envelope, "older", location="s3")
        with self.assertRaises(BackupError):
            storage.deliver(self.state, self.envelope, "older")
        self.assertEqual(self.store.objects, before)
        self.assertEqual(self.store.trace, [])

    def test_failed_upload_source_survives_independent_local_retention(self):
        older, _ = self.backup("failed", 10, deliver=False)
        self.store.fail_put = True
        with self.assertRaises(BackupError):
            storage.deliver(self.state, self.envelope, "failed")
        self.store.fail_put = False
        self.backup("newer", 20)
        retention.retention(self.state, self.envelope, execute=True)
        self.assertTrue(older.exists())
        self.assertTrue(self.item("failed")["local_complete"])

    def test_local_delete_requires_a_verified_local_survivor(self):
        target, _ = self.backup("target", 10)
        survivor, _ = self.backup("survivor", 20)
        survivor.write_bytes(b"damaged local copy; its S3 copy is still valid")
        with self.assertRaises(BackupError):
            retention.delete_run(self.state, self.envelope, "target", location="local")
        self.assertTrue(target.exists())
        self.assertIn(self.object("survivor"), self.store.objects)

    def test_remote_delete_requires_a_verified_remote_survivor(self):
        self.backup("target", 10)
        self.backup("survivor", 20)
        damaged = bytearray(self.store.objects[self.object("survivor")])
        damaged[len(damaged) // 2] ^= 1
        self.store.objects[self.object("survivor")] = bytes(damaged)
        with self.assertRaises(BackupError):
            retention.delete_run(self.state, self.envelope, "target", location="s3")
        self.assertIn(self.object("target"), self.store.objects)
        self.assertTrue(self.item("target")["local_complete"])

    def test_remote_retrieval_recreates_exact_bytes_with_download_lease(self):
        older, _ = self.backup("older", 10)
        self.backup("newer", 20)
        expected = older.read_bytes()
        retention.retention(self.state, self.envelope, execute=True)
        retrieval.retrieve(self.state, self.envelope, "older")
        self.assertEqual(older.read_bytes(), expected)
        self.assertEqual(older.stat().st_mode & 0o777, 0o600)
        self.assertGreaterEqual(self.item("older")["local_download_until"], time.time() + 23 * 3600)
        retention.retention(self.state, self.envelope, execute=True)
        self.assertTrue(older.exists())

    def test_scheduler_outage_still_catches_up_unchanged_schedule(self):
        before = datetime.datetime(2026, 10, 14, 1, 55, tzinfo=datetime.timezone.utc).timestamp()
        after = before + 65 * 60
        self.envelope["settings"].update(database_schedule="daily", database_time="02:00")
        with patch.object(requests, "detach", return_value=99999999):
            with patch.object(requests.time, "time", return_value=before):
                requests.tick(self.state, self.envelope, ["unused-fixture-command"])
            self.assertEqual(requests.list_requests(self.state), [])
            with patch.object(requests.time, "time", return_value=after):
                requests.tick(self.state, self.envelope, ["unused-fixture-command"])
        items = requests.list_requests(self.state)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["slot_at"], before + 5 * 60)

    def test_tick_refreshes_stale_configuration_without_resetting_newer_epoch(self):
        saved_at = datetime.datetime(2026, 10, 14, 1, 55, tzinfo=datetime.timezone.utc).timestamp()
        stale = copy.deepcopy(self.envelope)
        current = copy.deepcopy(self.envelope)
        stale["settings"].update(database_time="03:00")
        current["settings"].update(database_schedule="daily", database_time="02:00")
        epoch = requests._sync_schedule(self.state, current["settings"], saved_at)
        with patch.object(requests.time, "time", return_value=saved_at + 5 * 60), \
                patch.object(requests, "detach", return_value=99999999):
            requests.tick(self.state, stale, ["fixture-worker"], envelope_loader=lambda: current)
        self.assertEqual(read_json(self.state.root / "schedule.json"), epoch)
        self.assertEqual([item["slot_at"] for item in requests.list_requests(self.state)], [saved_at + 5 * 60])

    def test_interrupted_s3_only_delete_keeps_local_download_available(self):
        target, _ = self.backup("target", 10)
        self.backup("survivor", 20)
        expected = target.read_bytes()
        self.store.fail_delete_key = self.object("target")[1]
        with self.assertRaises(BackupError):
            retention.delete_run(self.state, self.envelope, "target", location="s3")
        def row():
            return next(run for run in overview(self.state, self.envelope)["runs"] if run["run_id"] == "target")
        # The backup itself holds the reason, so no later task can push it out.
        interrupted = ("delete-interrupted", "delete-remote-delete-failed")
        self.assertEqual((row()["status"], row()["delete_error"]), interrupted)
        # A retry for other locations is refused, and the refusal is not why this deletion stopped.
        with self.assertRaisesRegex(BackupError, "delete-location-changed"):
            retention.delete_run(self.state, self.envelope, "target", location="all")
        self.assertEqual((row()["status"], row()["delete_error"]), interrupted)
        self.assertEqual(target.read_bytes(), expected)
        with tempfile.TemporaryFile() as output:
            artifacts.stream(self.state, "target", output.fileno())
            output.seek(0)
            output.readline()
            self.assertEqual(output.read(), expected)
        self.store.fail_delete_key = None
        retention.delete_run(self.state, self.envelope, "target", location="s3")
        self.assertEqual((row()["status"], row()["delete_error"]), ("ready", None))

    def test_cleanup_and_the_row_agree_on_a_copy_made_before_s3_was_on(self):
        from paymenter_backups.presentation import run_entry
        older, _ = self.backup("before-s3", 10, deliver=False)
        self.backup("newer", 20)
        def waits(run_id):
            return run_entry(self.state, self.item(run_id), set(), self.envelope)["awaits_upload"]
        self.assertEqual((waits("before-s3"), waits("newer")), (True, False))
        retention.retention(self.state, self.envelope, execute=True)
        self.assertTrue(older.exists())
        self.envelope["settings"].update(destination="local", upload_s3=False)
        self.assertFalse(waits("before-s3"))
        retention.retention(self.state, self.envelope, execute=True)
        self.assertFalse(older.exists())

    def test_preview_does_not_transfer_remote_archives(self):
        self.backup("older", 10)
        self.backup("newer", 20)
        self.store.trace.clear()
        retention.retention(self.state, self.envelope)
        retention.delete_plan(self.state, self.envelope, "older", location="s3")
        retrieval.retrieve_plan(self.state, self.envelope, "older")
        self.assertEqual(self.store.trace, [])

    def test_cleanup_keeps_what_its_own_checks_found(self):
        for run_id, at in (("oldest", 10), ("middle", 20), ("newest", 30)):
            self.backup(run_id, at)
        retention.retention(self.state, self.envelope, execute=True)
        self.envelope["settings"].update(both(s3_retention_policy="local-count"))
        # Sizes and small files still read, but no archive does. The oldest is checked as a survivor, then is itself due.
        def outage(Bucket, Key, get=self.store.get_object):
            if Key.endswith(".tar.gz"):
                raise RuntimeError("synthetic outage")
            return get(Bucket=Bucket, Key=Key)
        with patch.object(self.store, "get_object", side_effect=outage):
            retention.retention(self.state, self.envelope, execute=True)
        item = self.item("oldest")
        self.assertEqual((item["remote_verification"], item["remote_observation"]["error"]), ({}, "remote-check-failed"))
        self.assertEqual(item["retention_error"]["code"], "delete-no-verified-s3-survivor")

    def test_lifecycle_missing_copy_does_not_block_other_s3_expiry(self):
        now = time.time()
        self.envelope["settings"].update(both(retention_keep=3, s3_retention_policy="age", s3_retention_days=30))
        self.backup("old", now - 90 * 86400)
        self.backup("good", now - 10 * 86400)
        missing, _ = self.backup("missing", now - 86400)
        expected = missing.read_bytes()
        del self.store.objects[self.object("missing")]
        del self.store.objects[self.object("missing", ".manifest.json")]
        retention.retention(self.state, self.envelope, execute=True)
        self.assertNotIn(self.object("old"), self.store.objects)
        self.assertIn(self.object("good"), self.store.objects)
        self.assertEqual(self.item("missing")["remote_observation"]["status"], "missing")
        self.assertEqual(overview(self.state, self.envelope)["configuration"]["retention"]["last_apply"]["skipped"], ["missing"])
        self.assertEqual(missing.read_bytes(), expected)
        pointer = ("fixture", storage.prefix(self.state, self.envelope) + "lastmanifest.json")
        self.assertEqual(json.loads(self.store.objects[pointer])["run_id"], "good")

    def test_a_refused_retrieval_names_the_limit_that_stopped_it(self):
        self.backup("older", 10)
        self.backup("newer", 20)
        retention.retention(self.state, self.envelope, execute=True)
        used = disk.storage_usage(self.state, self.envelope["settings"])
        for room in (0, 1):
            for code, budget, free in (("local-byte-budget-exceeded", used + room, 1024**3),
                                       ("disk-reserve-exceeded", 1024**3, room)):
                with self.subTest(code=code, room=room), patch.dict(self.envelope["settings"], local_byte_budget=budget):
                    with patch.object(disk.shutil, "disk_usage", return_value=types.SimpleNamespace(free=free)):
                        with self.assertRaisesRegex(BackupError, code):
                            retrieval.retrieve(self.state, self.envelope, "older")
