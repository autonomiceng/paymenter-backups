"""A damaged or truncated archive never passes its check."""
import pathlib
import unittest

from paymenter_backups.common import BackupError
from paymenter_backups.engine import capture, check_archive, verify

from capture_fixture import Fixture


class ArchiveCheckTests(Fixture):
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


if __name__ == "__main__":
    unittest.main()
