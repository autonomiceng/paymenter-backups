"""An upload-failed backup says where its copy is, and the restore command quotes its run id."""
import html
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

    def test_upload_failed_says_where_it_is_and_what_to_do(self):
        rows, classes, details = self.render([run('kept', remote='failed', delivery_error='s3-delivery-failed')], details='kept')
        self.assertEqual((rows['kept']['status_label'], rows['kept']['status_color']), ('Upload failed', 'warning'))
        self.assertEqual(rows['kept']['detail'], 'Kept on this server. Check the S3 keys in '
                         '<a class="underline" href="/admin/backups?tab=settings#s3">Settings</a>, then retry.')
        self.assertIsNone(classes['kept'])
        self.assertEqual(details['sections']['Location']['S3'][0], 'Upload failed')

    def test_restore_command_quotes_the_journal_run_id(self):
        run_id = "backup id; $(printf unsafe)'"
        _, _, details = self.render([run(run_id)], details=run_id)
        restore = ' '.join(text for text, _ in details['sections']['Restore'].values())
        command = html.unescape(restore.split('paymenter_backups export ', 1)[1]).removesuffix('Copy')
        self.assertEqual(shlex.split(command), [run_id, '--output', '/new/folder'])


if __name__ == '__main__':
    unittest.main()
