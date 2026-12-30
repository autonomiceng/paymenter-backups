"""Scheduled backups: which slots become requests, when they wait or expire, which backups cover them, an upload still
owed after a worker restart or while a backup holds the run lock, and a schedule file this version did not write."""
from unittest.mock import patch

from paymenter_backups import config, engine, requests, retention, storage
from paymenter_backups.common import BackupError, atomic_json, read_json

from private_fixture import PrivateFixture, instant


class SchedulerTests(PrivateFixture):
    def enable(self):
        self.settings.update(full_schedule='daily', full_time='03:00', database_schedule='daily', database_time='03:00')
        config.normalize(self.settings)
        requests._sync_schedule(self.state, self.settings, now=instant('2026-10-01T00:00:00+00:00'))

    def test_deferred_full_and_database_alternate_without_starvation(self):
        self.enable()
        at = instant('2026-10-02T03:00:00+00:00')
        first = self.tick(at)['launched'][0]
        item = read_json(requests.path(self.state, first))
        item.update(status='deferred', retry_at=at + 60)
        atomic_json(requests.path(self.state, first), item)
        second = self.tick(at + 1)['launched'][0]
        self.assertNotEqual(first, second)
        item = read_json(requests.path(self.state, second))
        item.update(status='deferred', retry_at=at + 60)
        atomic_json(requests.path(self.state, second), item)
        self.assertEqual(self.tick(at + 61)['launched'], [first])
        for done in (first, second):
            item = read_json(requests.path(self.state, done))
            self.backup('run-' + done, item['arguments']['mode'], at + 80)
            item.update(status='complete', finished_at=at + 90, result={'run_id': 'run-' + done})
            atomic_json(requests.path(self.state, done), item)
        # The tick moves both to history first; their slots stay done.
        self.assertEqual(self.tick(at + 120)['launched'], [])
        self.assertEqual(list((self.state.root / 'requests').glob('*.json')), [])
        self.assertEqual({item['request_id']: item['status'] for item in requests.list_requests(self.state)},
                         {first: 'complete', second: 'complete'})

    def test_a_schedule_file_from_an_older_version_starts_both_kinds_from_now(self):
        self.enable()
        target, now = self.state.root / 'schedule.json', instant('2026-10-02T00:00:00+00:00')
        atomic_json(target, {'schema_version': 1, 'fingerprint': 'old', 'since': 1})
        requests._sync_schedule(self.state, self.settings, now=now)
        self.assertEqual({kind: item['since'] for kind, item in read_json(target)['kinds'].items()},
                         {'full': now, 'database': now})
        for unreadable in ({'schema_version': 1}, {'schema_version': 3, 'kinds': {}}):
            atomic_json(target, unreadable)
            with self.assertRaises(BackupError):
                requests._sync_schedule(self.state, self.settings, now=now)
            self.assertEqual(read_json(target), unreadable)

    def scheduled_database(self, slot_at):
        return requests.create(self.state, arguments={'mode': 'database-online'}, slot='database:slot-' + str(slot_at),
                               scheduled_metadata={'schedule_kind': 'database', 'slot_at': slot_at, 'schedule_fingerprint': 'test', 'schedule_since': 0})

    def coverage(self, run_id, lower_bound):
        item = self.item(run_id)
        item.update(database_snapshot_lower_bound=lower_bound,
                    database_coverage={'snapshot_lower_bound': lower_bound, 'verified_at': lower_bound + 1})
        self.state.save(item)

    def test_tick_uses_current_local_verification_and_launches_without_expensive_proof(self):
        slot = instant('2026-10-02T03:00:00+00:00')
        self.settings.update(database_schedule='daily', database_time='03:00')
        config.normalize(self.settings)
        requests._sync_schedule(self.state, self.settings, now=slot - 3600)
        self.backup('current-full', 'full-quiesced')
        self.coverage('current-full', slot + 60)
        with patch.object(engine, 'verify', side_effect=AssertionError('tick cannot hash archives')), patch.object(storage, 'checked_remote', side_effect=AssertionError('tick cannot contact storage')):
            self.assertEqual(self.tick(slot + 600)['launched'], [])
        receipt = requests.list_requests(self.state)[0]
        self.assertEqual((receipt['status'], receipt['covered_by']), ('satisfied', 'current-full'))
        # On the next day's outage, historical remote delivery and stale local
        # verification must not make the bounded tick wait for expensive proof.
        self.coverage('current-full', slot + 86400 + 60)
        item = self.item('current-full')
        item.update(verification=None, remote_delivered=True)
        self.state.save(item)
        with patch.object(engine, 'verify', side_effect=AssertionError('tick cannot hash archives')), patch.object(storage, 'checked_remote', side_effect=AssertionError('tick cannot contact storage')):
            launched = self.tick(slot + 86400 + 600)['launched']
        fresh = next(item for item in requests.list_requests(self.state) if item['slot_at'] == slot + 86400)
        self.assertEqual(launched, [fresh['request_id']])
        self.assertEqual(fresh['status'], 'launching')
        fresh['status'] = 'complete'
        atomic_json(requests.path(self.state, fresh['request_id']), fresh)
        self.coverage('current-full', slot + 2 * 86400 + 60)
        item = self.item('current-full')
        item['local_complete'] = False
        self.state.save(item)
        with patch.object(engine, 'verify', side_effect=AssertionError('tick cannot hash archives')), patch.object(storage, 'checked_remote', side_effect=AssertionError('tick cannot contact storage')):
            launched = self.tick(slot + 2 * 86400 + 600)['launched']
        remote_only = next(item for item in requests.list_requests(self.state) if item['slot_at'] == slot + 2 * 86400)
        self.assertEqual(launched, [remote_only['request_id']])
        self.assertEqual(remote_only['status'], 'launching')

    def test_full_backup_during_an_update_cannot_cover_a_database_slot(self):
        request = self.scheduled_database(100)
        self.backup('during', 'full-quiesced', pending=True)
        self.coverage('during', 101)
        requests.reconcile_coverage(self.state)
        self.assertEqual(read_json(requests.path(self.state, request['request_id']))['status'], 'pending')

    def test_failed_unrecovered_or_pre_slot_full_does_not_cover(self):
        request = self.scheduled_database(100)
        self.backup('full', 'full-quiesced')
        for changes in ({'database_snapshot_lower_bound': 99, 'database_coverage': {'snapshot_lower_bound': 99}},
                        {'database_snapshot_lower_bound': 101, 'capture_complete': False, 'database_coverage': {'snapshot_lower_bound': 101}},
                        {'database_snapshot_lower_bound': 101, 'capture_complete': True, 'service_recovered': False, 'database_coverage': {'snapshot_lower_bound': 101}}):
            item = self.item('full')
            item.update(changes)
            self.state.save(item)
            requests.reconcile_coverage(self.state)
            self.assertEqual(read_json(requests.path(self.state, request['request_id']))['status'], 'pending')

    def test_captured_delivery_survives_worker_exit_schedule_disable_and_age_limit(self):
        self.remote()
        self.enable()
        at = instant('2026-10-02T03:00:00+00:00')
        request_id = self.tick(at)['launched'][0]
        self.backup('captured', 'full-quiesced', created_at=at)
        journal = self.item('captured')
        journal.update(request_id=request_id, delivery_required=True,
                       delivery_scope=storage.remote_scope(self.state, self.envelope))
        self.state.save(journal)
        item = read_json(requests.path(self.state, request_id))
        item.update(status='running', worker=None)
        atomic_json(requests.path(self.state, request_id), item)
        self.settings.update(full_schedule='off', database_schedule='off', request_max_age=1)
        later = at + 86400
        requests._sync_schedule(self.state, self.settings, now=later)
        self.assertEqual(self.tick(later)['launched'], [request_id])
        resumed = read_json(requests.path(self.state, request_id))
        self.assertEqual((resumed['action'], resumed['arguments']), ('deliver', {'run_id': 'captured'}))
        self.assertEqual(resumed['delivery_scope'], journal['delivery_scope'])
        # Storage edits cannot let retention discard an upload still owed.
        self.backup('newer', 'full-quiesced', created_at=later)
        self.settings.update(destination='local', upload_s3=False, retention_keep_full=1)
        self.assertNotIn('captured', retention.retention(self.state, self.envelope)['local_delete'])
        resumed.update(status='deferred')
        atomic_json(requests.path(self.state, request_id), resumed)
        requests.cancel(self.state, request_id)
        self.assertFalse(self.item('captured')['delivery_required'])
        self.assertIn('captured', retention.retention(self.state, self.envelope)['local_delete'])

    def test_remote_only_coverage_requires_current_complete_remote_proof(self):
        self.remote(keep_local=False)
        self.backup('remote-full', 'full-quiesced', deliver=True)
        self.coverage('remote-full', 101)
        self.assertFalse(self.item('remote-full')['local_complete'])
        request = self.scheduled_database(100)
        requests.reconcile_coverage(self.state)
        self.assertEqual(read_json(requests.path(self.state, request['request_id']))['status'], 'pending')
        remote = self.item('remote-full')['remote']
        key = (remote['bucket'], remote['archive_key'])
        saved = self.store.objects.pop(key)
        requests.reconcile_coverage(self.state, self.envelope)
        self.assertEqual(read_json(requests.path(self.state, request['request_id']))['status'], 'pending')
        checked = self.item('remote-full')
        self.assertEqual((checked['remote_observation']['status'], checked['remote_verification']), ('missing', {}))
        self.store.objects[key] = saved
        requests.reconcile_coverage(self.state, self.envelope)
        self.assertEqual(read_json(requests.path(self.state, request['request_id']))['status'], 'satisfied')
        checked = self.item('remote-full')
        self.assertEqual((checked['remote_observation']['status'], checked['remote_verification']['source']), ('delivered', 's3-verify'))

    def test_cancel_waiting_non_delivery_while_run_lock_is_held(self):
        for status in ('pending', 'deferred'):
            item = requests.create(self.state)
            atomic_json(requests.path(self.state, item['request_id']), dict(item, status=status))
            with self.state.lock():
                self.assertEqual(requests.cancel(self.state, item['request_id'])['status'], 'cancelled')
        # Deliver cancellation still needs the journal lock, then releases its hold.
        self.backup('captured')
        journal = self.item('captured')
        journal['delivery_required'] = True
        self.state.save(journal)
        item = requests.create(self.state, 'deliver', {'run_id': 'captured'})
        with self.state.lock(), self.assertRaisesRegex(BackupError, '^busy$'):
            requests.cancel(self.state, item['request_id'])
        self.assertEqual(read_json(requests.path(self.state, item['request_id']))['status'], 'pending')
        requests.cancel(self.state, item['request_id'])
        self.assertFalse(self.item('captured')['delivery_required'])
        # Re-check the action after a tick converts run -> deliver between reads.
        journal['delivery_required'] = True
        self.state.save(journal)
        item = requests.create(self.state)
        target = requests.path(self.state, item['request_id'])
        first = True
        def convert_before_lock(path):
            nonlocal first
            value = read_json(path)
            if path == target and first:
                first = False
                atomic_json(target, dict(value, action='deliver', arguments={'run_id': 'captured'}))
            return value
        with patch.object(requests, 'read_json', side_effect=convert_before_lock):
            requests.cancel(self.state, item['request_id'])
        self.assertEqual(read_json(target)['status'], 'cancelled')
        self.assertFalse(self.item('captured')['delivery_required'])
