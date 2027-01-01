"""Which copies retention, delete and Get keep, and when a local staging copy may go: an encrypted one only after a
decrypt check of its S3 copy. Capture, retention, delete, Get and the cleanup after a backup act on the settings saved
while they waited,
and Get needs the key recorded for the copy."""
import contextlib
import copy
import fcntl
import importlib.util
import json
from unittest.mock import patch

from paymenter_backups import artifacts, cli, encryption, engine, presentation, requests, retention, retrieval, storage
from paymenter_backups.common import BackupError, read_json

import test_encryption
from private_fixture import ROOT, PrivateFixture

SPEC = importlib.util.spec_from_file_location('standalone_restore', ROOT / 'extension/Backups/runtime/restore.py')
restore = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(restore)


class StorageTests(PrivateFixture):
    def test_get_from_s3_after_losing_the_backup_folder(self):
        from paymenter_backups import retrieval
        self.remote()
        archive, _ = self.backup('survivor', deliver=True, folder='old')
        expected = archive.read_bytes()
        archive.parent.rename(self.base / 'disconnected')
        current = self.base / 'replacement'
        current.mkdir(mode=0o700)
        self.settings['local_path'] = str(current)
        def row():
            return presentation.run_entry(self.state, self.item('survivor'), set(), self.envelope)
        self.assertEqual(row()['download'], 'retrieve')
        self.assertIsNone(retrieval.retrieve_plan(self.state, self.envelope, 'survivor')['refusal'])
        target = current / archive.name
        target.write_bytes(b'keep')
        with self.assertRaisesRegex(BackupError, 'retrieve-local-copy-exists'):
            retrieval.retrieve(self.state, self.envelope, 'survivor')
        self.assertEqual(target.read_bytes(), b'keep')
        target.unlink()
        self.assertTrue(retrieval.retrieve(self.state, self.envelope, 'survivor')['retrieved'])
        self.assertEqual(target.read_bytes(), expected)
        self.assertEqual(row()['download'], 'ready')
        self.assertFalse(archive.parent.exists())

    def test_cleanup_keeps_the_pre_update_backup_here_and_in_s3(self):
        self.remote(retention_keep_full=1, s3_retention_policy_full='local-count')
        before, _ = self.backup('before', 'full-quiesced', 1, deliver=True)
        partial, _ = self.backup('partial', 'full-quiesced', 2, deliver=True, pending=True)
        self.assertEqual(retention.retention(self.state, self.envelope)['delete'], [])
        newer, _ = self.backup('newer', 'full-quiesced', 3, deliver=True, pending=True)
        # All three copies are past the age limit. Keep a usable survivor in S3 as well.
        self.settings.update(s3_retention_policy_full='age', s3_retention_days_full=1)
        result = retention.retention(self.state, self.envelope, execute=True)
        self.assertEqual(result['removed'], {'local': ['partial'], 's3': ['partial']})
        self.assertFalse(partial.exists())
        for name, path in [('before', before), ('newer', newer)]:
            self.assertEqual(self.store.objects['fixture', self.item(name)['remote']['archive_key']], path.read_bytes())

    def test_summary_keeps_the_last_unmarked_copy_in_each_location(self):
        self.remote()
        self.backup('before', 'full-quiesced', 1, deliver=True)
        self.backup('during', 'full-quiesced', 2, deliver=True, pending=True)
        self.backup('database', 'database-online', 3, deliver=True, pending=True)
        value = presentation.overview(self.state, self.envelope)
        self.assertEqual([row['run_id'] for row in value['runs'] if row.get('pending_migrations')], ['database', 'during'])
        for key in ('full', 's3_full', 'local', 's3'):
            self.assertEqual(value['last_good'][key], 'before', key)
        for key in ('database', 's3_database'):
            self.assertIsNone(value['last_good'][key], key)
        waiting = [{'action': 'run', 'arguments': {'mode': 'database-online'}, 'job_wait_since': 1.5}]
        self.assertTrue(presentation.job_wait_overdue(self.state, waiting, self.state.journals(), 90000))
        self.assertTrue(value['latest_full_pending'])
        self.assertEqual(value['latest_s3'], 'database')
        self.backup('after', 'full-quiesced', 4)
        value = presentation.overview(self.state, self.envelope)
        self.assertFalse(presentation.job_wait_overdue(self.state, waiting, self.state.journals(), 90000))
        self.assertFalse(value['latest_full_pending'])
        self.assertEqual(value['last_good']['full'], 'after')
        self.assertEqual(value['last_good']['s3_full'], 'before')

    def change(self, *absent, **changes):
        item = self.item('case') | changes
        for key in absent:
            item.pop(key, None)
        self.state.save(item)

    def lose_both_files(self):
        item = self.item('case')
        (self.state.root / 'backups/case.tar.gz').unlink()
        del self.store.objects['fixture', item['remote']['archive_key']]
        storage.observe_remote(self.state, self.envelope, item)

    def restores(self, location):
        """What restore.py says about the files alone: they can become the shop again."""
        folder = self.state.root / 'backups'
        if location == 's3':
            folder = self.base / 'downloaded'
            folder.mkdir(exist_ok=True)
            for suffix in ('.tar.gz', '.manifest.json'):
                data = self.store.objects.get(('fixture', storage.prefix(self.state, self.envelope) + 'case' + suffix))
                if data is not None:
                    (folder / ('case' + suffix)).write_bytes(data)
        try:
            manifest = restore.checked(folder / 'case.tar.gz', self.base, {})[1]
        except restore.Stop:
            return False
        return not manifest.get('pending_migrations')

    def stop_deletion(self, location):
        """Delete fails before it removes the first file."""
        if location == 's3':
            self.backup('later', 'full-quiesced', 3, deliver=True, pending=True)  # The newest S3 copy can't be deleted.
            self.store.fail_delete_key = self.item('case')['remote']['manifest_key']
        with patch.object(artifacts, 'remove_owned', side_effect=OSError), self.assertRaises(BackupError):
            retention.delete_run(self.state, self.envelope, 'case', location=location)
        self.store.fail_delete_key = None

    def stop_cleanup(self, key):
        self.change(**{key: {'at': 3, 'reason': 'retention', 'request_id': None, 'manifest': self.item('case')['manifest']}})

    def check_counted(self, usable):
        """The newest counted copy in each place is one the page can download or get now."""
        value = presentation.overview(self.state, self.envelope)
        rows = {row['run_id']: row for row in value['runs']}
        for location, use in zip(('local', 's3'), usable):
            newest = value['last_good'][location]
            self.assertEqual(newest, 'case' if use else 'older', location)
            self.assertIn(rows[newest]['download'], ('ready', 'retrieve'), location)

    def test_overview_deletion_coverage_and_restore_agree_on_each_copy(self):
        old = ('manifest', 'capture_complete')  # What the first version left out of its records.
        def missing_here(then, argument):
            then(argument)
            (self.state.root / 'backups/case.tar.gz').unlink()
        cases = {
            'complete': ({}, lambda: None, (True, True)),
            'old without marker': ({}, lambda: self.change(*old), (True, True)),
            'unfinished update': ({'pending': True}, lambda: None, (False, False)),
            'unfinished update known only from its files': ({'pending': True}, lambda: self.change(*old), (False, False)),
            'unknown update marker': ({'pending': 'yes'}, lambda: None, (False, False)),
            'another type on record': ({}, lambda: self.change(mode='database-online'), (False, False)),
            'interrupted capture': ({'deliver': False}, lambda: self.change(*old, phase='compressing', local_complete=False), (False, False)),
            'stopped cleanup here': ({}, lambda: self.stop_cleanup('local_delete_intent'), (False, True)),
            'stopped deletion here': ({}, lambda: self.stop_deletion('local'), (False, False)),
            'stopped deletion in S3': ({}, lambda: self.stop_deletion('s3'), (False, False)),
            'missing here, stopped deletion in S3': ({}, lambda: missing_here(self.stop_deletion, 's3'), (False, False)),
            'missing here, stopped cleanup in S3': ({}, lambda: missing_here(self.stop_cleanup, 'remote_delete_intent'), (False, False)),
            'missing file': ({}, self.lose_both_files, (False, False)),
            'remote only': ({}, lambda: retention.delete_run(self.state, self.envelope, 'case', location='local'), (False, True)),
        }
        for name, (options, prepare, usable) in cases.items():
            for action in ('delete', 'cleanup', 'schedule'):
                with self.subTest(name, action=action):
                    self.setUp()
                    self.remote(retention_keep_full=1, s3_retention_policy_full='local-count')
                    self.backup('older', 'full-quiesced', 1, deliver=True)
                    # An older version could save and upload a marker this one refuses.
                    with patch.object(artifacts, 'validate_manifest') if options.get('pending') == 'yes' else contextlib.nullcontext():
                        self.backup('case', 'full-quiesced', 2, **({'deliver': True} | options))
                    self.change(database_snapshot_lower_bound=101, database_coverage={'verified_at': 102})
                    prepare()
                    self.check_counted(usable)
                    for location, use in zip(('local', 's3'), usable):
                        if use or 'update' in name or name == 'missing file':
                            self.assertEqual(self.restores(location), use, location)
                    if action == 'schedule':
                        slot = requests.create(self.state, arguments={'mode': 'database-online'}, slot='database:slot-100', scheduled_metadata={
                            'schedule_kind': 'database', 'slot_at': 100, 'schedule_fingerprint': 'test', 'schedule_since': 0})
                        requests.reconcile_coverage(self.state, self.envelope)
                        # The first version recorded nothing that could cover a slot.
                        covered = any(usable) and not name.startswith('old')
                        self.assertEqual(read_json(requests.path(self.state, slot['request_id']))['status'], 'satisfied' if covered else 'pending')
                        continue
                    if action == 'cleanup':
                        retention.retention(self.state, self.envelope, execute=True)
                    for location, use, held in zip(('local', 's3'), usable, ('local_complete', 'remote_delivered')):
                        if action == 'delete':
                            with contextlib.nullcontext() if use else self.assertRaises(BackupError):
                                retention.delete_run(self.state, self.envelope, 'older', location=location)
                        self.assertEqual(self.item('older')[held], not use, location)
                    self.check_counted(usable)

    def test_manual_delete_never_relies_on_a_marked_survivor(self):
        self.remote()
        before, _ = self.backup('before', 'full-quiesced', 1, deliver=True)
        self.backup('during', 'full-quiesced', 2, deliver=True, pending=True)
        for location, code in [('local', 'delete-last-backup'), ('s3', 'delete-last-s3-backup')]:
            with self.subTest(location=location):
                plan = retention.delete_plan(self.state, self.envelope, 'before', location=location)
                self.assertEqual(plan['refusal'], code)
                with self.assertRaisesRegex(BackupError, code):
                    retention.delete_run(self.state, self.envelope, 'before', location=location)
        self.assertTrue(before.exists())
        self.backup('later', 'full-quiesced', 3, deliver=True, pending=True)
        self.assertTrue(retention.delete_run(self.state, self.envelope, 'during')['deleted'])
        self.backup('after', 'full-quiesced', 4, deliver=True)
        self.assertEqual(retention.delete_plan(self.state, self.envelope, 'before')['survivors'], ['after'])

    def test_manual_delete_rechecks_the_unmarked_survivor(self):
        self.backup('before', 'full-quiesced', 1)
        damaged, _ = self.backup('damaged', 'full-quiesced', 2)
        self.backup('during', 'full-quiesced', 3, pending=True)
        damaged.write_bytes(b'broken')
        with self.assertRaisesRegex(BackupError, 'delete-no-verified-survivor'):
            retention.delete_run(self.state, self.envelope, 'before', location='local')

    def test_manual_delete_requires_same_type_survivor_at_selected_location(self):
        self.backup('full', 'full-quiesced')
        database, _ = self.backup('database', 'database-online', 2)
        self.assertEqual(retention.delete_plan(self.state, self.envelope, 'full', location='local')['refusal'], 'delete-last-backup')
        with self.assertRaisesRegex(BackupError, 'delete-last-backup'):
            retention.delete_run(self.state, self.envelope, 'full', location='local')
        # A wrong recorded type must not let the last database backup go.
        item = self.item('database')
        item['mode'] = 'full-quiesced'
        self.state.save(item)
        with self.assertRaisesRegex(BackupError, 'delete-mode-unknown'):
            retention.delete_run(self.state, self.envelope, 'database', location='local')
        self.assertTrue(database.exists())

    def test_delete_and_cleanup_download_each_s3_archive_once(self):
        test_encryption.reuse_key_hashes(self)
        key = test_encryption.key_record()
        fingerprint = key['fingerprint']['value']
        self.envelope['tools']['gpg'] = '/usr/bin/gpg'
        self.envelope['archive_encryption_credentials'] = {
            'version': 1, 'active_fingerprint': fingerprint, 'pending_fingerprint': None, 'keys': {fingerprint: key}}
        sizes = {}
        for kind in ('plain', 'encrypted'):
            self.remote(s3_encryption=kind == 'encrypted', s3_retention_policy_database='count', s3_retention_keep_database=1)
            for action in ('delete', 'cleanup'):
                run = action + '-' + kind
                self.backup(run, deliver=True)
                name = self.item(run)['remote']['archive_key']
                sizes[run] = (name, len(self.store.objects['fixture', name]))
        self.backup('survivor', created_at=2, deliver=True)
        self.store.bytes_read.clear()
        for kind in ('plain', 'encrypted'):
            retention.delete_run(self.state, self.envelope, 'delete-' + kind, location='s3')
        retention.retention(self.state, self.envelope, execute=True)
        for run, (name, size) in sizes.items():
            with self.subTest(run=run):
                self.assertNotIn(('fixture', name), self.store.objects)
                self.assertEqual(self.store.bytes_read[name], size)

    def test_s3_only_removes_last_local_staging_after_content_proof_and_retry(self):
        self.remote(keep_local=False)
        archive, manifest = self.backup('only')
        result = storage.deliver(self.state, self.envelope, 'only')
        self.assertFalse(result['local_complete'])
        self.assertFalse(archive.exists())
        self.assertFalse(manifest.exists())
        self.assertFalse(self.item('only').get('retained_deleted'))
        trace_at = len(self.store.trace)
        result = storage.deliver(self.state, self.envelope, 'only')
        self.assertTrue(result['already_delivered'])
        self.assertTrue(any(op == 'get' for op, _, _ in self.store.trace[trace_at:]))
        entry = presentation.overview(self.state, self.envelope)['runs'][0]
        self.assertEqual((entry['local'], entry['download']), (False, 'retrieve'))

    def test_an_upload_read_back_wrong_is_not_delivered_and_keeps_the_local_copy(self):
        self.remote(keep_local=False)
        archive, _ = self.backup('only')
        with patch.object(storage, 'whole_hash', return_value=('0' * 64, 0)), self.assertRaisesRegex(BackupError, 's3-readback-mismatch'):
            storage.deliver(self.state, self.envelope, 'only')
        self.assertTrue(archive.exists())
        self.assertFalse(self.item('only').get('remote_delivered'))

    def test_encrypted_policy_has_no_plaintext_fallback_without_a_key(self):
        self.remote(s3_encryption=True)
        archive, _ = self.backup('only')
        with self.assertRaisesRegex(BackupError, 'archive-key-required'):
            storage.deliver(self.state, self.envelope, 'only')
        self.assertEqual(self.store.trace, [])
        self.assertTrue(archive.exists())

    def test_s3_only_changed_to_keep_local_and_keep_all_preserves_every_copy(self):
        self.remote(keep_local=True)
        first, _ = self.backup('older', created_at=1, deliver=True)
        self.backup('newer', created_at=2, deliver=True)
        current = copy.deepcopy(self.envelope)
        current['settings'].update(keep_local=True, retention_keep_database=2,
                                   s3_retention_policy_database='keep-all')
        old = copy.deepcopy(self.envelope)
        old['settings'].update(keep_local=False, retention_keep_database=1,
                               s3_retention_policy_database='count', s3_retention_keep_database=1)
        with patch.object(retention, 'staging_removal') as staging:
            result = retention.retention(self.state, old, execute=True, envelope_loader=lambda: current)
        staging.assert_not_called()
        self.assertEqual(result['removed'], {'local': [], 's3': []})
        self.assertTrue(first.exists())
        self.assertTrue(all(item['remote_delivered'] for item in self.state.journals()))

    def test_automatic_retention_observes_new_disabled_setting_under_lock(self):
        old = copy.deepcopy(self.envelope)
        old['settings']['automatic_retention'] = True
        current = copy.deepcopy(old)
        current['settings']['automatic_retention'] = False
        result = {}

        def reload():
            with (self.state.root / 'run.lock').open('rb') as probe:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return current

        with patch.object(cli, 'retention') as retention:
            cli.apply_automatic_retention(self.state, old, result, envelope_loader=reload)
        retention.assert_not_called()
        self.assertNotIn('retention', result)

    def test_capture_refreshes_before_admission_or_budget_cleanup(self):
        with patch.object(engine, 'plan') as admission:
            with self.assertRaisesRegex(RuntimeError, 'current configuration refused'):
                engine.capture(self.state, self.envelope,
                               envelope_loader=lambda: (_ for _ in ()).throw(RuntimeError('current configuration refused')))
        admission.assert_not_called()

    def test_delete_and_retrieve_refresh_before_journal_or_destination_proof(self):
        current = copy.deepcopy(self.envelope)
        for operation, arguments in ((retention.delete_run, ('missing',)), (retrieval.retrieve, ('missing',))):
            with self.subTest(operation=operation.__name__):
                with patch.object(artifacts, 'owned_manifest') as proof:
                    with self.assertRaisesRegex(RuntimeError, 'current configuration refused'):
                        operation(self.state, self.envelope, *arguments,
                                  envelope_loader=lambda: (_ for _ in ()).throw(RuntimeError('current configuration refused')))
                proof.assert_not_called()


class EncryptedStorageTests(PrivateFixture):
    def setUp(self):
        super().setUp()
        test_encryption.reuse_key_hashes(self)
        self.remote(s3_encryption=True, keep_local=False)
        self.envelope['tools']['gpg'] = '/usr/bin/gpg'
        self.key = test_encryption.key_record()
        self.fingerprint = self.key['fingerprint']['value']
        self.envelope['archive_encryption_credentials'] = {
            'version': 1, 'active_fingerprint': self.fingerprint,
            'pending_fingerprint': None, 'keys': {self.fingerprint: self.key}}
        self.s3 = test_encryption.MemoryS3()
        provider = patch.object(storage, 'client', return_value=self.s3)
        provider.start()
        self.addCleanup(provider.stop)

    def test_encrypted_s3_only_removal_and_remote_only_retry_decrypt(self):
        archive, manifest = self.backup('only')
        result = storage.deliver(self.state, self.envelope, 'only')
        self.assertFalse(result['local_complete'])
        self.assertFalse(archive.exists())
        self.assertFalse(manifest.exists())
        item = self.item('only')
        self.assertEqual(item['remote_verification']['level'], 'restore')
        self.assertEqual(item['remote_verification']['source'], 's3-verify')
        self.assertFalse(item.get('retained_deleted'))
        remote = item['remote']
        self.assertTrue(all(remote[field] in self.s3.objects for field in ('archive_key', 'recovery_key', 'manifest_key')))
        frozen = dict(self.s3.objects)
        with patch.object(encryption, 'transform', wraps=encryption.transform) as transform:
            result = storage.deliver(self.state, self.envelope, 'only')
        self.assertTrue(result['already_delivered'])
        self.assertEqual(sum(call.kwargs.get('decrypt', False) for call in transform.call_args_list), 2)
        self.assertEqual(self.s3.objects, frozen)
        self.assertFalse(list(self.state.run_path('only').glob('delivery.*.gpg')))

    def test_get_requires_the_key_recorded_for_this_copy(self):
        from paymenter_backups import engine, presentation
        self.backup('away', deliver=True)
        def row():
            return presentation.run_entry(self.state, self.item('away'), set(), self.envelope)
        keys = self.envelope['archive_encryption_credentials']['keys']
        keys.pop(self.fingerprint)
        missing = row()
        self.assertIsNone(missing['download'])
        self.assertEqual(missing['remote_error'], 'archive-key-unavailable')
        self.assertEqual((missing['in_s3'], missing['s3_usable']), (True, False))
        before = self.item('away')
        with self.state.lock(), self.assertRaisesRegex(BackupError, 'archive-key-unavailable'):
            engine.verify(self.state, 'away', record=True, envelope=self.envelope)
        self.assertEqual(self.item('away').get('remote_observation'), before.get('remote_observation'))
        self.assertEqual(row()['remote'], 'archive-key-unavailable')
        self.assertEqual(retrieval.retrieve_plan(self.state, self.envelope, 'away')['refusal'], 'archive-key-unavailable')
        keys[self.fingerprint] = self.key
        self.assertEqual((row()['download'], row()['in_s3'], row()['s3_usable']), ('retrieve', True, True))

    def test_other_type_cannot_replace_damaged_encrypted_survivor(self):
        pointer = storage.prefix(self.state, self.envelope) + 'lastmanifest.json'
        self.settings.update(retention_keep_full=1, retention_keep_database=1)
        for name, mode, at in (('f1', 'full-quiesced', 1), ('d1', 'database-online', 2),
                               ('f2', 'full-quiesced', 3), ('d2', 'database-online', 4)):
            self.backup(name, mode, at, deliver=True)
            # Every upload moves the pointer in S3 to its own copy, before any cleanup runs.
            self.assertEqual(json.loads(self.s3.objects[pointer])['run_id'], name)
        remote = self.item('f2')['remote']
        cipher = self.s3.objects[remote['archive_key']]
        self.s3.objects[remote['archive_key']] = cipher[:-1] + bytes([cipher[-1] ^ 1])
        result = retention.retention(self.state, self.envelope, execute=True)
        self.assertEqual(result['removed']['s3'], ['d1'])
        self.assertTrue(self.item('f1')['remote_delivered'])
        self.assertTrue(self.item('f2')['remote_delivered'])
        self.assertIn('delete-no-verified-s3-survivor', [entry['code'] for entry in result['skipped']])
