"""Setting a damaged record aside keeps its bytes, never touches a readable record or one a task may still write, and
starts nothing twice. An upload whose backup record is gone ends without a false alert."""
import json
import os
import pathlib
import signal
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from paymenter_backups import history, observation, requests
from paymenter_backups.common import BackupError, atomic_json, read_json
from paymenter_backups.presentation import overview
from private_fixture import ROOT, PrivateFixture, instant


class SetAsideTests(PrivateFixture):
    def file(self, record):
        return self.state.root / (record + ('/journal.json' if record.startswith('runs/') else '.json'))

    def damage(self, record):
        path = self.file(record)
        path.write_bytes(path.read_bytes()[:40])
        return path.read_bytes()

    def task(self, action, **arguments):
        return requests.create(self.state, action, arguments)['request_id']

    def work(self, task):
        item = read_json(self.file('requests/' + task))
        atomic_json(self.file('requests/' + task), dict(item, status='launching'))
        return requests.worker(self.state, self.envelope, task)

    def refused(self, record, code):
        before = {path: path.read_bytes() for path in self.state.root.rglob('*.json') if path.is_file()}
        with self.assertRaises(BackupError) as caught:
            history.set_aside(self.state, record, wait=0)
        self.assertEqual(caught.exception.code, code)
        self.assertTrue(caught.exception.detail['next'])
        self.assertEqual({path: path.read_bytes() for path in self.state.root.rglob('*.json') if path.is_file()}, before)

    def test_a_damaged_record_is_kept_and_everything_runs_again(self):
        self.backup('good', created_at=2)
        self.backup('bad', created_at=1)
        for record in ('runs/bad', 'requests/' + self.task('verify', run_id='good')):
            data = self.damage(record)
            with self.assertRaisesRegex(BackupError, 'state-unreadable'):
                self.tick(time.time())
            result = history.set_aside(self.state, record)
            kept = pathlib.Path(result['set_aside'])
            self.assertEqual((kept.read_bytes(), kept.stat().st_mode & 0o777), (data, 0o600))
            self.assertTrue(kept.is_relative_to(self.state.root))
            self.assertTrue(result['next'])
            self.assertFalse(self.file(record).exists())
            self.tick(time.time())
        # Neither backup's own files are touched, and cleanup knows only the one it can read.
        self.assertEqual(len(list((self.state.root / 'backups').iterdir())), 4)
        self.assertEqual([run['run_id'] for run in overview(self.state)['runs']], ['good'])

    def test_only_damaged_content_is_moved(self):
        self.backup('good')
        record = 'requests/' + self.task('verify', run_id='good')
        self.refused('runs/good', 'record-readable')
        self.refused(record, 'record-readable')
        for name in ('runs/none', 'requests/none', 'runs/', 'runs', 'other/good', 'runs/../good', 'requests/../installation', '/etc/passwd'):
            self.refused(name, 'record-not-found')
        self.damage(record)
        # The disk failed to answer. The content may be fine.
        with patch.object(pathlib.Path, 'read_bytes', side_effect=OSError(5, 'fixture')), self.assertRaises(BackupError) as caught:
            history.set_aside(self.state, record, wait=0)
        self.assertEqual(caught.exception.code, 'record-read-failed')
        self.file(record).chmod(0o644)
        self.refused(record, 'private-state-permissions')

    def test_a_record_of_another_task_or_with_a_strange_name_is_moved(self):
        record = 'requests/' + self.task('retention')
        for name in ('requests/copy', 'requests/a copy (1)', 'requests/' + '\u754c' * 80):
            self.file(name).write_bytes(self.file(record).read_bytes())
            self.file(name).chmod(0o600)
            self.assertIn(name, [item['family'] + '/' + item['id'] for item in overview(self.state)['unreadable']])
            history.set_aside(self.state, name)
        self.assertEqual(overview(self.state)['unreadable'], [])

    def test_a_record_that_only_a_lenient_reader_accepts_is_moved(self):
        record = 'requests/' + self.task('retention')
        data = b'\xef\xbb\xbf' + self.file(record).read_bytes()
        self.file(record).write_bytes(data)
        with self.assertRaisesRegex(BackupError, 'state-unreadable'):
            self.tick(time.time())
        self.assertEqual(pathlib.Path(history.set_aside(self.state, record)['set_aside']).read_bytes(), data)

    def test_a_failed_flush_of_the_new_folder_leaves_the_record_in_place(self):
        self.backup('bad')
        damaged = self.damage('runs/bad')

        def fail_root_sync(fd):
            if os.path.samestat(os.fstat(fd), self.state.root.stat()):
                self.assertTrue((self.state.root / 'set-aside').is_dir())
                raise OSError('disk error')

        with patch.object(os, 'fsync', fail_root_sync), self.assertRaises(OSError):
            history.set_aside(self.state, 'runs/bad')
        self.assertEqual(self.file('runs/bad').read_bytes(), damaged)

    def test_a_running_task_or_command_refuses_it(self):
        self.backup('good')
        self.backup('bad')
        self.damage('runs/bad')
        with self.state.lock():
            self.refused('runs/bad', 'busy')
        with self.state.lock('requests.lock'):
            self.refused('runs/bad', 'busy')
        # Between two steps a worker holds neither of those.
        task, execute = self.task('verify', run_id='good'), requests.execute_request
        def between(*args):
            self.damage('requests/' + task)
            self.refused('requests/' + task, 'busy')
            self.refused('runs/bad', 'busy')
            return execute(*args)
        with patch.object(requests, 'execute_request', between):
            self.work(task)
        # The worker wrote its record again, so there is nothing to set aside.
        self.assertEqual(read_json(self.file('requests/' + task))['status'], 'complete')
        self.refused('requests/' + task, 'record-readable')

    def test_a_killed_worker_leaves_no_lock_even_while_its_child_lives(self):
        self.backup('good')
        task = self.task('verify', run_id='good')
        atomic_json(self.file('requests/' + task), dict(read_json(self.file('requests/' + task)), status='launching'))
        worker = subprocess.Popen([sys.executable, '-c', """
import subprocess, sys, time
from paymenter_backups import requests
from paymenter_backups.common import State
def step(*args):
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], stdout=subprocess.DEVNULL)
    print(child.pid, flush=True)
    time.sleep(60)
requests.execute_request = step
requests.worker(State(sys.argv[1], sys.argv[2]), {}, sys.argv[3])
""", str(self.app), str(self.state.root), task], env=dict(os.environ, PYTHONPATH=str(ROOT / 'src')), stdout=subprocess.PIPE, text=True)
        child = None
        try:
            child = int(worker.stdout.readline())
            self.assertEqual(read_json(self.file('requests/' + task))['status'], 'running')
            self.damage('requests/' + task)
            self.refused('requests/' + task, 'busy')
            worker.kill()
            worker.wait()
            os.kill(child, 0)  # Still there.
            history.set_aside(self.state, 'requests/' + task, wait=0)
            # The next task's worker starts and finishes.
            self.assertEqual(self.work(self.task('verify', run_id='good'))['status'], 'complete')
        finally:
            worker.kill()
            worker.wait()
            worker.stdout.close()
            if child:
                os.kill(child, signal.SIGKILL)

    def test_a_site_in_maintenance_mode_refuses_it(self):
        self.backup('bad')
        self.damage('runs/bad')
        marker = self.app / 'storage/framework/down'
        marker.parent.mkdir(parents=True)
        marker.write_text('{}')
        self.refused('runs/bad', 'maintenance-active')

    def test_a_scheduled_backup_that_was_made_is_not_made_again(self):
        at = instant('2026-10-23T02:05:00+00:00')
        self.settings.update(database_schedule='daily', database_time='02:00')
        requests._sync_schedule(self.state, self.settings, at - 600)
        self.tick(at)
        task, = requests.list_requests(self.state)
        self.backup('made', created_at=at)
        self.state.save(dict(self.item('made'), request_id=task['request_id']))
        self.damage('requests/' + task['request_id'])
        history.set_aside(self.state, 'requests/' + task['request_id'])
        self.assertEqual(self.tick(at + 60)['launched'], [])
        again, = requests.list_requests(self.state)
        self.assertEqual((again['status'], again['result']['run_id']), ('complete', 'made'))

    def test_an_upload_ends_when_its_backup_record_is_gone_and_only_then(self):
        self.remote()
        self.settings.update(database_schedule='daily', full_schedule='daily')
        self.backup('kept', created_at=time.time() - 60, deliver=True)
        self.backup('full', mode='full-quiesced', created_at=time.time() - 60, deliver=True)
        self.backup('bad', created_at=time.time() - 30, deliver=True)
        requests._sync_schedule(self.state, self.settings, time.time() - 120)
        atomic_json(self.state.root / 'scheduler.json', {'last_tick_at': time.time()})
        copies = dict(self.store.objects)
        def alerts():
            return {item['key']: item['reason'] for item in observation.check(self.state, self.envelope)['checks']}
        before = alerts()
        self.assertEqual(set(before.values()), {None})
        task = self.task('deliver', run_id='bad')
        data = self.damage('runs/bad')
        self.assertEqual((self.work(task)['status'], read_json(self.file('requests/' + task))['error']), ('deferred', 'state-unreadable'))
        history.set_aside(self.state, 'runs/bad')
        self.assertEqual(self.work(task)['status'], 'failed')
        self.assertNotIn(task, self.tick(time.time() + 86400)['launched'])
        self.assertEqual(alerts(), before)
        # What is in S3 stays, and both the task and the record set aside still name the backup.
        self.assertEqual(dict(self.store.objects), copies)
        ended = read_json(self.file('requests/' + task))
        self.assertEqual((ended['error'], ended['arguments']['run_id']), ('run-not-found', 'bad'))
        kept, = (self.state.root / 'set-aside').iterdir()
        self.assertIn('bad', kept.name)
        self.assertEqual(kept.read_bytes(), data)

    def test_the_command_needs_no_php_or_database_and_says_what_is_next(self):
        self.backup('bad')
        self.damage('runs/bad')
        def run():
            return subprocess.run([sys.executable, '-c', 'import sys; from paymenter_backups.cli import main; sys.exit(main())',
                '--app', str(self.app), '--private-root', str(self.state.root), '--php', '/nonexistent', 'set-aside', 'runs/bad'],
                env=dict(os.environ, PYTHONPATH=str(ROOT / 'src')), capture_output=True, text=True)
        done, again = run(), run()
        self.assertEqual((done.returncode, again.returncode), (0, 1), done.stderr)
        self.assertTrue(json.loads(done.stdout)['next'])
        self.assertEqual(json.loads(again.stderr)['error'], 'record-not-found')
        self.assertTrue(json.loads(again.stderr)['detail']['next'])


if __name__ == '__main__':
    unittest.main()
