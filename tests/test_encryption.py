"""Encrypted copies restore under the key they were made with, gpg's report must confirm the operation and say no AEAD
packet was written, a corrupt copy never yields plaintext and no secret reaches any output. An upload uses the key
active once it holds the lock, a restarted worker retries a frozen upload, and a storage test counts only for the
current provider, format and key."""
import contextlib
import functools
import hashlib
import io
import json
import os
import pathlib
import shutil
import tarfile
import tempfile
import time
import unittest
from unittest.mock import patch

from paymenter_backups import artifacts, encryption, remote_artifacts, retention, retrieval, storage
from paymenter_backups.common import BackupError, State, atomic_json
from paymenter_backups.config import DEFAULTS, redact

import test_storage


# Every key check hashes the same few secrets slowly. Each real hash runs once here.
PBKDF2 = functools.lru_cache(hashlib.pbkdf2_hmac)


def reuse_key_hashes(test):
    """Key checks in this test reuse each real hash this process has already made."""
    patched = patch.object(hashlib, 'pbkdf2_hmac', PBKDF2)
    patched.start()
    test.addCleanup(patched.stop)


def key_record(secret='a' * 64):
    params = {'scheme': encryption.SCHEME, 'salt': 'ab' * 32, 'iterations': encryption.ITERATIONS, 'value': ''}
    params['value'] = PBKDF2('sha256', secret.encode(), b'paymenter-backups-key-fingerprint-v1\0' + bytes.fromhex(params['salt']), encryption.ITERATIONS).hex()
    return {'secret': secret, 'fingerprint': params, 'state': 'active', 'source': 'generated',
            'created_at': time.time(), 'acknowledgement': {'fingerprint': params['value'], 'at': time.time(), 'actor': None}}


class Missing(Exception):
    response = {'Error': {'Code': 'NoSuchKey'}}


class MemoryS3:
    def __init__(self):
        self.objects = {}
        self.trace = []
        self.fail = None
    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            raise Missing()
        return {'Body': io.BytesIO(self.objects[Key])}
    def head_object(self, Bucket, Key):
        if Key not in self.objects:
            raise Missing()
        return {'ContentLength': len(self.objects[Key])}
    def put_object(self, Bucket, Key, Body, ContentLength):
        self.trace.append(('put', Key))
        if self.fail and Key.endswith(self.fail):
            raise RuntimeError('synthetic upload failure')
        value = Body.read() if hasattr(Body, 'read') else Body
        assert len(value) == ContentLength
        self.objects[Key] = value
    def delete_object(self, Bucket, Key):
        self.trace.append(('delete', Key))
        if self.fail and Key.endswith(self.fail):
            raise RuntimeError('synthetic delete failure')
        self.objects.pop(Key, None)


class Encryption(unittest.TestCase):
    def setUp(self):
        reuse_key_hashes(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = pathlib.Path(self.tmp.name)
        app = root / 'app'
        (app / 'public').mkdir(parents=True)
        self.state = State(app, root / 'private')
        self.record = key_record()
        self.fp = self.record['fingerprint']['value']
        self.envelope = {'settings': dict(DEFAULTS, destination='s3', s3_encryption=True, s3_bucket='synthetic',
                                         minimum_free_bytes=0, capture_timeout=10, local_byte_budget=20 * 1024**2),
                         'tools': {'gpg': '/usr/bin/gpg'},
                         'framework': {'app_key': 'fixture-private-app-key'},
                         'credentials': {'access_key': 'fixture-access', 'secret_key': 'fixture-secret'},
                         'archive_encryption_credentials': {'version': 1, 'active_fingerprint': self.fp,
                             'pending_fingerprint': None, 'keys': {self.fp: self.record}}}
        self.s3 = MemoryS3()
        self.mock_client = patch('paymenter_backups.storage.client', return_value=self.s3)
        self.provider = self.mock_client.start()
        self.addCleanup(self.mock_client.stop)
    def archive(self, run_id='synthetic', payload=None):
        if payload is None:
            payload = b'-- fake disposable SQL\n'
        manifest = {'installation_uuid': self.state.uuid, 'run_id': run_id, 'mode': 'database-online',
                    'payloads': {'database.sql': remote_artifacts.digest(payload)}}
        directory = self.state.root / 'backups'
        directory.mkdir(mode=0o700, exist_ok=True)
        archive = directory / (run_id + '.tar.gz')
        with tarfile.open(archive, 'w:gz') as tar:
            for name, data in (('database.sql', payload), ('manifest.json', json.dumps(manifest).encode())):
                member = tarfile.TarInfo(name)
                member.size = len(data)
                tar.addfile(member, io.BytesIO(data))
        archive.chmod(0o600)
        manifest['archive'] = remote_artifacts.digest(archive.read_bytes())
        path = directory / (run_id + '.manifest.json')
        atomic_json(path, manifest)
        self.state.run_path(run_id).mkdir(mode=0o700, exist_ok=True)
        item = {'run_id': run_id, 'installation_uuid': self.state.uuid, 'mode': 'database-online',
                'created_at': time.time(), 'local_complete': True, 'service_recovered': True,
                'archive_path': str(archive), 'manifest_path': str(path), 'manifest': manifest}
        self.state.save(item)
        return item
    def test_real_gpg_roundtrip_packet_profile_and_corruption(self):
        payload = os.urandom(2 * 1024**2)
        cipher = b''.join(encryption.transform(self.envelope, io.BytesIO(payload), self.record['secret']))
        self.assertEqual(b''.join(encryption.transform(self.envelope, io.BytesIO(cipher), self.record['secret'], decrypt=True)), payload)
        # First packet is SKESK v4, AES256, iterated salted SHA256; next is SEIPD.
        self.assertEqual(cipher[:5], b'\x8c\x0d\x04\x09\x03')
        self.assertEqual(cipher[5], 8)
        self.assertEqual(cipher[14], 255)
        self.assertEqual(cipher[15] & 0x3f, 18)
        for damaged in (cipher[:-1], cipher[:-20] + bytes([cipher[-20] ^ 1]) + cipher[-19:]):
            with self.assertRaises(BackupError):
                b''.join(encryption.transform(self.envelope, io.BytesIO(damaged), self.record['secret'], decrypt=True))
        with self.assertRaises(BackupError):
            b''.join(encryption.transform(self.envelope, io.BytesIO(cipher), 'wrong' * 20, decrypt=True))
    def test_acknowledgement_and_invalid_fingerprint_fail_closed(self):
        self.record['acknowledgement'] = None
        with self.assertRaisesRegex(BackupError, 'archive-key-save-required'):
            storage.deliver(self.state, self.envelope, self.archive()['run_id'])
        self.assertFalse(self.s3.trace)
        self.record['fingerprint']['iterations'] = 1
        with self.assertRaisesRegex(BackupError, 'archive-key-invalid'):
            encryption.key(self.envelope, active=True)

    def test_retired_key_target_and_survivor_refuse_without_removal(self):
        item = self.archive()
        storage.deliver(self.state, self.envelope, item['run_id'])
        current = artifacts.journal(self.state, item['run_id'])
        original = dict(self.s3.objects)
        self.envelope['archive_encryption_credentials']['keys'].clear()
        with self.assertRaisesRegex(BackupError, 'archive-key-unavailable'):
            retention.remove_copy(self.state, self.envelope, current, 's3', 'delete')
        self.assertEqual(self.s3.objects, original)
        with self.assertRaisesRegex(BackupError, 'delete-no-verified-s3-survivor'):
            retention.remote_survivor(self.state, self.envelope, [current], set(), (current['mode'], False))
        self.assertEqual(self.s3.objects, original)

    def test_rotation_pending_retry_uses_original_key(self):
        item = self.archive()
        self.s3.fail = '.recovery.json.gpg'
        with self.assertRaises(BackupError):
            storage.deliver(self.state, self.envelope, item['run_id'])
        original = artifacts.journal(self.state, item['run_id'])['delivery_intent']
        replacement = key_record('b' * 64)
        namespace = self.envelope['archive_encryption_credentials']
        replacement_fp = replacement['fingerprint']['value']
        self.record['state'] = 'retired'
        namespace['keys'][replacement_fp] = replacement
        namespace['active_fingerprint'] = replacement_fp
        self.s3.fail = None
        storage.deliver(self.state, self.envelope, item['run_id'])
        committed = artifacts.journal(self.state, item['run_id'])['remote']
        self.assertEqual(committed['key_fingerprint'], self.fp)
        self.assertEqual(committed['archive_ciphertext'], original['archive_ciphertext'])
        storage.checked_remote(self.state, self.envelope, artifacts.journal(self.state, item['run_id']))

    def test_corrupt_retrieval_has_no_plaintext_publication(self):
        item = self.archive()
        storage.deliver(self.state, self.envelope, item['run_id'])
        item = artifacts.journal(self.state, item['run_id'])
        remote = item['remote']
        cipher = self.s3.objects[remote['archive_key']]
        # Update private transport digest to isolate the late MDC proof from
        # the ordinary ciphertext checksum check.
        damaged = cipher[:-1] + bytes([cipher[-1] ^ 1])
        self.s3.objects[remote['archive_key']] = damaged
        remote['archive_ciphertext'] = remote_artifacts.digest(damaged)
        remote['descriptor'] = remote_artifacts.descriptor(self.state.uuid, item['run_id'], remote)
        public = remote_artifacts.encode(remote['descriptor'])
        remote['descriptor_digest'] = remote_artifacts.digest(public)
        self.s3.objects[remote['manifest_key']] = public
        recovery = remote_artifacts.encode(remote_artifacts.recovery(self.state.uuid, item['run_id'], remote, item['manifest']))
        changed_recovery = b''.join(encryption.transform(self.envelope, io.BytesIO(recovery), self.record['secret']))
        remote['recovery_ciphertext'] = remote_artifacts.digest(changed_recovery)
        self.s3.objects[remote['recovery_key']] = changed_recovery
        remote['descriptor'] = remote_artifacts.descriptor(self.state.uuid, item['run_id'], remote)
        public = remote_artifacts.encode(remote['descriptor'])
        remote['descriptor_digest'] = remote_artifacts.digest(public)
        self.s3.objects[remote['manifest_key']] = public
        pathlib.Path(item['archive_path']).unlink()
        pathlib.Path(item['manifest_path']).unlink()
        item['local_complete'] = False
        self.state.save(item)
        with self.assertRaisesRegex(BackupError, 'archive-integrity-failed'):
            retrieval.retrieve(self.state, self.envelope, item['run_id'])
        self.assertFalse(pathlib.Path(item['archive_path']).exists())
        self.assertFalse(pathlib.Path(item['manifest_path']).exists())
        self.assertFalse(list(pathlib.Path(item['archive_path']).parent.glob('.remote-*')))

    def s3_only(self, run_id):
        item = self.archive(run_id)
        storage.deliver(self.state, self.envelope, run_id)
        pathlib.Path(item['archive_path']).unlink()
        pathlib.Path(item['manifest_path']).unlink()
        item = artifacts.journal(self.state, run_id)
        item['local_complete'] = False
        self.state.save(item)
        return item

    @contextlib.contextmanager
    def broken_check(self, cause, remote):
        """Make a full check fail while S3 keeps showing the right sizes."""
        class Stalled(io.BytesIO):
            def read(self, size=-1):
                raise TimeoutError('synthetic read timeout')
        def stall(Bucket, Key, get=self.s3.get_object):
            return {'Body': Stalled()} if Key == remote['archive_key'] else get(Bucket=Bucket, Key=Key)
        def stops(envelope, source, *args, transform=encryption.transform, **kwargs):
            if isinstance(source, storage.RemoteReader):
                source.read(1)
                raise BackupError('archive-decryption-failed')
            yield from transform(envelope, source, *args, **kwargs)
        good = self.s3.objects[remote['archive_key']]
        middle = len(good) // 2
        with {'bytes': patch.dict(self.s3.objects, {remote['archive_key']: good[:middle] + bytes([good[middle] ^ 1]) + good[middle + 1:]}),
              'outage': patch.object(self.s3, 'get_object', side_effect=stall),
              'key': patch.dict(self.envelope['archive_encryption_credentials'], keys={}),
              'tool': patch.dict(self.envelope['tools'], gpg='/synthetic/missing-gpg'),
              'gpg stops': patch.object(encryption, 'transform', side_effect=stops)}[cause]:
            yield

    def test_only_a_full_check_ends_a_failed_full_check(self):
        from paymenter_backups.engine import verify
        from paymenter_backups.presentation import overview
        from paymenter_backups.tools import checks
        # One report, so each overview below doesn't start every tool again.
        self.envelope['tool_checks'] = checks(self.envelope)
        for encrypted, cause, status, code in (
                (True, 'bytes', 'damaged', 'remote-archive-checksum-mismatch'), (False, 'bytes', 'damaged', 'remote-archive-checksum-mismatch'),
                (True, 'outage', 'unknown', 'remote-check-failed'), (False, 'outage', 'unknown', 'remote-check-failed'),
                (True, 'tool', 'unknown', 'archive-encryption-tool-missing'),
                (True, 'gpg stops', 'unknown', 'archive-decryption-failed')):
            with self.subTest(encrypted=encrypted, cause=cause):
                self.envelope['settings'].update(s3_encryption=encrypted, plaintext_offsite_acknowledged=True)
                run_id = 'copy'
                remote = self.s3_only(run_id)['remote']
                def shown():
                    value = overview(self.state, self.envelope, error='synthetic-settings-error')
                    row = next(row for row in value['runs'] if row['run_id'] == run_id)
                    return row['remote'], row['download'], row['remote_error'], row['verified_at'], value['last_good']['s3']
                def look():
                    return storage.observe_remote(self.state, self.envelope, artifacts.journal(self.state, run_id))
                with self.broken_check(cause, remote):
                    with self.assertRaisesRegex(BackupError, code):
                        verify(self.state, run_id, record=True, envelope=self.envelope)
                bad = (status, None, code, None, None)
                self.assertEqual(shown(), bad)
                # Cleanup sees the right sizes, then S3 is unreachable. Neither read the archive.
                self.assertEqual(look(), status)
                with patch.object(self.s3, 'head_object', side_effect=RuntimeError('synthetic outage')):
                    with self.assertRaisesRegex(BackupError, 'remote-check-failed'):
                        look()
                self.assertEqual(shown(), bad)
                # The rest is the same whatever stopped the check.
                if cause == 'bytes':
                    verify(self.state, run_id, record=True, envelope=self.envelope)
                    proven = shown()
                    self.assertEqual((proven[:3], proven[4]), (('delivered', 'retrieve', None), run_id))
                    # A look with no answer changes nothing.
                    with patch.object(self.s3, 'head_object', side_effect=RuntimeError('synthetic outage')):
                        with self.assertRaisesRegex(BackupError, 'remote-check-failed'):
                            look()
                    self.assertEqual(shown(), proven)
                    # A look that finds the copy gone or changed ends the proof. A copy that comes back needs a full check.
                    gone, head = ('missing', dict(side_effect=Missing())) if encrypted else ('damaged', dict(return_value={'ContentLength': 1}))
                    with patch.object(self.s3, 'head_object', **head):
                        self.assertEqual(look(), gone)
                    self.assertEqual(shown(), (gone, None, 'remote-copy-' + gone, None, None))
                    for _ in range(2):
                        self.assertEqual(look(), 'unknown')
                        self.assertEqual(shown(), ('unknown', None, 'remote-copy-unknown', None, None))
                self.s3.objects.clear()
                shutil.rmtree(self.state.run_path(run_id))

    def test_upload_retry_proves_nothing_without_a_decrypt_check(self):
        self.archive()
        storage.deliver(self.state, self.envelope, 'synthetic')
        with self.broken_check('gpg stops', artifacts.journal(self.state, 'synthetic')['remote']):
            with self.assertRaisesRegex(BackupError, 'archive-decryption-failed'):
                storage.deliver(self.state, self.envelope, 'synthetic')
        item = artifacts.journal(self.state, 'synthetic')
        self.assertEqual(item['remote_observation']['status'], 'unknown')
        self.assertFalse(item['remote_verification'])
        storage.deliver(self.state, self.envelope, 'synthetic')
        self.assertEqual(artifacts.journal(self.state, 'synthetic')['remote_verification']['level'], 'restore')

    def test_public_outputs_and_journal_exclude_secret(self):
        from paymenter_backups.presentation import overview
        item = self.archive()
        storage.deliver(self.state, self.envelope, item['run_id'])
        serialized = json.dumps(redact(self.envelope))
        self.assertNotIn(self.record['secret'], serialized)
        self.assertNotIn(self.record['secret'], json.dumps(artifacts.journal(self.state, item['run_id'])))
        # Use a settings error to skip unrelated full admission/destination
        # checks while still exercising the overview's safe whitelist.
        public = overview(self.state, self.envelope, error='synthetic-settings-error')
        self.assertNotIn(self.record['secret'], json.dumps(public))
        self.assertEqual(public['configuration']['encryption']['key']['state'], 'active')
        self.assertIsNone(public['configuration']['encryption']['key']['pending_fingerprint'])
        self.assertEqual(public['runs'][0]['key_short'], self.fp[:16])

    @unittest.skipUnless(test_storage.boto3, "isolated S3 SDK unavailable")
    def test_real_loopback_sdk_encrypted_delivery_and_retrieval(self):
        fixture = test_storage.S3ProtocolTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.provider.return_value = fixture.s3
        item = self.archive()
        original = pathlib.Path(item['archive_path']).read_bytes()
        storage.deliver(self.state, self.envelope, item['run_id'])
        puts = [name for verb, name, _, _ in fixture.trace if verb == 'PUT']
        self.assertTrue(puts[0].endswith('.tar.gz.gpg'))
        self.assertTrue(puts[1].endswith('.recovery.json.gpg'))
        self.assertTrue(puts[2].endswith('.manifest.json'))
        item = artifacts.journal(self.state, item['run_id'])
        pathlib.Path(item['archive_path']).unlink()
        pathlib.Path(item['manifest_path']).unlink()
        item['local_complete'] = False
        self.state.save(item)
        retrieval.retrieve(self.state, self.envelope, item['run_id'])
        self.assertEqual(pathlib.Path(item['archive_path']).read_bytes(), original)

    @unittest.skipUnless(test_storage.boto3, "isolated S3 SDK unavailable")
    def test_real_loopback_encrypted_multipart_retry_and_exact_retrieval(self):
        fixture = test_storage.S3ProtocolTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.provider.return_value = fixture.s3
        self.envelope['settings'].update(local_byte_budget=40 * 1024**2, capture_timeout=30)
        item = self.archive('multipart-encrypted', payload=os.urandom(9 * 1024**2))
        original = pathlib.Path(item['archive_path']).read_bytes()
        actual_put = fixture.s3.put_object
        actual_save = self.state.save
        multipart_receipts = []
        def save(journal):
            if journal.get('multipart'):
                multipart_receipts.append(dict(journal['multipart']))
            return actual_save(journal)
        def interrupted_put(**kwargs):
            if kwargs['Key'].endswith('.recovery.json.gpg'):
                raise RuntimeError('controlled recovery upload interruption')
            return actual_put(**kwargs)
        with patch.object(self.state, 'save', side_effect=save), patch.object(fixture.s3, 'put_object', side_effect=interrupted_put):
            with self.assertRaisesRegex(BackupError, 's3-delivery-failed'):
                storage.deliver(self.state, self.envelope, item['run_id'])
        intent = artifacts.journal(self.state, item['run_id'])['delivery_intent']
        self.assertGreater(intent['archive_ciphertext']['size'], 8 * 1024**2)
        self.assertEqual(len(multipart_receipts), 1)
        self.assertEqual(multipart_receipts[0]['format'], encryption.FORMAT)
        self.assertEqual(multipart_receipts[0]['key_fingerprint'], self.fp)
        self.assertEqual(multipart_receipts[0]['key'], intent['archive_key'])
        multipart_posts = [(key, query) for verb, key, query, _ in fixture.trace if verb == 'POST' and 'uploads' in query]
        self.assertEqual(len(multipart_posts), 1)
        uploaded_parts = [(key, query) for verb, key, query, _ in fixture.trace if verb == 'PUT' and 'uploadId' in query]
        self.assertEqual(len(uploaded_parts), 2)
        remote_name = '/synthetic/' + intent['archive_key']
        frozen_cipher = fixture.objects[remote_name]
        self.assertEqual(remote_artifacts.digest(frozen_cipher), intent['archive_ciphertext'])
        self.assertFalse(any(key.endswith('.manifest.json') for key in fixture.objects))
        storage.deliver(self.state, self.envelope, item['run_id'])
        self.assertEqual(fixture.objects[remote_name], frozen_cipher)
        self.assertEqual(sum(verb == 'POST' and 'uploads' in query for verb, _, query, _ in fixture.trace), 1)
        current = artifacts.journal(self.state, item['run_id'])
        self.assertNotIn('multipart', current)
        pathlib.Path(item['archive_path']).unlink()
        pathlib.Path(item['manifest_path']).unlink()
        current['local_complete'] = False
        self.state.save(current)
        retrieval.retrieve(self.state, self.envelope, item['run_id'])
        self.assertEqual(pathlib.Path(item['archive_path']).read_bytes(), original)
        self.assertEqual(artifacts.journal(self.state, item['run_id'])['remote_verification']['level'], 'restore')

    def test_fake_status_aead_profile_and_nonzero_exit_refuse(self):
        # Trusted executable test doubles isolate machine-readable profile
        # handling on 2.2, which cannot produce AEAD output itself.
        root = pathlib.Path(self.tmp.name) / 'tools'
        root.mkdir()
        (root / 'gpg-agent').symlink_to('/usr/bin/gpg-agent')
        executable = root / 'gpg'
        self.envelope['tools']['gpg'] = str(executable)
        for info, returncode in (('2 9 2', 0), ('0 9', 0), ('2 9', 1)):
            body = "#!/usr/bin/python3\nimport os,sys\nargs=sys.argv\nfd=int(args[args.index('--status-fd')+1])\nos.write(fd,b'[GNUPG:] DECRYPTION_INFO " + info + "\\n[GNUPG:] DECRYPTION_OKAY\\n[GNUPG:] END_DECRYPTION\\n')\nsys.stdin.buffer.read()\nsys.stdout.buffer.write(b'partial')\nsys.exit(" + str(returncode) + ")\n"
            executable.write_text(body)
            executable.chmod(0o700)
            with self.assertRaises(BackupError):
                b''.join(encryption.transform(self.envelope, io.BytesIO(b'disposable'), self.record['secret'], decrypt=True))

    def test_destination_test_badge_matches_current_provider_format_and_key(self):
        from paymenter_backups.presentation import storage_test
        from paymenter_backups.storage import destination_test_binding
        for refused, code in (('put_object', 'destination-test-failed'), ('get_object', 'remote-check-failed')):
            with self.subTest(refused), patch.object(self.s3, refused, side_effect=RuntimeError('synthetic refusal')):
                with self.assertRaisesRegex(BackupError, code):
                    storage.destination_test(self.state, self.envelope)
        result = storage.destination_test(self.state, self.envelope)
        request = {'request_id': 'test-badge', 'installation_uuid': self.state.uuid, 'action': 'destination-test', 'status': 'complete',
                   'created_at': time.time(), 'arguments': {}, 'result': dict(result, secret_canary=self.record['secret'])}
        def badge():
            atomic_json(self.state.root / 'requests' / 'test-badge.json', request)
            public = storage_test(self.state, self.envelope, destination_test_binding(self.state, self.envelope))
            self.assertNotIn(self.record['secret'], json.dumps(public))
            return public['state'] == 'passed'
        self.assertTrue(badge())
        namespace = self.envelope['archive_encryption_credentials']
        replacement = key_record('d' * 64)
        replacement['state'] = 'pending'
        fp = replacement['fingerprint']['value']
        namespace['keys'][fp] = replacement
        namespace['pending_fingerprint'] = fp
        self.assertTrue(badge())
        namespace['active_fingerprint'] = fp
        replacement['state'] = 'active'
        self.record['state'] = 'retired'
        self.assertFalse(badge())
        request['result'] = storage.destination_test(self.state, self.envelope)
        self.assertTrue(badge())
        replacement['acknowledgement'] = None
        self.assertFalse(badge())
        replacement['acknowledgement'] = {'fingerprint': fp}
        original = self.envelope['settings']['s3_endpoint']
        self.envelope['settings']['s3_endpoint'] = 'https://changed.invalid'
        self.assertFalse(badge())
        self.envelope['settings']['s3_endpoint'] = original
        self.envelope['settings']['s3_encryption'] = False
        self.assertFalse(badge())
        # Proofs without a credential marker must be tested again.
        request['result'] = {'destination': 's3', 'destination_id': storage.destination_id(self.state, self.envelope), 'verified': True}
        self.assertFalse(badge())
        # Current plaintext proofs need no explicit format.
        request['result'] = storage.destination_test(self.state, self.envelope)
        request['result'].pop('format')
        self.assertTrue(badge())
        self.envelope['settings']['s3_encryption'] = True
        self.assertFalse(badge())
        request['status'] = 'failed'
        self.assertFalse(badge())

    def test_refresh_under_lock_selects_new_active_key(self):
        item = self.archive()
        fresh = key_record('c' * 64)
        fp = fresh['fingerprint']['value']
        envelope = dict(self.envelope, archive_encryption_credentials={'version': 1, 'active_fingerprint': fp,
                            'pending_fingerprint': None, 'keys': {fp: fresh}})
        calls = []
        def refresh():
            with self.assertRaisesRegex(BackupError, 'busy'):
                with self.state.lock():
                    pass
            calls.append(True)
            return envelope
        storage.deliver(self.state, self.envelope, item['run_id'], envelope_loader=refresh)
        self.assertEqual(artifacts.journal(self.state, item['run_id'])['remote']['key_fingerprint'], fp)
        result = storage.destination_test(self.state, self.envelope, envelope_loader=refresh)
        self.assertEqual(result['key_fingerprint'], fp)
        self.assertEqual(len(calls), 2)

    def test_worker_resumes_captured_artifact_and_retries_frozen_delivery(self):
        from paymenter_backups import requests
        from paymenter_backups.common import read_json
        request = requests.create(self.state, arguments={'mode': 'database-online'})
        item = self.archive('captured-before-worker-exit')
        item.update(request_id=request['request_id'], capture_complete=True, delivery_required=True,
                    delivery_scope=storage.remote_scope(self.state, self.envelope))
        self.state.save(item)
        self.envelope['settings']['automatic_retention'] = False
        self.s3.fail = '.recovery.json.gpg'
        def work():
            current = read_json(requests.path(self.state, request['request_id']))
            atomic_json(requests.path(self.state, request['request_id']), dict(current, status='launching'))
            return requests.worker(self.state, self.envelope, request['request_id'])
        # No mock capture: an accidental new capture has no configured tools/DB.
        self.assertEqual(work()['status'], 'deferred')
        waiting = read_json(requests.path(self.state, request['request_id']))
        self.assertEqual((waiting['action'], waiting['arguments']), ('deliver', {'run_id': item['run_id']}))
        prepared = artifacts.journal(self.state, item['run_id'])['delivery_intent']
        frozen = dict(self.s3.objects)
        next_key = key_record('b' * 64)
        fp = next_key['fingerprint']['value']
        keys = self.envelope['archive_encryption_credentials']
        keys['keys'][fp] = next_key
        keys['active_fingerprint'] = fp
        self.s3.fail = None
        self.assertEqual(work()['status'], 'complete')
        current = artifacts.journal(self.state, item['run_id'])
        self.assertEqual(current['remote']['key_fingerprint'], self.fp)
        self.assertFalse(current['delivery_required'])
        self.assertEqual(self.s3.objects[prepared['archive_key']], frozen[prepared['archive_key']])
        self.assertEqual(len(self.state.journals()), 1)
        self.assertNotIn('error', read_json(requests.path(self.state, request['request_id'])))

    def test_upload_cut_off_while_encrypting_starts_again(self):
        def stop_in_archive(*args):
            with os.fdopen(os.open(folder / 'delivery.archive.gpg', os.O_WRONLY | os.O_CREAT, 0o600), 'wb') as output:
                output.write(b'unfinished')
            raise SystemExit('synthetic restart')
        for name, target, stop in (('archive', 'paymenter_backups.remote_artifacts._write_spool', stop_in_archive),
                                   ('recovery', 'paymenter_backups.remote_artifacts._spool_reader', SystemExit('synthetic restart'))):
            with self.subTest(name):
                self.archive(name)
                folder = self.state.run_path(name)
                (folder / 'unrelated.bin').write_bytes(b'keep')
                with patch(target, side_effect=stop), self.assertRaises(SystemExit):
                    storage.deliver(self.state, self.envelope, name)
                self.assertTrue((folder / 'delivery.archive.gpg').exists())
                self.assertFalse([key for _, key in self.s3.trace if '/' + name + '.' in key])
                self.assertTrue(storage.deliver(self.state, self.envelope, name)['remote_delivered'])
                self.assertFalse(list(folder.glob('delivery.*')))
                self.assertEqual((folder / 'unrelated.bin').read_bytes(), b'keep')
                storage.checked_remote(self.state, self.envelope, artifacts.journal(self.state, name))

    def test_three_object_delete_interruptions_resume_descriptor_first(self):
        for index, suffix in enumerate(('.manifest.json', '.recovery.json.gpg', '.tar.gz.gpg')):
            with self.subTest(suffix=suffix):
                item = self.archive('deletion-' + str(index))
                storage.deliver(self.state, self.envelope, item['run_id'])
                current = artifacts.journal(self.state, item['run_id'])
                remote = current['remote']
                self.s3.fail = suffix
                with self.assertRaisesRegex(BackupError, 'delete-remote-delete-failed'):
                    retention.remove_copy(self.state, self.envelope, current, 's3', 'delete')
                current = artifacts.journal(self.state, item['run_id'])
                self.assertEqual(current['remote_delete_intent']['verification_level'], 'restore')
                self.assertTrue(pathlib.Path(current['archive_path']).exists())
                self.s3.fail = None
                if suffix == '.tar.gz.gpg':
                    archive = self.s3.objects[remote['archive_key']]
                    self.s3.objects[remote['archive_key']] = bytes(len(archive))
                    with self.assertRaisesRegex(BackupError, 'delete-remote-verification-failed'):
                        retention.remove_copy(self.state, self.envelope, current, 's3', 'delete')
                    self.assertEqual(self.s3.objects[remote['archive_key']], bytes(len(archive)))
                    self.s3.objects[remote['archive_key']] = archive
                retention.remove_copy(self.state, self.envelope, current, 's3', 'delete')
                for field in ('manifest_key', 'recovery_key', 'archive_key'):
                    self.assertNotIn(remote[field], self.s3.objects)
                deleted = [name for verb, name in self.s3.trace if verb == 'delete' and name in remote_artifacts.inventory(remote['scope']['prefix'], item['run_id'], encryption.FORMAT).values()]
                self.assertEqual(deleted[-3:], [remote['manifest_key'], remote['recovery_key'], remote['archive_key']])

    def test_unfinished_plaintext_upload_is_blocked_once_encryption_is_on(self):
        record = {'bucket': 'synthetic', 'key': 'owned/run.tar.gz', 'upload_id': 'old-upload', 'scope': {}}
        self.assertEqual(remote_artifacts.multipart_format(record), remote_artifacts.PLAINTEXT)
        with self.assertRaisesRegex(BackupError, 'remote-format-unsupported'):
            remote_artifacts.multipart_format(dict(record, key_fingerprint='a' * 64))
        item = self.archive()
        settings = self.envelope['settings']
        settings.update(s3_encryption=False, plaintext_offsite_acknowledged=True)
        self.s3.fail = '.tar.gz'
        with self.assertRaisesRegex(BackupError, 's3-delivery-failed'):
            storage.deliver(self.state, self.envelope, item['run_id'])
        self.s3.fail = None
        settings['s3_encryption'] = True
        waiting = artifacts.journal(self.state, item['run_id'])
        intent = waiting.pop('delivery_intent')
        multipart = dict(record, key=intent['archive_key'], scope=intent['scope'])
        # The provider accepts everything here, so only the refusal keeps the plaintext archive out of S3.
        self.s3.abort_multipart_upload = lambda **_: self.s3.trace.append('abort')
        self.s3.trace.clear()
        for unfinished in ({'delivery_intent': intent}, {'multipart': multipart}, {'delivery_intent': intent, 'multipart': multipart}):
            with self.subTest(sorted(unfinished)):
                self.state.save(dict(waiting, **unfinished))
                with self.assertRaisesRegex(BackupError, 'legacy-plaintext-delivery-blocked'):
                    storage.deliver(self.state, self.envelope, item['run_id'])
                self.assertEqual((self.s3.trace, self.s3.objects), ([], {}))


class GnuPGCompatibility(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = pathlib.Path(self.temporary.name)

    def test_encrypt_status_allows_only_absent_or_zero_aead_field(self):
        (self.root / 'gpg-agent').symlink_to('/usr/bin/gpg-agent')
        (self.root / 'gpgconf').symlink_to('/usr/bin/gpgconf')
        binary = self.root / 'gpg'
        envelope = {'settings': {'capture_timeout': 5}, 'tools': {'gpg': str(binary)}}
        for profile, accepted in [('2 9', True), ('2 9 0', True), ('2 9 2', False), ('0 9 0', False), ('2 9 0 0', False)]:
            with self.subTest(profile=profile):
                binary.write_text("#!/usr/bin/python3\nimport os,sys\na=sys.argv;fd=int(a[a.index('--status-fd')+1]);sys.stdin.buffer.read()\nos.write(fd,b'[GNUPG:] BEGIN_ENCRYPTION " + profile + "\\n[GNUPG:] END_ENCRYPTION\\n');sys.stdout.buffer.write(b'ciphertext')\n")
                binary.chmod(0o700)
                if accepted:
                    self.assertEqual(b''.join(encryption.transform(envelope, io.BytesIO(b'fixture'), 'a' * 64)), b'ciphertext')
                else:
                    with self.assertRaises(BackupError):
                        b''.join(encryption.transform(envelope, io.BytesIO(b'fixture'), 'a' * 64))


if __name__ == '__main__':
    unittest.main()
