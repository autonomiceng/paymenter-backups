"""An upload and its S3 destination: a change ends it, staff start it again, and nothing prepared is lost."""
import os
import unittest
from unittest.mock import Mock, patch

import test_encryption

from paymenter_backups import artifacts, remote_artifacts, retention, storage
from paymenter_backups.common import BackupError, atomic_json


class UploadDestination(unittest.TestCase):
    setUp = test_encryption.Encryption.setUp
    archive = test_encryption.Encryption.archive

    def work(self, request):
        from paymenter_backups import requests
        from paymenter_backups.common import read_json
        saved = requests.path(self.state, request['request_id'])
        atomic_json(saved, dict(read_json(saved), status='launching'))
        requests.worker(self.state, self.envelope, request['request_id'])
        return read_json(saved)

    def press(self, run_id):
        from paymenter_backups import requests
        return self.work(requests.create(self.state, action='deliver', arguments={'run_id': run_id}))

    def own_upload(self, run_id):
        """A backup's own upload, prepared for the current destination and stopped by S3."""
        from paymenter_backups import requests
        from paymenter_backups.engine import verify
        request = requests.create(self.state, arguments={'mode': 'database-online'})
        item = self.archive(run_id, os.urandom(262144))
        item.update(request_id=request['request_id'], capture_complete=True, delivery_required=True,
                    delivery_scope=storage.remote_scope(self.state, self.envelope))
        self.state.save(item)
        with self.state.lock():
            verify(self.state, run_id, record=True)  # A capture ends with this full check.
        self.assertEqual(self.work(request)['status'], 'deferred')
        return request

    def upload_state(self, run_id):
        item = artifacts.journal(self.state, run_id)
        encrypted = sorted(path.name for path in self.state.run_path(run_id).glob('delivery.*'))
        return (item.get('delivery_intent') or item.get('remote') or {}).get('bucket'), bool(item.get('remote_delivered')), encrypted

    def test_upload_for_a_changed_destination_ends_and_staff_start_it_again(self):
        from paymenter_backups import requests
        from paymenter_backups.engine import storage_usage
        settings = self.envelope['settings']
        settings['automatic_retention'] = False
        work, press, own_upload, state_of = self.work, self.press, self.own_upload, self.upload_state
        def used():
            # Journals and task records change by a few hundred bytes; an archive or its encrypted copy is 256 KiB.
            return round(storage_usage(self.state, settings) / 262144)
        both = ['delivery.archive.gpg', 'delivery.recovery.gpg']

        # Nothing was sent before the bucket changed.
        self.s3.fail = '.tar.gz.gpg'
        request = own_upload('unsent')
        self.assertEqual((state_of('unsent'), used()), (('synthetic', False, both), 2))
        settings['s3_bucket'] = 'second'
        trace = list(self.s3.trace)
        ended = work(request)
        self.assertEqual((ended['status'], ended['error']), ('failed', 'delivery-destination-changed'))
        self.assertEqual((state_of('unsent'), used(), self.s3.trace), (('synthetic', False, both), 2, trace))
        self.assertEqual(artifacts.journal(self.state, 'unsent')['delivery_error'], 'delivery-destination-changed')
        self.s3.fail = None
        with self.state.lock():
            waiting = press('unsent')  # A backup is running, so the try staff asked for hasn't begun.
        self.assertEqual((waiting['status'], state_of('unsent')), ('deferred', ('synthetic', False, both)))
        self.assertEqual(work(waiting)['status'], 'complete')
        self.assertEqual((state_of('unsent'), used()), (('second', True, []), 1))
        self.assertIsNone(artifacts.journal(self.state, 'unsent')['delivery_error'])
        storage.checked_remote(self.state, self.envelope, artifacts.journal(self.state, 'unsent'))

        # The archive was sent before the bucket changed.
        self.s3.fail = '.recovery.json.gpg'
        request = own_upload('part-sent')
        self.assertEqual((state_of('part-sent'), used()), (('second', False, both), 3))
        settings['s3_bucket'] = 'third'
        self.assertEqual(work(request)['status'], 'failed')
        waiting = press('part-sent')
        self.assertEqual((waiting['status'], state_of('part-sent'), used()), ('deferred', ('third', False, both), 3))
        # The upload staff asked for waits, the bucket changes, and its own next try moves nothing.
        settings['s3_bucket'] = 'fourth'
        ended = work(waiting)
        self.assertEqual((ended['status'], ended['error']), ('failed', 'delivery-destination-changed'))
        self.assertEqual((state_of('part-sent'), used()), (('third', False, both), 3))
        retention.delete_run(self.state, self.envelope, 'part-sent', location='local')
        self.assertEqual((state_of('part-sent'), used()), ((None, False, []), 1))
        self.assertTrue(artifacts.journal(self.state, 'part-sent')['retained_deleted'])

    def folder_away(self):
        """The folder that holds the backups is offline until the returned call."""
        folder = self.state.root / 'backups'
        folder.rename(self.state.root / 'away')
        return lambda: (self.state.root / 'away').rename(folder)

    def cleanup(self):
        return retention.retention(self.state, self.envelope, execute=True)

    def test_cleanup_drops_what_a_cancelled_upload_prepared_once_the_backup_is_verified(self):
        from paymenter_backups import requests
        both = ['delivery.archive.gpg', 'delivery.recovery.gpg']
        self.s3.fail = '.recovery.json.gpg'
        request = self.own_upload('kept')
        back = self.folder_away()
        self.assertEqual(requests.cancel(self.state, request['request_id'])['status'], 'cancelled')
        self.cleanup()
        self.assertEqual(self.upload_state('kept'), ('synthetic', False, both))  # They may be the only copy.
        back()
        for _ in range(2):  # A second pass finds nothing left to do.
            self.assertEqual((self.cleanup()['skipped'], self.upload_state('kept')), ([], (None, False, [])))
        self.assertTrue(artifacts.journal(self.state, 'kept')['local_complete'])

    def test_cancel_leaves_what_another_waiting_upload_will_use(self):
        from paymenter_backups import requests
        both = ['delivery.archive.gpg', 'delivery.recovery.gpg']
        self.s3.fail = '.recovery.json.gpg'
        other = requests.create(self.state, action='deliver', arguments={'run_id': 'shared'})
        request = self.own_upload('shared')
        requests.cancel(self.state, request['request_id'])
        self.cleanup()
        self.assertEqual(self.upload_state('shared'), ('synthetic', False, both))
        self.s3.fail = None
        self.assertEqual(self.work(other)['status'], 'complete')
        self.assertEqual(self.upload_state('shared'), ('synthetic', True, []))

    def test_delete_that_stopped_after_the_prepared_files_went_finishes_when_repeated(self):
        from paymenter_backups.engine import verify
        self.archive('survivor')
        with self.state.lock():
            verify(self.state, 'survivor', record=True)
        self.s3.fail = '.recovery.json.gpg'
        self.archive('gone')
        with self.assertRaises(BackupError):
            storage.deliver(self.state, self.envelope, 'gone')
        drop = remote_artifacts.discard_preparation
        def stop(state, item):
            drop(state, item)
            raise RuntimeError('stopped')
        with patch.object(remote_artifacts, 'discard_preparation', stop), self.assertRaises(RuntimeError):
            retention.delete_run(self.state, self.envelope, 'gone', location='local')
        self.assertTrue(retention.delete_run(self.state, self.envelope, 'gone', location='local')['deleted'])
        self.assertEqual(self.upload_state('gone'), (None, False, []))

    def test_upload_again_replaces_what_was_prepared_only_once_the_backup_folder_is_back(self):
        from paymenter_backups.engine import verify
        both = ['delivery.archive.gpg', 'delivery.recovery.gpg']
        self.s3.fail = '.recovery.json.gpg'
        request = self.own_upload('kept')
        self.envelope['settings']['s3_bucket'] = 'second'
        self.assertEqual(self.work(request)['status'], 'failed')
        back = self.folder_away()
        with self.assertRaises(BackupError) as source:
            verify(self.state, 'kept')
        waiting = self.press('kept')
        self.assertEqual((waiting['status'], waiting['error']), ('deferred', source.exception.code))
        self.assertEqual(self.upload_state('kept'), ('synthetic', False, both))
        back()
        self.s3.fail = None
        # Its destination is the current one, so its next try replaces what was prepared for the old one.
        self.assertEqual(self.work(waiting)['status'], 'complete')
        self.assertEqual(self.upload_state('kept'), ('second', True, []))

    def test_staff_upload_keeps_the_destination_of_its_first_real_try(self):
        settings = self.envelope['settings']
        self.archive('waited')
        with self.state.lock():
            waiting = self.press('waited')  # A backup is running: this try never began.
        settings['s3_bucket'] = 'second'
        self.assertEqual(self.work(waiting)['status'], 'complete')
        self.assertEqual(self.upload_state('waited'), ('second', True, []))

        # A try that stops before it prepares anything has still begun.
        self.archive('began')
        acknowledged, self.record['acknowledgement'] = self.record['acknowledgement'], None
        waiting = self.press('began')
        self.assertEqual(waiting['status'], 'deferred')
        self.record['acknowledgement'] = acknowledged
        settings['s3_bucket'] = 'third'
        trace = list(self.s3.trace)
        ended = self.work(waiting)
        self.assertEqual((ended['status'], ended['error']), ('failed', 'delivery-destination-changed'))
        self.assertEqual((self.upload_state('began'), self.s3.trace), ((None, False, []), trace))

    def test_staff_upload_with_a_part_sent_ends_when_the_destination_changes(self):
        settings = self.envelope['settings']
        settings.update(s3_encryption=False, plaintext_offsite_acknowledged=True)
        sent = []
        def part(Bucket, Key, UploadId, PartNumber, Body, ContentLength):
            if PartNumber > 1:
                raise RuntimeError('synthetic part failure')
            sent.append(Bucket)
            return {'ETag': 'one'}
        self.s3.create_multipart_upload = lambda Bucket, Key: {'UploadId': 'unfinished'}
        self.s3.upload_part = part
        self.s3.abort_multipart_upload = Mock(side_effect=RuntimeError('synthetic abort failure'))
        self.archive('parts', os.urandom(9 * 1024**2))
        waiting = self.press('parts')
        self.assertEqual((waiting['status'], sent), ('deferred', ['synthetic']))
        self.assertEqual(artifacts.journal(self.state, 'parts')['multipart']['upload_id'], 'unfinished')
        settings['s3_bucket'] = 'second'
        ended = self.work(waiting)
        self.assertEqual((ended['status'], ended['error'], sent), ('failed', 'delivery-destination-changed', ['synthetic']))
        self.assertEqual(artifacts.journal(self.state, 'parts')['delivery_error'], 'delivery-destination-changed')


if __name__ == '__main__':
    unittest.main()
