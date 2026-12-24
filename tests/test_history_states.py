"""Running, failed, upload-failed and waiting backups read right in the list and in Details."""
import html
import json
import os
import pathlib
import shlex
import shutil
import subprocess
import sys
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


@unittest.skipUnless(PHP, 'PHP CLI required')
class HistoryStates(unittest.TestCase):
    def output(self, runs, requests=(), details=None, uploads=True, settings=None, search=None, direction=None, **more):
        # Each run says what the engine says about its S3 copy.
        runs = [dict(item, **s3_copy(item['remote'])) for item in runs]
        overview = dict(runs=runs, requests=list(requests), uploads=uploads, settings=settings or {}, **more)
        result = subprocess.run([PHP, str(ROOT / 'tests/fixtures/history-table.php'), str(ROOT)],
                                input=json.dumps(dict(overview=overview, details=details, search=search, direction=direction)),
                                text=True, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def render(self, runs, requests=(), details=None, uploads=True, settings=None):
        value = self.output(runs, requests, details, uploads, settings)
        rows = {row['__key']: row for row in value['page']['items']}
        return rows, dict(zip(rows, value['classes'])), value.get('details')

    def test_phone_rows_keep_type_size_and_location(self):
        # Staff tables scroll inside their card on phones, so a full and a database backup stay told apart.
        output = self.output([run('one')])
        columns = {column['name']: column['from'] for column in output['columns']}
        self.assertEqual({name: columns[name] for name in ('type', 'size_label', 'location')},
                         {'type': None, 'size_label': None, 'location': None})
        self.assertFalse(output['stacked'], 'phones must scroll the staff history table, not stack its rows')

    def test_running_backup_gets_its_note_and_row_edge(self):
        rows, classes, _ = self.render([run('busy', status='running', finished_at=None, local=False, size=None)])
        self.assertEqual(rows['busy']['status_label'], 'Running')
        self.assertEqual(rows['busy']['detail'], 'Copying the database. The site stays online.')
        self.assertEqual(classes['busy'], 'backups-row-running')

    def test_upload_failed_says_where_it_is_and_what_to_do(self):
        rows, classes, details = self.render([run('kept', remote='failed', delivery_error='s3-delivery-failed')], details='kept')
        self.assertEqual((rows['kept']['status_label'], rows['kept']['status_color']), ('Upload failed', 'warning'))
        self.assertEqual(rows['kept']['detail'], 'Kept on this server. Check the S3 keys in '
                         '<a class="underline" href="/admin/backups?tab=settings#s3">Settings</a>, then retry.')
        self.assertIsNone(classes['kept'])
        self.assertEqual(details['sections']['Location']['S3'][0], 'Upload failed')

    def test_s3_copy_shows_why_its_last_check_failed(self):
        away = run('away', local=False, download=None, status='damaged', remote='damaged', remote_checked_at=1.0,
                   remote_error='remote-archive-checksum-mismatch')
        rows, _, details = self.render([away], details='away')
        self.assertTrue(rows['away']['detail'])
        self.assertEqual(details['sections']['What went wrong']['Error code'][0], 'remote-archive-checksum-mismatch')
        # An outage or a missing key says nothing about the copy, so it is unchecked, never unusable.
        for code in ('remote-check-failed', 'archive-key-unavailable', 'archive-encryption-tool-missing'):
            rows, _, _ = self.render([dict(away, status='ready', remote='unknown', remote_error=code)])
            self.assertEqual(rows['away']['status_color'], 'warning')
            self.assertTrue(rows['away']['detail'])

    def test_a_missing_s3_copy_shows_where_a_phone_shows_it(self):
        def row(**changes):
            return self.render([run('away', remote='missing', remote_error='remote-copy-missing', **changes)])[0]['away']
        here = self.render([run('away')], uploads=False)[0]['away']
        self.assertIsNone(here['detail'])
        # Status and Note are what a phone shows. Location only says where the copies are.
        both = row()
        self.assertTrue(both['detail'])
        self.assertEqual((both['status_label'], both['location']), (here['status_label'], here['location']))
        gone = row(local=False, download=None, status='damaged')
        nowhere = self.render([run('away', local=False, download=None, status='damaged', verification_error=None)])[0]['away']
        self.assertEqual((gone['status_color'], gone['detail'], gone['location']), ('warning', None, nowhere['location']))

    def test_newest_failed_task_shows_on_the_backup_it_was_for(self):
        def task(action, status, at, error=None):
            return dict(request_id=action + str(at), action=action, status=status, error=error, created_at=at, run_id='away', scheduled=False, result_run_id=None)
        def shown(item, *tasks):
            rows, _, details = self.render([item], requests=tasks, details='away')
            failed = rows['away']['failed_task']
            code = details['sections'].get('What went wrong', {}).get('Error code', [None])[0]
            # Details gives a failed task's reason once, below the title.
            self.assertEqual(failed is None, rows['away']['detail'] in details['line'])
            return failed and (failed['action'], failed['error']), code, rows['away']['detail']
        away = run('away', local=False, download='retrieve', remote='delivered', remote_checked_at=1.0)
        full = task('retrieve', 'failed', 5.0, 'local-byte-budget-exceeded')
        quiet, noted = shown(away), shown(away, full)
        self.assertEqual(quiet[:2], (None, None))
        self.assertEqual(noted[:2], (('retrieve', full['error']), full['error']))
        self.assertIn('/admin/backups?tab=settings#storage', noted[2])
        # A cancelled retry proves nothing, an older failure stays older, and a later success ends it.
        self.assertEqual(shown(away, full, task('retrieve', 'cancelled', 6.0)), noted)
        self.assertEqual(shown(away, full, task('delete', 'failed', 4.0, 'delete-last-backup')), noted)
        self.assertEqual(shown(away, full, task('verify', 'complete', 6.0)), quiet)
        # The row already gives the reason a check or an upload failed.
        bad = dict(away, status='damaged', download=None, remote='damaged', remote_error='remote-archive-checksum-mismatch')
        self.assertEqual(shown(bad, task('verify', 'failed', 5.0, bad['remote_error'])), shown(bad))
        self.assertEqual(shown(bad, task('verify', 'failed', 5.0, 'archive-key-unavailable'))[0], ('verify', 'archive-key-unavailable'))
        kept = run('away', remote='failed', delivery_error='s3-delivery-failed')
        self.assertEqual(shown(kept, task('deliver', 'failed', 5.0, 's3-delivery-failed')), shown(kept))

    def test_a_failed_deletion_keeps_its_reason_without_its_task(self):
        half = run('away', local=False, download='retrieve', remote='delivered', remote_checked_at=1.0, status='delete-interrupted')
        rows, _, details = self.render([dict(half, delete_error='delete-remote-delete-failed')], details='away')
        self.assertEqual(details['sections']['What went wrong']['Error code'][0], 'delete-remote-delete-failed')
        self.assertTrue(rows['away']['detail'])
        # Details says it once, below the title.
        self.assertEqual(details['line'].strip(), '[' + rows['away']['status_label'] + ']')
        # A stopped worker leaves no reason, so the title still says what to do.
        rows, _, details = self.render([half], details='away')
        self.assertNotIn('What went wrong', details['sections'])
        self.assertIn(rows['away']['detail'], details['line'])

    def test_a_search_finds_what_cleanup_skipped(self):
        found = self.output([run('kept'), run('skipped')], skipped=['skipped'], search='cleanup skipped')
        self.assertEqual([row['__key'] for row in found['page']['items']], ['skipped'])

    def test_an_unreadable_record_is_a_row_that_names_it(self):
        records = [dict(family='runs', id='broken', code='private-state-permissions'), dict(family='requests', id='task', code='state-unreadable')]
        output = self.output([run('good')], unreadable=records, setup=['private-state-permissions'])
        items = output['page']['items']
        self.assertEqual(output['phone'], [True] * 3)
        rows = {row['__key']: row for row in items}
        self.assertEqual(items[2]['__key'], 'good', 'what stops new backups comes first')
        ascending = self.output([run('good')], unreadable=records, direction='asc')['page']['items']
        self.assertEqual(ascending[2]['__key'], 'good', 'in either order')
        self.assertEqual([rows[key]['status_url'] for key in ('broken', 'task')], ['#setup', None], 'only a reason that Setup shows links there')
        for record in records:
            row = rows[record['id']]
            self.assertEqual(row['kind'], 'history-error')
            self.assertIn(record['id'], row['detail'])

    def test_too_little_disk_space_links_to_its_own_setting(self):
        failed = dict(request_id='r', action='retrieve', status='failed', error='disk-reserve-exceeded', created_at=5.0, run_id='away', result_run_id=None)
        refused = dict(failed, request_id='q', action='run', run_id=None, mode='database-online', scheduled=False)
        rows = self.render([run('away', local=False, download='retrieve', remote='delivered')], requests=[failed, refused])[0]
        for key in ('away', 'request-q'):
            self.assertIn('href="/admin/backups?tab=settings#settingsForm.minimum_free_bytes"', rows[key]['detail'])

    def test_upload_is_offered_only_where_it_can_repair_the_copy(self):
        runs = [run(remote + '-' + format, remote=remote, remote_format=format) for remote in ('missing', 'damaged')
                for format in ('plaintext-v1', 'openpgp-symmetric-aes256-seipd-v1')] + [run('never', remote='none', remote_format=None)]
        self.assertEqual(sorted(self.output(runs)['uploads']), ['damaged-plaintext-v1', 'missing-plaintext-v1', 'never'])

    def test_failed_backup_details_lead_with_reason_and_next_step(self):
        failed = run('broken', status='failed', download='none', local=False, size=None, verified_at=None,
                     error='database-inventory-failed', finished_at=1012.0)
        _, _, details = self.render([failed], details='broken')
        wrong = details['sections']['What went wrong']
        self.assertEqual(wrong['Reason'][0], "The database couldn't be inspected.")
        self.assertEqual(wrong['Next step'][0], "Check the database user's permissions.")
        self.assertEqual(wrong['Error code'], ['database-inventory-failed', ['For support and the command line.']])
        self.assertEqual(details['sections']['Backup']['Stopped'][0], 'at 1012')
        self.assertIn('Stopped after 12 seconds.', details['line'])
        self.assertNotIn('Restore', details['sections'])

    def test_finished_backup_shows_how_long_it_took_and_how_to_restore(self):
        _, _, details = self.render([run('good')], details='good')
        self.assertEqual(details['sections']['Backup']['Finished'], ['at 1041', ['Took 41 seconds']])
        self.assertNotIn('What went wrong', details['sections'])
        restore = ' '.join(text for text, _ in details['sections']['Restore'].values())
        self.assertIn('paymenter_backups export good --output /new/folder', restore)

    def test_restore_command_quotes_the_journal_run_id(self):
        run_id = "backup id; $(printf unsafe)'"
        _, _, details = self.render([run(run_id)], details=run_id)
        restore = ' '.join(text for text, _ in details['sections']['Restore'].values())
        command = html.unescape(restore.split('paymenter_backups export ', 1)[1]).removesuffix('Copy')
        self.assertEqual(shlex.split(command), [run_id, '--output', '/new/folder'])

    def test_backup_from_an_earlier_version_says_not_recorded(self):
        _, _, details = self.render([run('old', finished_at=None)], details='old')
        self.assertEqual(details['sections']['Backup']['Finished'], ['Not recorded', []])

    def test_keep_says_what_cleanup_does_in_each_place(self):
        s3_only = run('away', local=False, remote='present', remote_checked_at=None)
        _, _, details = self.render([s3_only], details='away', settings=dict(s3_retention_policy_database='keep-all'))
        self.assertEqual(list(details['sections']['Keep']), ['S3'])
        self.assertEqual(details['sections']['Keep']['S3'][0], 'Kept. Cleanup never deletes it')
        both = run('both', remote='present', remote_checked_at=None)
        _, _, details = self.render([both], details='both', settings=dict(s3_retention_policy_database='age', s3_retention_days_database=90))
        keep = details['sections']['Keep']
        self.assertEqual(keep['This server'][0], 'Deleted after 24 newer database backups')
        self.assertEqual(keep['S3'][0], 'Deleted 90 days after it was made')
        _, _, details = self.render([s3_only], details='away', settings=dict(automatic_retention=False, s3_retention_policy_database='keep-all'))
        keep = details['sections']['Keep']
        self.assertEqual(list(keep), ['Cleanup', 'S3'])
        self.assertEqual(keep['Cleanup'][0], 'Automatic cleanup is off')
        self.assertEqual(keep['S3'][0], 'Kept. Cleanup never deletes it')

    def test_a_copy_that_waits_for_s3_is_not_promised_a_cleanup(self):
        def kept(**changes):
            return self.render([run('copy', **changes)], details='copy')[2]['sections']['Keep']['This server'][0]
        self.assertNotEqual(kept(awaits_upload=True), kept(awaits_upload=False))

    def test_details_name_the_missing_recovery_key(self):
        away = run('away', local=False, download=None, remote='archive-key-unavailable', remote_error='archive-key-unavailable',
                   remote_format='openpgp-symmetric-aes256-seipd-v1', key_short='aaaaaaaaaaaaaaaa')
        _, _, details = self.render([away], details='away')
        self.assertIn('aaaaaaaaaaaaaaaa', details['sections']['Location']['S3'][0])

    def test_waiting_request_names_the_reason(self):
        waiting = dict(request_id='r1', action='run', status='deferred', error='job-lock-busy', created_at=2000.0,
                       mode='database-online', scheduled=True, result_run_id=None)
        rows, _, _ = self.render([], requests=[waiting])
        row = rows['request-r1']
        self.assertEqual((row['status_label'], row['origin']), ('Waiting', 'Schedule'))
        self.assertEqual(row['detail'], 'A Paymenter cron job was still running. Tries again next minute.')

    def test_core_lane_without_native_environment_skips_instead_of_crashing(self):
        program = """
import json
import sys
import unittest

suite = unittest.defaultTestLoader.loadTestsFromNames(sys.argv[1:])
expected = suite.countTestCases()
result = unittest.TextTestRunner(verbosity=2).run(suite)
print(json.dumps({'expected': expected, 'run': result.testsRun,
                  'skipped': [reason for _, reason in result.skipped]}))
sys.exit(not result.wasSuccessful())
"""
        for missing in (('PHP_BINARY',), ('PAYMENTER_TEST_APP',),
                        ('PHP_BINARY', 'PAYMENTER_TEST_APP')):
            with self.subTest(missing=missing):
                environment = dict(os.environ, PHP_BINARY='/fixture/php',
                                   PAYMENTER_TEST_APP='/fixture/app', PYTHONPATH=str(ROOT / 'src'))
                for key in missing:
                    environment.pop(key)
                result = subprocess.run(
                    [sys.executable, '-c', program,
                     'test_panel_create_actions.CreateActions.test_cancel_precedes_create_and_blocked_dialog_has_only_close',
                     'test_panel_poll_times.PollTimes.test_staff_times_survive_repeated_poll_morphs_and_changed_instants',
                     'test_panel_click_review.ClickReview', 'test_panel_command_copy.CommandCopy'],
                    cwd=ROOT / 'tests', env=environment, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                summary = json.loads(result.stdout)
                self.assertGreater(summary['expected'], 0)
                self.assertEqual(summary['run'], summary['expected'])
                self.assertEqual(summary['skipped'],
                                 ['PHP_BINARY and PAYMENTER_TEST_APP required'] * summary['expected'])


if __name__ == '__main__':
    unittest.main()
