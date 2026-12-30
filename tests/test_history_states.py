"""An upload-failed backup says where its copy is, and the restore steps name the right files, quoted for a shell."""
import json
import os
import pathlib
import shlex
import shutil
import subprocess
import unittest

from paymenter_backups.presentation import s3_copy

ROOT = pathlib.Path(__file__).resolve().parents[1]
PHP = os.environ.get('PAYMENTER_BACKUPS_TEST_PHP') or shutil.which('php')


def run(run_id, **changes):
    item = dict(run_id=run_id, request_id=None, created_at=1000.0, finished_at=1041.0, mode='database-online',
                status='ready', download='ready', remote='none', local=True, size=4096, verified_at=1041.0,
                verification_source='capture')
    item.update(changes)
    return item


def history_page(runs, details, requests=(), search=None, **overview):
    result = subprocess.run([PHP, str(ROOT / 'tests/fixtures/history-table.php'), str(ROOT)],
                            input=json.dumps(dict(overview=dict(overview, runs=runs, requests=list(requests)), details=details, search=search)),
                            text=True, capture_output=True, timeout=5)
    if result.returncode:
        raise AssertionError(result.stdout + result.stderr)
    return json.loads(result.stdout)


@unittest.skipUnless(PHP, 'PHP CLI required')
class HistoryStates(unittest.TestCase):
    def render(self, runs, details, requests=(), **overview):
        # Each run says what the engine says about its S3 copy.
        runs = [dict(item, **s3_copy(item['remote'])) for item in runs]
        value = history_page(runs, details, requests, **overview)
        rows = {row['__key']: row for row in value['items']}
        return rows, dict(zip(rows, value['classes'])), value

    def test_delete_refusals_explain_which_replacement_counts_in_history_and_details(self):
        def advice(code, mode, marked=None):
            runs = [run('chosen', mode=mode, remote='delivered', path='/srv/backup.tar.gz', remote_checked_at=1042,
                        pending_migrations=marked == 'chosen')]
            if marked and marked != 'chosen':
                runs.append(run('during', mode=marked, pending_migrations=True, remote='delivered'))
            task = dict(action='delete', request_id='remove', run_id='chosen', status='failed', error=code, created_at=1100)
            rows, _, page = self.render(runs, 'chosen', [task])
            entries = page['details']['entries']
            for field in ('What went wrong', 'What to do'):
                self.assertIn(entries[field], rows['chosen']['detail'])
            return entries['What went wrong'], entries['What to do']

        full, database = 'full-quiesced', 'database-online'
        for code in ('delete-last-backup', 'delete-last-s3-backup', 'delete-latest-remote-copy'):
            with self.subTest(code=code):
                ordinary = advice(code, full)
                self.assertEqual(ordinary, advice(code, full, database))
                changed = advice(code, full, full)
                self.assertNotEqual(ordinary[1], changed[1])
                self.assertEqual(changed, advice(code, full, 'chosen'))
                self.assertNotEqual(changed[1], advice(code, database, database)[1])
        self.assertNotEqual(advice('delete-last-backup', full, full)[1], advice('delete-last-s3-backup', full, full)[1])

    def test_upload_failed_says_where_it_is_and_what_to_do(self):
        rows, classes, details = self.render([run('kept', remote='failed', delivery_error='s3-delivery-failed')], 'kept')
        self.assertEqual((rows['kept']['status_label'], rows['kept']['status_color']), ('Upload failed', 'warning'))
        self.assertEqual(rows['kept']['detail'], 'Kept on this server. Check the S3 keys in '
                         '<a class="underline" href="/admin/backups?tab=settings#s3">Settings</a>, then retry.')
        self.assertIsNone(classes['kept'])
        self.assertEqual(details['details']['entries']['In S3'], 'No, the upload failed')

    def test_an_unreachable_bucket_hides_only_why_uploads_failed(self):
        failed = dict(remote='failed', delivery_error='s3-delivery-failed')
        damaged = dict(failed, status='damaged', verification_error='archive-checksum-mismatch')
        def task(run_id, action, error):
            return dict(request_id=run_id + action, run_id=run_id, action=action, status='failed', error=error, created_at=2.0)
        runs = [run('kept', **failed), run('again', **failed), run('damaged', **damaged), run('unread', **failed), run('unchecked', **dict(failed, download='verify'))]
        tasks = [task('again', 'deliver', 'remote-check-failed'), task('damaged', 'deliver', 's3-delivery-failed'), task('unread', 'verify', 'archive-checksum-mismatch')]
        there, away = (self.render(runs, 'kept', tasks, s3_unreachable=unreachable)[0] for unreachable in (False, True))
        for run_id in ('kept', 'again'):
            self.assertIsNotNone(there[run_id]['detail'])
            self.assertIsNone(away[run_id]['detail'])
        for run_id in ('damaged', 'unread', 'unchecked'):
            self.assertIsNotNone(away[run_id]['detail'])
            self.assertEqual(away[run_id]['detail'], there[run_id]['detail'])

    def test_a_failed_storage_test_keeps_specific_upload_errors_visible(self):
        runs = [run(code, remote='failed', delivery_error=code)
                for code in ('delivery-ciphertext-unavailable', 'legacy-plaintext-delivery-blocked')]
        offline = self.render(runs, runs[0]['run_id'], [], s3_unreachable=True)[0]
        for entry in runs:
            self.assertTrue(offline[entry['run_id']]['detail'])

    def test_a_later_s3_test_only_replaces_generic_upload_advice(self):
        runs = [run(code, remote='failed', delivery_error=code) for code in
                ('destination-test-failed', 's3-delivery-failed', 'delivery-ciphertext-unavailable', 's3-readback-mismatch')]
        def rows(at):
            return self.render(runs, runs[0]['run_id'], configuration={'installation': {
                'storage_test': {'state': 'passed', 'at': at}}})[0]
        before, after = rows(1000), rows(1100)
        for code in ('destination-test-failed', 's3-delivery-failed'):
            self.assertTrue(before[code]['detail'])
            self.assertIsNone(after[code]['detail'])
        for code in ('delivery-ciphertext-unavailable', 's3-readback-mismatch'):
            self.assertTrue(after[code]['detail'])

    def test_a_storage_test_does_not_clear_a_later_deferred_or_cancelled_upload_error(self):
        error = 's3-delivery-failed'
        runs = [run('kept', remote='failed', delivery_error=error)]
        upload = dict(request_id='upload', run_id='kept', action='deliver', created_at=1050, finished_at=1100, error=error)
        # A newer verification takes the progress line while the upload waits for another try.
        verify = dict(request_id='verify', run_id='kept', action='verify', status='pending', created_at=1110)
        def detail(tasks, passed_at):
            rows, _, _ = self.render(runs, 'kept', tasks, configuration={'installation': {
                'storage_test': {'state': 'passed', 'at': passed_at}}})
            return rows['kept']['detail'] or ''
        for status, tasks in [('deferred', [verify]), ('cancelled', [])]:
            with self.subTest(status=status):
                tasks = [*tasks, dict(upload, status=status)]
                self.assertIn('tab=settings#s3', detail(tasks, 1099))
                self.assertIn('tab=settings#s3', detail(tasks, 1100))
                self.assertNotIn('tab=settings#s3', detail(tasks, 1101))
        self.assertFalse(detail([dict(upload, status='cancelled', error=None)], 1099))

    def test_a_past_failure_does_not_rule_out_a_retry(self):
        for code in ('delivery-ciphertext-unavailable', 'legacy-plaintext-delivery-blocked'):
            runs = [run('kept', remote='failed', delivery_error=code)]
            task = dict(request_id='prior', run_id='kept', action='deliver', status='failed', error=code, created_at=1001)
            rows, _, page = self.render(runs, 'kept', [task])
            self.assertTrue(page['retryVisible'])
            self.assertIn('last upload', rows['kept']['detail'])
            self.assertNotIn('new backup', rows['kept']['detail'])
        self.assertFalse(self.render([run('delivered', remote='scope-changed')], 'delivered')[2]['retryVisible'])

    def steps(self, runs):
        """The backups the restore command names, and everything the steps say."""
        texts = self.render(runs, 'database')[2]['steps']['texts']
        words = shlex.split(next(text for text in texts if '--to ' in text).replace('\\\n', ''))
        return [word for word in words if word.endswith('.tar.gz') or word == '--database'], ' '.join(texts)

    def test_restore_steps_never_pair_a_database_with_files_from_before_an_update(self):
        def shop(before, later):
            return [run('later', created_at=1100.0, path='/srv/later.tar.gz', mode='full-quiesced', local=True, updates=later),
                    run('database', created_at=1000.0, path='/srv/database.tar.gz', updates='new'),
                    run('before', created_at=900.0, path='/srv/before.tar.gz', mode='full-quiesced', local=True, updates=before)]
        self.assertEqual(self.steps(shop('new', 'new'))[0], ['/srv/before.tar.gz', '--database', '/srv/database.tar.gz'])
        files, said = self.steps(shop('old', 'new'))
        self.assertEqual(files, ['/srv/later.tar.gz'])
        self.assertIn('at 1100', said)
        self.assertEqual(self.steps(shop('old', 'new')[1:])[0], ['/srv/before.tar.gz'])
        # A backup from before updates were recorded: the page says it can't tell, and the command checks.
        files, said = self.steps(shop(None, None))
        self.assertEqual(files, ['/srv/before.tar.gz', '--database', '/srv/database.tar.gz'])
        self.assertIn('can\'t tell', said)

    def unchecked_copies(self):
        backup = run('partial', mode='full-quiesced', path='/srv/partial.tar.gz', pending_migrations=True, local=False,
                     remote='delivered', download='retrieve')
        return [backup, dict(backup, run_id='other', pending_migrations=False),
                run('local', mode='full-quiesced', path='/srv/local.tar.gz', pending_migrations=True)]

    def test_unchecked_s3_warning_is_in_status_without_the_location_column(self):
        rows, _, page = self.render(self.unchecked_copies(), 'local', s3_unreachable=True)
        warning = rows['local']['status_label']
        self.assertIn(warning, page['status']['partial'])
        self.assertIn(rows['other']['status_label'], page['status']['partial'])
        self.assertNotIn(warning, page['status']['other'])

    def test_warning_search_includes_unchecked_s3_and_local_copies(self):
        runs = self.unchecked_copies()
        warning = self.render(runs, 'local')[0]['local']['status_label']
        for unchecked in (False, True):
            rows, _, _ = self.render(runs, 'local', s3_unreachable=unchecked, search=warning)
            self.assertEqual(set(rows), {'partial', 'local'})

    def test_unfinished_update_warns_and_is_not_recommended_for_a_matching_database(self):
        full = dict(mode='full-quiesced', updates='same')
        runs = [run('database', path='/srv/database.tar.gz', updates='same'),
                run('partial', created_at=900, path='/srv/partial.tar.gz', pending_migrations=True, **full),
                run('before', created_at=800, path='/srv/before.tar.gz', **full)]
        rows, _, page = self.render(runs, 'partial')
        self.assertEqual(rows['partial']['status_color'], 'warning')
        self.assertEqual(rows['before']['status_color'], 'success')
        steps = ' '.join(page['steps']['texts'])
        self.assertIn('/srv/partial.tar.gz', steps)
        self.assertNotIn('artisan up', steps)
        self.assertEqual(self.steps(runs)[0], ['/srv/before.tar.gz', '--database', '/srv/database.tar.gz'])

    def test_restore_steps_pair_a_database_with_the_full_backup_before_it_and_quote_both(self):
        database = "/srv/shop's $(printf unsafe)/database.tar.gz"
        full = dict(mode='full-quiesced', local=True)
        _, _, value = self.render([run('later', created_at=1100.0, path='/srv/later.tar.gz', **full),
                                   run('database', created_at=1000.0, path=database),
                                   run('before', created_at=900.0, path='/srv/before full.tar.gz', **full),
                                   run('oldest', created_at=800.0, path='/srv/oldest.tar.gz', **full)], 'database')
        command = next(text for text in value['steps']['texts'] if '--to ' in text)
        words = shlex.split(command.replace('\\\n', ''))
        self.assertEqual(words[words.index('--database') - 1:][:3], ['/srv/before full.tar.gz', '--database', database])


if __name__ == '__main__':
    unittest.main()
