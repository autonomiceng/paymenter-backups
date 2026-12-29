"""An upload and its S3 destination: a change ends it, staff start it again, and nothing prepared is lost."""
import os
import unittest

import test_encryption
import test_history_states

from paymenter_backups import artifacts, presentation, retention, storage
from paymenter_backups.common import atomic_json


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
        from paymenter_backups.disk import storage_usage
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

    @unittest.skipUnless(test_history_states.PHP, 'PHP CLI required')
    def test_retry_can_publish_the_manifest_without_the_local_upload_file(self):
        self.s3.fail = '.manifest.json'
        self.own_upload('resume')
        (self.state.run_path('resume') / 'delivery.archive.gpg').unlink()
        self.s3.fail = None
        row = presentation.run_entry(self.state, artifacts.journal(self.state, 'resume'), set(), self.envelope)
        self.assertTrue(test_history_states.history_page([row], 'resume')['retryVisible'])
        self.assertTrue(storage.deliver(self.state, self.envelope, 'resume')['remote_delivered'])
        storage.checked_remote(self.state, self.envelope, artifacts.journal(self.state, 'resume'))

    def test_missing_encrypted_upload_file_does_not_block_a_new_bucket(self):
        from paymenter_backups.common import BackupError
        self.s3.fail = '.tar.gz.gpg'
        self.own_upload('move')
        (self.state.run_path('move') / 'delivery.archive.gpg').unlink()
        self.s3.fail = None
        with self.assertRaisesRegex(BackupError, 'delivery-ciphertext-unavailable'):
            storage.deliver(self.state, self.envelope, 'move')
        self.envelope['settings']['s3_bucket'] = 'replacement'
        self.assertTrue(storage.deliver(self.state, self.envelope, 'move')['remote_delivered'])
        self.assertEqual(self.upload_state('move'), ('replacement', True, []))

    def cleanup(self):
        return retention.retention(self.state, self.envelope, execute=True)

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


if __name__ == '__main__':
    unittest.main()
