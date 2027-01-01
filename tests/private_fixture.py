"""An application and owner-private state with fake tools and an in-memory S3 store.

No native application, full capture, host jobs, network or provider account.
"""
import datetime
import hashlib
import io
import json
import os
import pathlib
import sys
import shutil
import tarfile
import tempfile
import time
import unittest
from unittest.mock import patch

from paymenter_backups import artifacts, config, discovery, engine, requests, storage
from paymenter_backups.common import State, atomic_json
from capture_fixture import EMPTY_SYSTEMCTL, fixed_reply, no_disk_waits
from test_retention_lifecycle import ObjectStore


ROOT = pathlib.Path(__file__).resolve().parents[1]
PHP = os.environ.get('PAYMENTER_BACKUPS_TEST_PHP') or shutil.which('php')


def instant(value):
    return datetime.datetime.fromisoformat(value).timestamp()


def settings(**changes):
    value = dict(config.DEFAULTS, minimum_free_bytes=0, no_concurrent_ddl_acknowledged=True,
                 full_host_assumptions_acknowledged=True, **changes)
    config.normalize(value)
    return dict(value, mode='database-online')


class PrivateFixture(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='backups-engine-test-')
        self.addCleanup(temporary.cleanup)
        no_disk_waits(self)
        self.base = pathlib.Path(temporary.name)
        self.app = self.base / 'app'
        (self.app / 'public').mkdir(parents=True)
        self.state = State(self.app, self.base / 'private')
        self.settings = settings()
        self.envelope = {'settings': self.settings, 'app': str(self.app),
                         'tools': {name: fixed_reply(self.base / 'php', 'cli 8.3.35') if name == 'php' else sys.executable for name in ('python', 'php', 'dump', 'mysql', 'tar', 'gzip')},
                         'framework': {'app_url': 'https://fixture.invalid', 'maintenance_driver': 'file',
                                       'stores': {kind: {'driver': driver, 'supported': True} for kind, driver in
                                                  (('maintenance', 'file'), ('cache', 'file'), ('session', 'file'), ('queue', 'database'), ('filesystem', 'local'))}},
                         'billing': {'daily_time': '00:00', 'timezone': 'UTC'}}
        self.envelope['tools']['systemctl'] = EMPTY_SYSTEMCTL
        self.envelope['tools']['crontab'] = fixed_reply(self.base / 'crontab', '# no fixture jobs')
        self.store = ObjectStore()
        patched = patch.object(storage, 'client', return_value=self.store)
        patched.start()
        self.addCleanup(patched.stop)

    def script(self, name, body):
        target = self.base / name
        target.write_text('#!' + sys.executable + '\n' + body + '\n')
        target.chmod(0o700)
        return str(target)

    def backup(self, run_id, mode='database-online', created_at=1, deliver=False, folder='backups', pending=False):
        directory = self.state.root / folder
        directory.mkdir(mode=0o700, exist_ok=True)
        payloads = {'database.sql': b'CREATE TABLE fixture(id INT);\n'}
        if mode == 'full-quiesced':
            inner = io.BytesIO()
            with tarfile.open(fileobj=inner, mode='w') as archive:
                entry = tarfile.TarInfo('.env')
                data = b'APP_KEY=synthetic-private-value\n'
                entry.size = len(data)
                archive.addfile(entry, io.BytesIO(data))
            payloads['app.tar'] = inner.getvalue()
        manifest = {'schema_version': 1, 'installation_uuid': self.state.uuid, 'run_id': run_id,
                    'mode': mode, 'created_at': created_at,
                    'guarantee': 'transactional-database-and-live-app-files' if mode == 'full-quiesced' else 'transactional-database-only',
                    'database_inventory': {'state': 'visible-zero', 'counts': dict.fromkeys(('tables', 'routines', 'events', 'triggers'), 0),
                                           'current_user_grants': ['GRANT'], 'grants_redaction': 'omitted', 'scope': 'visible'},
                    'excluded_paths': [], 'external_state': 'excluded',
                    'payloads': {name: {'sha256': hashlib.sha256(data).hexdigest(), 'size': len(data)} for name, data in payloads.items()}}
        if pending:
            manifest['pending_migrations'] = pending
        archive = directory / (run_id + '.tar.gz')
        with tarfile.open(archive, 'w:gz') as output:
            for name, data in list(payloads.items()) + [('manifest.json', json.dumps(manifest).encode())]:
                entry = tarfile.TarInfo(name)
                entry.size = len(data)
                output.addfile(entry, io.BytesIO(data))
        archive.chmod(0o600)
        manifest['archive'] = {'sha256': hashlib.sha256(archive.read_bytes()).hexdigest(), 'size': archive.stat().st_size}
        manifest_path = directory / (run_id + '.manifest.json')
        atomic_json(manifest_path, manifest)
        self.state.run_path(run_id).mkdir(mode=0o700)
        journal = {'run_id': run_id, 'installation_uuid': self.state.uuid, 'created_at': created_at,
                   'phase': 'complete', 'mode': mode, 'capture_complete': True, 'service_recovered': True,
                   'local_complete': True, 'remote_delivered': False, 'manifest': manifest,
                   'archive_path': str(archive), 'manifest_path': str(manifest_path)}
        self.state.save(journal)
        with self.state.lock():
            engine.verify(self.state, run_id, record=True)
        if deliver:
            storage.deliver(self.state, self.envelope, run_id)
        return archive, manifest_path

    def item(self, run_id):
        return artifacts.journal(self.state, run_id)

    def remote(self, **changes):
        self.settings.update(dict(upload_s3=True, destination='s3', s3_bucket='fixture',
                             s3_endpoint='https://fixture.invalid', s3_encryption=False,
                             plaintext_offsite_acknowledged=True) | changes)

    def inventory(self):
        line = discovery.suggestions(self.state, self.envelope)['scheduler']
        # The fixture executable is Python; display commands use real PHP names.
        line = line.replace(sys.executable, '/usr/bin/php')
        return {'state': 'ok', 'error': None, 'checked_at': time.time(),
                'items': [discovery.record(line, self.app, 'crontab', 'line 1')]}

    def tick(self, at):
        with patch.object(requests.time, 'time', return_value=at), patch.object(discovery, 'refresh_cache'), patch.object(requests, 'detach', return_value=123456), patch.object(requests, 'process_identity', return_value=None):
            return requests.tick(self.state, self.envelope, ['fixture'])
