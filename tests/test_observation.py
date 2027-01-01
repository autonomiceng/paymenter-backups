"""Staff hear of a dead scheduler or worker and of a missing archive or upload, and incident mail is never lost, even
when sending fails."""
import json
import os
import subprocess
import unittest
import unittest.mock

from paymenter_backups import config, observation, requests
from paymenter_backups.common import atomic_json, read_json
from private_fixture import PHP, ROOT, PrivateFixture, instant


@unittest.skipUnless(PHP, 'PHP CLI required for the cold settings subprocess')
class ObservationTests(PrivateFixture):
    def setUp(self):
        super().setUp()
        self.start = instant('2026-10-23T00:00:00+00:00')
        self.settings.update(database_schedule='hourly', full_schedule='daily', full_time='02:00')
        config.normalize(self.settings)
        requests._sync_schedule(self.state, self.settings, now=self.start)

    def check(self, at):
        atomic_json(self.state.root / 'scheduler.json', {'last_tick_at': at})
        return self.results(at)

    def results(self, at):
        return {item['key']: item for item in observation.check(self.state, self.envelope, now=at)['checks']}

    def test_dead_scheduler_and_worker_are_visible_without_running_tick(self):
        item = requests.create(self.state, arguments={'mode': 'database-online'})
        item.update(status='running', created_at=self.start, worker={'pid': 99999999})
        atomic_json(requests.path(self.state, item['request_id']), item)
        atomic_json(self.state.root / 'scheduler.json', {'last_tick_at': self.start})
        at = self.start + 4 * 3600
        self.assertEqual(self.results(at)['scheduler']['reason'], 'scheduler-stopped')
        # Healthy scheduler check-ins cannot conceal a worker that made no copy.
        self.assertIsNone(self.check(at)['scheduler']['reason'])
        self.assertEqual(self.results(at)['database:local']['reason'], 'backup-overdue')
        self.assertEqual(read_json(requests.path(self.state, item['request_id']))['status'], 'running')

    def test_missing_local_archive_does_not_count_as_fresh(self):
        archive, _ = self.backup('database', created_at=self.start + 3 * 3600)
        at = self.start + 3 * 3600 + 60
        self.assertIsNone(self.check(at)['database:local']['reason'])
        archive.unlink()
        self.assertEqual(self.check(at)['database:local']['reason'], 'backup-overdue')

    def test_backup_during_update_does_not_close_overdue_incidents(self):
        self.remote()
        at = self.start + 30 * 3600
        self.backup('before', 'full-quiesced', self.start, deliver=True)
        self.backup('during', 'full-quiesced', at - 90, deliver=True, pending=True)
        self.backup('database', 'database-online', at - 60, deliver=True, pending=True)
        checks = self.check(at)
        for place in ('local', 'offsite'):
            for kind, last in [('full', self.start), ('database', None)]:
                check = checks[kind + ':' + place]
                self.assertEqual((check['reason'], check['last_good_at']), ('backup-overdue', last))
        self.backup('after', 'full-quiesced', at, deliver=True)
        self.assertIsNone(self.check(at + 60)['full:offsite']['reason'])

    def test_a_stopped_cleanup_in_s3_leaves_only_the_copy_here_counted(self):
        self.remote()
        made = self.start + 3 * 3600
        self.backup('database', created_at=made, deliver=True)
        item = self.item('database')
        self.state.save(item | {'remote_delete_intent': {'at': made, 'manifest': item['manifest'], 'reason': 'retention'}})
        checks = self.check(made + 60)
        self.assertIsNone(checks['database:local']['reason'])
        self.assertEqual(checks['database:offsite']['reason'], 'backup-overdue')

    def test_an_upload_to_the_old_bucket_does_not_count_for_the_new_one(self):
        self.remote()
        self.backup('database', created_at=self.start + 3 * 3600, deliver=True)
        at = self.start + 3 * 3600 + 60
        self.assertIsNone(self.check(at)['database:offsite']['reason'])
        self.settings['s3_bucket'] = 'replacement'
        self.assertEqual(self.check(at)['database:offsite']['reason'], 'backup-overdue')


@unittest.skipUnless(PHP, 'PHP CLI required for the incident command subprocess')
class IncidentMailTests(PrivateFixture):
    def invoke(self, checks, fail=False, disabled=False):
        state = self.base / 'observation.json'
        atomic_json(state, {'installation_uuid': self.state.uuid, 'checks': checks})
        result = subprocess.run([PHP, '-d', 'extension=posix', '-d', 'display_errors=stderr', str(ROOT / 'tests/integration/incident_mail.php'), str(self.state.root),
            str(state), str(self.base / 'outbox.json'), 'fail' if fail else 'ok', 'disabled' if disabled else 'enabled'],
            capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_mail_is_synchronous_to_system_staff_address_and_not_lost_when_disabled(self):
        checks = [{'key': 'scheduler', 'reason': 'scheduler-stopped'}]
        self.assertEqual(self.invoke(checks, disabled=True)['status'], 1)
        result = self.invoke(checks)
        self.assertEqual(result['status'], 0)
        self.assertEqual(result['sent'], 1)
        mail = read_json(self.base / 'outbox.json')[0]
        self.assertEqual(mail['to'], 'staff@example.invalid')
        self.assertIn('cron job', mail['body'])
        self.assertIn('https://shop.example.invalid/admin/backups', mail['body'])
        self.assertNotIn('fake-canary', mail['body'])

    def test_failed_transport_leaves_the_incident_pending_for_the_next_run(self):
        checks = [{'key': 'database:local', 'reason': 'backup-failed'}]
        self.assertEqual(self.invoke(checks, fail=True)['status'], 1)
        self.assertIsNone(read_json(self.state.root / 'incidents.json')['active']['database:local']['sent_at'])
        self.assertEqual(self.invoke(checks)['sent'], 1)

    def test_an_incident_names_its_latest_reason(self):
        late, failed = ({'key': 'full:offsite', 'reason': reason} for reason in ('backup-overdue', 'backup-failed'))
        self.assertEqual(self.invoke([late], fail=True)['status'], 1)
        result = self.invoke([failed])
        self.assertIn('No good full backup has reached S3', read_json(self.base / 'outbox.json')[0]['body'])
        self.assertEqual([row['code'] for row in result['needs']], ['backup-failed'])
        again = self.invoke([late])
        self.assertEqual([row['code'] for row in again['needs']], ['backup-overdue'])
        self.assertEqual(again['sent'], 1)  # Still the first one.

    def test_other_extensions_read_open_incidents_until_they_end(self):
        late = {'key': 'full:offsite', 'reason': 'backup-overdue'}
        first = self.invoke([late, {'key': 'observer', 'reason': 'observer-unavailable'}])
        self.assertEqual(first['before'], [])
        self.assertEqual([(row['code'], row['kind'], row['place']) for row in first['needs']], [('backup-overdue', 'full', 'offsite')])
        self.assertEqual(self.invoke([{**late, 'reason': None}])['needs'], [])

    def test_a_health_check_that_stopped_is_itself_the_problem(self):
        self.invoke([{'key': 'database:local', 'reason': 'backup-failed'}])
        path = self.state.root / 'incidents.json'
        ledger = read_json(path)
        ledger['checked_at'] -= 3600
        atomic_json(path, ledger)
        self.assertEqual([row['code'] for row in self.invoke([])['before']], ['observer-stopped'])

    def test_a_data_folder_that_is_gone_is_told_once_backups_was_set_up(self):
        self.invoke([])
        away = self.state.root.with_name('away')
        self.state.root.rename(away)
        try:
            self.assertEqual([row['code'] for row in self.invoke([])['before']], ['observer-unavailable'])
            with unittest.mock.patch.dict(os.environ, NEVER_SET_UP='1'):
                self.assertEqual(self.invoke([])['before'], [])
        finally:
            away.rename(self.state.root)

    def test_an_unreadable_ledger_is_told_and_silences_nothing(self):
        failed = [{'key': 'database:local', 'reason': 'backup-failed'}]
        self.invoke(failed)
        path = self.state.root / 'incidents.json'
        good = read_json(path)
        incident = good['active']['database:local']
        def ledger(**changes):
            return lambda: atomic_json(path, {**good, **changes})
        for damage in (lambda: path.chmod(0o644), lambda: path.write_text('{'), lambda: atomic_json(path, []),
                       ledger(schema_version=2), ledger(installation_uuid='another'), ledger(checked_at=None), ledger(active='none'),
                       ledger(active=[incident]), ledger(active={'database:local': 'backup-failed'}),
                       ledger(active={'database:local': {**incident, 'reason': None}}),
                       ledger(active={'database:local': {**incident, 'opened_at': 'today'}})):
            damage()
            result = self.invoke([*failed, {'key': 'scheduler', 'reason': 'scheduler-stopped'}])
            self.assertEqual([row['code'] for row in result['before']], ['observer-unavailable'])
            self.assertEqual(result['status'], 0)
            self.assertIn('scheduler-stopped', [row['code'] for row in result['needs']])

    def test_one_failed_check_waits_for_the_next_unless_an_incident_was_lost(self):
        first = self.invoke('blind')
        self.assertEqual((first['sent'], first['needs']), (0, []))
        (self.state.root / 'incidents.json').write_text('{')
        lost = self.invoke('blind')
        self.assertEqual((lost['sent'], [row['code'] for row in lost['needs']]), (1, ['observer-unavailable']))

    def test_one_unreadable_incident_does_not_lose_the_others(self):
        self.invoke([{'key': 'database:local', 'reason': 'backup-failed'}, {'key': 'scheduler', 'reason': 'scheduler-stopped'}])
        path = self.state.root / 'incidents.json'
        ledger = read_json(path)
        kept = ledger['active']['database:local']
        ledger['active']['scheduler']['opened_at'] = 'today'
        atomic_json(path, ledger)
        # The check can't read the backups either, so it can't find the lost one again. Staff hear that until it can.
        for _ in range(2):
            result = self.invoke('blind')
            for rows in (result['before'], result['needs']):
                self.assertEqual(sorted(row['code'] for row in rows), ['backup-failed', 'observer-unavailable'])
            self.assertEqual(result['sent'], 3)
            self.assertEqual(read_json(path)['active']['database:local'], kept)
        self.assertEqual([row['code'] for row in self.invoke([{'key': 'database:local', 'reason': 'backup-failed'}])['needs']], ['backup-failed'])
        self.assertEqual(read_json(path)['active'], {'database:local': kept})

    def test_a_folder_in_place_of_the_ledger_is_told_until_someone_removes_it(self):
        path = self.state.root / 'incidents.json'
        path.mkdir()
        for _ in range(2):
            result = self.invoke([])
            self.assertEqual(([row['code'] for row in result['before']], result['status']), (['observer-unavailable'], 1))
        path.rmdir()
        self.assertEqual(self.invoke([])['needs'], [])
