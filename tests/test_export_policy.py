"""Export refuses when a web root covers the private storage."""
import copy
import hashlib
import os
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

from paymenter_backups.cli import dispatch, parser
from paymenter_backups.common import BackupError, State
from paymenter_backups.config import DEFAULTS


SECRET = 'isolated recovery export test secret'
PARAMETERS = {'scheme': 'pbkdf2-hmac-sha256-v1', 'salt': 'ab' * 32, 'iterations': 600000}
PARAMETERS['value'] = hashlib.pbkdf2_hmac(
    'sha256', SECRET.encode(), b'paymenter-backups-key-fingerprint-v1\0' + bytes.fromhex(PARAMETERS['salt']),
    PARAMETERS['iterations'], 32).hex()


class ExportPolicyDispatchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = pathlib.Path(temporary.name)
        self.app = self.base / 'app'
        (self.app / 'public').mkdir(parents=True)
        self.state = State(self.app, self.base / 'private')
        self.state.apply_policy({'extra_docroots': []}, write=True)
        self.webroot = self.base / 'new-webroot'
        self.webroot.mkdir(mode=0o700)
        self.output = self.base / 'safe'
        self.output.mkdir(mode=0o700)
        self.envelope = {'schema_version': 1, 'app': str(self.app), 'owner_uid': os.getuid(),
                         'private_root': str(self.state.root), 'installation_uuid': self.state.uuid,
                         'settings': dict(DEFAULTS, extra_docroots=[str(self.webroot)]),
                         'tools': dict.fromkeys(('python', 'php', 'dump', 'mysql', 'tar', 'gzip'), sys.executable)}
        self.record = {'secret': SECRET, 'fingerprint': PARAMETERS['value'], 'parameters': PARAMETERS,
                       'installation_uuid': self.state.uuid}
        self.calls = []

    def bridge(self, _args, verb='read', payload=None):
        self.calls.append(verb)
        if verb in ('read', 'read-settings', 'document-roots'):
            return copy.deepcopy(self.envelope)
        if verb == 'archive-key-export':
            return copy.deepcopy(self.record)
        self.fail('unexpected bridge operation: ' + verb)

    def arguments(self, *arguments):
        return parser().parse_args(['--app', str(self.app), '--private-root', str(self.state.root), *arguments])

    def test_current_root_covering_private_storage_refuses_export(self):
        self.envelope['settings']['extra_docroots'] = [str(self.state.root)]
        with patch('paymenter_backups.cli.bridge', side_effect=self.bridge):
            with self.assertRaisesRegex(BackupError, 'private-root-inside-docroot'):
                dispatch(self.arguments('recovery-key', 'export', '--output', str(self.output / 'key.json')))
        self.assertEqual(self.calls, ['document-roots'])
        self.assertEqual(list(self.output.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
