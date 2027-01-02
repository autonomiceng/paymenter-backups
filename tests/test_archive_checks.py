"""A damaged or truncated archive never passes its check. Archives from every released version, and encrypted new ones,
pass the standalone restore check."""
import json
import pathlib
import types
import unittest
from unittest.mock import patch

from paymenter_backups import storage
from paymenter_backups.artifacts import validate_manifest
from paymenter_backups.common import BackupError
from paymenter_backups.engine import capture, check_archive, verify

import test_encryption
from capture_fixture import Fixture, restore

# Each was captured by the engine of that month. Add one when a release changes what a manifest holds. Never remake one.
ARCHIVES = pathlib.Path(__file__).resolve().parent / "fixtures/archives"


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

    def test_archives_of_every_released_shape_stay_readable(self):
        archives = sorted(ARCHIVES.glob("*.tar.gz"))
        self.assertEqual(len(archives), 6)
        for archive in archives:
            with self.subTest(archive.name):
                manifest = json.loads(archive.with_name(archive.name.replace(".tar.gz", ".manifest.json")).read_text())
                restore.checked(archive, self.base, {})
                validate_manifest(types.SimpleNamespace(uuid=manifest["installation_uuid"]), manifest, manifest)
                check_archive(archive, manifest)

    def test_a_server_whose_tar_writes_another_format_still_makes_readable_backups(self):
        # The engine ignores TAR_OPTIONS, so this stands in for a tar built with that default.
        tar = self.base / "posix-tar"
        tar.write_text('#!/bin/sh\nTAR_OPTIONS=--format=posix exec /usr/bin/tar "$@"\n')
        tar.chmod(0o700)
        self.envelope["tools"]["tar"] = str(tar)
        for mode in ("full-quiesced", "database-online"):
            with self.subTest(mode):
                self.settings["mode"] = mode
                restore.checked(capture(self.state, self.envelope)["archive_path"], self.base, {})

    def test_encrypted_captures_pass_the_standalone_check_and_mixed_files_are_refused(self):
        test_encryption.reuse_key_hashes(self)
        key, s3 = test_encryption.key_record(), test_encryption.MemoryS3()
        fingerprint = key["fingerprint"]["value"]
        self.settings.update(destination="s3", s3_encryption=True, s3_bucket="synthetic")
        self.envelope["tools"]["gpg"] = "/usr/bin/gpg"
        self.envelope["framework"]["app_key"] = "fixture-private-app-key"
        self.envelope.update(credentials={"access_key": "fixture-access", "secret_key": "fixture-secret"},
                             archive_encryption_credentials={"version": 1, "active_fingerprint": fingerprint, "pending_fingerprint": None, "keys": {fingerprint: key}})
        downloads, scratch = self.base / "downloads", self.base / "scratch"
        downloads.mkdir()
        scratch.mkdir()
        runs = {}
        for mode in ("full-quiesced", "database-online"):
            self.settings["mode"] = mode
            runs[mode] = capture(self.state, self.envelope)
            with patch("paymenter_backups.storage.client", return_value=s3):
                storage.deliver(self.state, self.envelope, runs[mode]["run_id"])
        for name, data in s3.objects.items():
            (downloads / pathlib.PurePosixPath(name).name).write_bytes(data)

        def opened(mode):
            plain, manifest = restore.checked(downloads / (runs[mode]["run_id"] + ".tar.gz.gpg"), scratch, {fingerprint: key["secret"]})
            plain.unlink()
            plain.with_name(runs[mode]["run_id"] + ".recovery.json").unlink()
            return manifest

        for mode, journal in runs.items():
            self.assertEqual(opened(mode), journal["manifest"])
        full, database = (downloads / journal["run_id"] for journal in runs.values())
        for suffix in (".tar.gz.gpg", ".recovery.json.gpg", ".manifest.json"):
            with self.subTest(suffix):
                mixed = full.with_name(full.name + suffix)
                before = mixed.read_bytes()
                mixed.write_bytes(database.with_name(database.name + suffix).read_bytes())
                with self.assertRaises(restore.Stop):
                    opened("full-quiesced")
                mixed.write_bytes(before)


if __name__ == "__main__":
    unittest.main()
