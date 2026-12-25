"""A damaged copy is never trusted: delivery refuses it and retention keeps what it would have replaced; delivering an
older copy never moves the S3 pointer back, and the pointer can move back once the newer S3 copy is gone."""
import json
from unittest.mock import patch

from paymenter_backups import engine, retention, storage
from paymenter_backups.common import BackupError

from private_fixture import PrivateFixture


class PointerTests(PrivateFixture):
    def setUp(self):
        super().setUp()
        self.remote()

    def test_pointer_readback_damage_refuses_delivery_and_preserves_local(self):
        archive, _ = self.backup('candidate')
        put = self.store.put_object
        pointer = ('fixture', storage.prefix(self.state, self.envelope) + 'lastmanifest.json')
        def corrupt(**kwargs):
            result = put(**kwargs)
            if kwargs['Key'] == pointer[1]:
                self.store.objects[pointer] = b'corrupt'
            return result
        with patch.object(self.store, 'put_object', side_effect=corrupt):
            with self.assertRaisesRegex(BackupError, 's3-pointer-readback-mismatch'):
                storage.deliver(self.state, self.envelope, 'candidate')
        self.assertTrue(archive.exists())
        self.assertEqual(self.item('candidate')['delivery_error'], 's3-pointer-readback-mismatch')
        self.assertFalse(self.item('candidate')['remote_delivered'])

    def test_delivery_does_not_rewind_remote_pointer_with_stale_local_flags(self):
        self.backup('older', created_at=1)
        self.backup('newer', created_at=2, deliver=True)
        newer = self.item('newer')
        newer['remote_delivered'] = False
        self.state.save(newer)
        pointer = ('fixture', storage.prefix(self.state, self.envelope) + 'lastmanifest.json')
        before = self.store.objects[pointer]
        storage.deliver(self.state, self.envelope, 'older')
        self.assertEqual(self.store.objects[pointer], before)
        self.assertEqual(json.loads(before)['run_id'], 'newer')
        self.assertTrue(self.item('older')['remote_delivered'])

    def test_completed_remote_removal_does_not_block_pointer_repair(self):
        self.backup('older', created_at=1, deliver=True)
        self.backup('newer', created_at=2, deliver=True)
        pointer = ('fixture', storage.prefix(self.state, self.envelope) + 'lastmanifest.json')
        newer = self.item('newer')
        stale_pointer = self.store.objects[pointer]
        for flags in ({'remote_observation': {'status': 'none'}},
                      {'remote_pruned': {'at': 3, 'reason': 'delete'}},
                      {'retained_deleted': True}):
            with self.subTest(flags=flags):
                self.store.objects[pointer] = stale_pointer
                self.state.save(dict(newer, remote_delivered=False, **flags))
                with self.state.lock():
                    storage.publish_pointer(self.state, self.store, self.item('older'))
                self.assertEqual(json.loads(self.store.objects[pointer])['run_id'], 'older')


class DamagedRetentionTests(PrivateFixture):
    def check_damage(self, damage, execute):
        self.settings.update(retention_keep_database=1)
        oldest, _ = self.backup('oldest', created_at=1)
        good, _ = self.backup('good', created_at=2)
        damaged, manifest = self.backup('damaged', created_at=3)
        if damage == 'missing':
            damaged.unlink()
        else:
            damaged.write_bytes(b'corrupt archive')
        before = manifest.read_bytes()
        result = retention.retention(self.state, self.envelope, execute=execute)
        self.assertEqual(result['keep'], ['good'])
        self.assertEqual(result['local_delete'], ['oldest'])
        self.assertEqual([entry['run_id'] for entry in result['damaged']], ['damaged'])
        self.assertTrue(result['damaged'][0]['code'])
        self.assertNotIn('damaged', result['delete'])
        self.assertNotIn('damaged', result['removed']['local'])
        self.assertEqual(manifest.read_bytes(), before)
        self.assertEqual(damaged.exists(), damage != 'missing')
        self.assertTrue(good.exists())
        self.assertEqual(oldest.exists(), not execute)

    def test_corrupt_archive_execute(self):
        self.check_damage('corrupt', True)

    def test_damaged_run_keeps_its_remote_copy(self):
        self.remote(s3_retention_policy_database='count', s3_retention_keep_database=1,
                    retention_keep_database=1)
        damaged, _ = self.backup('damaged', created_at=1, deliver=True)
        self.backup('good', created_at=2, deliver=True)
        damaged.write_bytes(b'corrupt archive')
        remote = self.item('damaged')['remote']
        for execute in (False, True):
            with self.subTest(execute=execute):
                result = retention.retention(self.state, self.envelope, execute=execute)
                self.assertEqual([entry['run_id'] for entry in result['damaged']], ['damaged'])
                self.assertNotIn('damaged', result['delete'])
                self.assertIn(('fixture', remote['archive_key']), self.store.objects)
                self.assertIn(('fixture', remote['manifest_key']), self.store.objects)


class IntegratedOverview(PrivateFixture):
    def test_retention_execution_rechecks_verified_payloads_before_deleting(self):
        self.settings['retention_keep_database'] = 1
        older, _ = self.backup('older', created_at=1)
        newer, _ = self.backup('newer', created_at=2)
        with patch.object(engine, 'check_archive', side_effect=BackupError('archive-payload-mismatch')) as checked:
            result = retention.retention(self.state, self.envelope, execute=True)
        self.assertEqual(checked.call_count, 2)
        self.assertEqual({item['run_id'] for item in result['damaged']}, {'older', 'newer'})
        self.assertTrue(older.exists() and newer.exists())
