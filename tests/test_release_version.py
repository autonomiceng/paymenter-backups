"""Paymenter's extension list reports the version the CLI and the release ZIP name carry."""
import pathlib
import re
import unittest

from paymenter_backups import __version__

ROOT = pathlib.Path(__file__).resolve().parents[1]


class ReleaseVersionTests(unittest.TestCase):
    def test_extension_meta_reports_the_package_version(self):
        source = (ROOT / "extension/Backups/Backups.php").read_text()
        self.assertEqual([__version__], re.findall(r"#\[ExtensionMeta\(.*\bversion: '([^']+)'", source))


if __name__ == "__main__":
    unittest.main()
