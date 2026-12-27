"""A capture stops at its byte budget and disk reserve, names the limit and brings the site back. A full budget
removes only the oldest copy, never the newest."""
import os
import pathlib
import unittest
from unittest.mock import patch

from paymenter_backups import artifacts, cli, disk, engine, remote_artifacts
from paymenter_backups.common import BackupError
from paymenter_backups.engine import capture
from paymenter_backups.maintenance import MARKERS

from capture_fixture import Fixture
from private_fixture import PrivateFixture


class OutputLimitTests(Fixture):
    def test_budget_monitor_stops_output_and_recovers(self):
        self.settings["local_byte_budget"] = 15000
        self.envelope["tools"]["dump"] = str(self.script("bigdump", "import sys,time\nfor i in range(1000):\n sys.stdout.write('x'*10000);sys.stdout.flush();time.sleep(.005)"))
        with self.assertRaisesRegex(BackupError, "local-byte-budget-exceeded|child-output-limit"):
            capture(self.state, self.envelope)
        self.assertFalse((self.app / MARKERS[0]).exists())

    def test_database_backup_cleanup_opens_no_full_archive_when_none_is_due(self):
        self.settings.update(mode="full-quiesced", retention_keep_full=1, retention_keep_database=1)
        full = capture(self.state, self.envelope)
        self.settings["mode"] = "database-online"
        old = capture(self.state, self.envelope)
        with patch.object(artifacts, "open_archive", wraps=artifacts.open_archive) as opened:
            latest = capture(self.state, self.envelope)
            cli.apply_automatic_retention(self.state, self.envelope, latest)
        self.assertEqual(latest["retention"]["removed"]["local"], [old["run_id"]])
        self.assertNotIn(full["run_id"], [call.args[1] for call in opened.call_args_list])
        self.assertTrue(pathlib.Path(full["archive_path"]).exists())

    def test_budget_full_capture_prunes_once_before_readmitting(self):
        self.settings.update(mode="database-online", retention_keep_database=1)
        payload = "-- " + os.urandom(100000).hex() + "\n"
        self.envelope["tools"]["dump"] = str(self.script("large-dump", "print(" + repr(payload) + ")"))
        first = capture(self.state, self.envelope)
        latest = capture(self.state, self.envelope)
        self.settings["local_byte_budget"] = disk.storage_usage(self.state, self.settings) - 1
        with patch("paymenter_backups.engine.inventory", side_effect=BackupError("admitted-test-stop")):
            with self.assertRaisesRegex(BackupError, "admitted-test-stop"):
                capture(self.state, self.envelope)
        self.assertFalse(pathlib.Path(first["archive_path"]).exists())
        self.assertTrue(pathlib.Path(latest["archive_path"]).exists())


class EncryptedScaling(PrivateFixture):
    def test_a_dump_that_grows_past_the_room_left_names_the_limit(self):
        # The process limit stops a file at the last byte that fits, before the next poll can see it.
        script = self.script('growing-dump', "import sys\nsys.stdout.buffer.write(b'x'*65536)")
        for code in ('local-byte-budget-exceeded', 'disk-reserve-exceeded'):
            with self.subTest(code=code), patch.object(disk, 'output_limit', return_value=(4096, code)):
                with self.assertRaisesRegex(BackupError, code):
                    engine.run_output_tool(self.state, self.settings, 'dump', [script], 10, self.state.root / 'database.sql', stdout=True)

    def test_failed_spool_budget_keeps_other_files_and_removes_unpublished_output(self):
        item = {'run_id': 'failed-spool', 'installation_uuid': self.state.uuid, 'created_at': 1,
                'delivery_intent': {'spools': {}}}
        directory = self.state.run_path(item['run_id'])
        directory.mkdir(mode=0o700)
        sentinel = directory / 'unrelated.bin'
        sentinel.write_bytes(b'keep')
        sentinel.chmod(0o600)
        self.state.save(item)
        for oversized in (True, False):
            with self.subTest(oversized=oversized):
                with patch.object(disk, 'output_limit', return_value=(128, 'disk-reserve-exceeded')):
                    with patch.object(disk, 'space', side_effect=None if oversized else BackupError('local-byte-budget-exceeded')):
                        with self.assertRaisesRegex(BackupError, 'disk-reserve-exceeded' if oversized else 'local-byte-budget-exceeded'):
                            remote_artifacts._write_spool(self.state, self.envelope, item, 'archive', iter([b'x' * (129 if oversized else 128)]))
                self.assertFalse((directory / 'delivery.archive.gpg').exists())
                self.assertEqual(sentinel.read_bytes(), b'keep')
                self.assertEqual(item['delivery_intent']['spools'], {})

    def test_reserve_checks_byte_and_time_boundaries_without_history(self):
        from types import SimpleNamespace
        guard = disk.DiskReserve(self.state, {'minimum_free_bytes': 100}, self.state.root)
        with patch('shutil.disk_usage', return_value=SimpleNamespace(free=101)) as disk_usage:
            with patch('time.monotonic', return_value=1):
                guard.check(0)
                disk_usage.return_value = SimpleNamespace(free=99)
                guard.check(64 * 1024**2 - 1)
                with self.assertRaisesRegex(BackupError, 'disk-reserve-exceeded'):
                    guard.check(64 * 1024**2)
            with patch('time.monotonic', return_value=2):
                with self.assertRaisesRegex(BackupError, 'disk-reserve-exceeded'):
                    guard.check(1)


if __name__ == "__main__":
    unittest.main()
