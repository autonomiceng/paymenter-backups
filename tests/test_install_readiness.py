"""The cron indicator turns green only on scheduled check-ins, a stale check-in or unsent incident mail fails the health
check, an unready schedule is refused before anything is saved and one can always be turned off,
a storage test counts only while its last run passed with the current S3 keys, a full backup refuses a store it cannot
prove durable and tools are found only in the system folders, never through the
caller's PATH."""
import copy
import json
import os
import pathlib
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from paymenter_backups import cli, commissioning, discovery, engine, tools
from paymenter_backups.common import BackupError, atomic_json
from paymenter_backups.readiness import stores

from capture_fixture import fixed_reply
from private_fixture import PHP, ROOT, PrivateFixture


def tool_reports(*args, **kwargs):
    return {name: {'configured': '', 'resolved': sys.executable, 'ok': True, 'code': None} for name in tools.CANDIDATES}


class InstallReadinessTests(PrivateFixture):
    def setUp(self):
        super().setUp()
        self.now = time.time()
        self.envelope['tool_checks'] = {
            name: {'ok': True, 'resolved': path, 'configured': '', 'code': None}
            for name, path in self.envelope['tools'].items() if name in ('python', 'php', 'dump', 'mysql', 'tar', 'gzip')}
        scheduler = '* * * * * ' + self.envelope['tools']['php'] + ' ' + str(self.app / 'artisan') + ' schedule:run'
        self.envelope['tools']['crontab'] = fixed_reply(self.base / 'crontab', scheduler)
        atomic_json(self.state.root / 'discovery.json', discovery.discover(self.state, self.envelope, now=self.now))
        atomic_json(self.state.root / 'scheduler.json', {'last_tick_at': self.now, 'scheduled_tick_at': self.now})
        atomic_json(self.state.root / 'incidents.json', {'schema_version': 1,
            'installation_uuid': self.state.uuid, 'checked_at': self.now, 'active': {}})

    def check(self, prepare=True):
        return commissioning.check(self.state, self.envelope, prepare=prepare, now=self.now)

    def tick(self, *extra):
        with patch('paymenter_backups.cli.load', return_value=self.envelope):
            cli.dispatch(cli.parser().parse_args(['--app', str(self.app), '--private-root', str(self.state.root),
                                                  'tick', '--execute', *extra]))
        self.now = time.time()

    @unittest.skipUnless(os.environ.get('PHP_BINARY') and os.environ.get('PAYMENTER_TEST_APP'),
                         'PHP_BINARY and PAYMENTER_TEST_APP required')
    def test_only_scheduled_check_ins_turn_the_cron_job_indicator_green(self):
        import test_panel_click_review as panel
        from paymenter_backups.presentation import scheduler

        def cron_color():
            return panel.ClickReview.page(self, 'cron', overview={'scheduler': scheduler(self.state)})

        (self.state.root / 'scheduler.json').unlink()
        self.tick()
        self.assertEqual(cron_color(), 'warning')
        self.tick('--scheduled')
        self.tick()
        self.assertEqual(cron_color(), 'success')

    @unittest.skipUnless(os.environ.get('PHP_BINARY') and os.environ.get('PAYMENTER_TEST_APP'),
                         'PHP_BINARY and PAYMENTER_TEST_APP required')
    def test_a_damaged_task_alone_is_named_on_the_page_and_stops_backups(self):
        import test_panel_click_review as panel
        from paymenter_backups.presentation import overview
        from paymenter_backups.requests import create

        def named():
            found = overview(self.state, self.envelope)
            items = panel.ClickReview.page(self, 'items', overview=found)
            return ([path for item in items for path in item['fixes'] if path.endswith('set-aside ' + record)],
                    panel.ClickReview.page(self, 'blocked', overview=found))

        task = create(self.state, 'run', {'mode': 'database-online'})['request_id']
        record = 'requests/' + task
        self.assertEqual(named(), ([], False))
        path = self.state.root / (record + '.json')
        path.write_text(path.read_text()[:40])
        paths, blocked = named()
        self.assertEqual(len(paths), 1)
        self.assertTrue(blocked)

    def test_real_cli_prepares_private_state_and_refuses_unready_schedule_without_native_write(self):
        envelope = copy.deepcopy(self.envelope)
        envelope.pop('tool_checks')
        envelope.update(schema_version=1, owner_uid=os.getuid(), private_root=str(self.state.root))
        envelope['tools']['php'] = PHP
        for name, output in (('dump', 'mariadb-dump 11.4'), ('mysql', 'MariaDB 11.4'),
                             ('tar', 'tar (GNU tar) 1.35'), ('gzip', 'gzip 1.13 Free Software Foundation')):
            envelope['tools'][name] = self.script(name, 'print(' + repr(output) + ')')
        payload = self.base / 'settings.json'
        payload.write_text(json.dumps(envelope))
        bridge = self.base / 'bridge.php'
        bridge.write_text('<?php echo file_get_contents(' + json.dumps(str(payload)) + ');')
        command = [sys.executable, '-I', str(ROOT / 'bin/paymenter-backups'), '--app', str(self.app),
                   '--private-root', str(self.state.root), '--php', PHP, '--bridge', str(bridge)]
        fresh = self.base / 'fresh-private'
        envelope['private_root'] = str(fresh)
        payload.write_text(json.dumps(envelope))
        fresh_command = list(command)
        fresh_command[fresh_command.index('--private-root') + 1] = str(fresh)
        result = subprocess.run(fresh_command + ['readiness'], capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['checks']['private_state']['code'], 'installation-not-initialized')
        self.assertFalse(fresh.exists())
        result = subprocess.run(fresh_command + ['readiness', '--prepare'], capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['checks']['local_storage']['state'], 'ready')
        self.assertTrue((fresh / 'installation.json').is_file())
        self.assertFalse((fresh / 'schedule.json').exists())
        envelope['private_root'] = str(self.state.root)
        payload.write_text(json.dumps(envelope))
        (self.state.root / 'incidents.json').unlink()
        result = subprocess.run(command + ['readiness', '--prepare'], capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report['checks']['local_storage']['state'], 'ready')
        self.assertEqual(report['checks']['observer']['code'], 'observer-not-run')
        self.assertNotIn(str(self.app), result.stdout)
        result = subprocess.run(command + ['schedule', 'enable', '--kind', 'database'],
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stderr)['error'], 'observer-not-run')
        self.assertFalse((self.state.root / 'schedule.json').exists())

    def test_trusted_detection_ignores_path_cwd_and_preserves_explicit_pin(self):
        hostile = self.script('python3', 'raise SystemExit("secret-canary")')
        with patch.dict(os.environ, {'PATH': str(self.base)}):
            result = tools.inspect('python')
        self.assertTrue(result['ok'])
        self.assertNotEqual(result['resolved'], hostile)
        explicit = tools.inspect('python', sys.executable)
        self.assertEqual(explicit['resolved'], str(pathlib.Path(sys.executable).resolve()))
        self.assertFalse(tools.inspect('python', '/missing/pinned-python')['ok'])
        self.assertEqual(tools.inspect('python', 'relative/python')['code'], 'tool-path-invalid')

    def test_failed_terminal_retest_ends_a_passing_storage_test(self):
        from paymenter_backups import requests
        self.remote()
        self.envelope['credentials'] = {'access_key': 'fake-key', 'secret_key': 'fake-secret'}
        self.envelope['framework']['app_key'] = 'fixture-private-app-key'
        args = cli.parser().parse_args(['--app', str(self.app), '--private-root', str(self.state.root), 'destination-test'])
        with patch.object(cli, 'load', return_value=self.envelope), patch.object(cli, 'clean_environment'):
            queued = requests.create(self.state, 'destination-test')
            atomic_json(requests.path(self.state, queued['request_id']), dict(queued, status='launching'))
            requests.worker(self.state, self.envelope, queued['request_id'])
            self.assertEqual(self.check()['storage_test']['state'], 'passed')
            with patch.object(self.store, 'get_object', side_effect=PermissionError):
                with self.assertRaisesRegex(BackupError, 'destination-test-failed'):
                    cli.dispatch(args)
        self.assertEqual(self.check()['storage_test']['state'], 'failed')
        self.assertIn('storage-untested', self.check()['schedules']['database']['blockers'])

    def test_new_s3_keys_need_a_new_storage_test(self):
        from paymenter_backups import requests
        self.remote()
        tested = {'access_key': 'fake-key', 'secret_key': 'fake-secret', 'session_token': 'fake-token'}
        self.envelope['credentials'] = tested
        self.envelope['framework']['app_key'] = 'fixture-private-app-key'
        queued = requests.create(self.state, 'destination-test')
        atomic_json(requests.path(self.state, queued['request_id']), dict(queued, status='launching'))
        requests.worker(self.state, self.envelope, queued['request_id'])
        self.assertEqual(self.check()['storage_test']['state'], 'passed')
        result = json.dumps(requests.read_request(self.state, queued['request_id'])['result'])
        for secret in (*tested.values(), 'fixture-private-app-key'):
            self.assertNotIn(secret, result)
        for changed in ({'session_token': 'fake-new-token'}, {'access_key': 'fake-new-key', 'secret_key': 'fake-new-secret'}):
            with self.subTest(sorted(changed)):
                self.envelope['credentials'] = tested | changed
                self.assertIn('storage-untested', self.check()['schedules']['database']['blockers'])

    def test_unsent_incident_mail_fails_the_health_check_but_no_schedule(self):
        ready = self.check()['schedules']
        def code(sent_at, age):
            atomic_json(self.state.root / 'incidents.json', {'schema_version': 1, 'installation_uuid': self.state.uuid, 'checked_at': self.now,
                'active': {'database:local': {'id': 'synthetic', 'opened_at': self.now - age, 'reason': 'backup-failed', 'sent_at': sent_at}}})
            result = self.check(False)
            self.assertEqual(result['schedules'], ready)
            return result['checks']['observer']['code']
        self.assertEqual(code(None, 901), 'staff-mail-not-configured')
        self.assertIsNone(code(None, 60), 'the next host check may still send it')
        self.assertIsNone(code(self.now - 800, 901))

    def test_scheduler_and_observer_are_independent_and_stale_receipts_fail(self):
        self.check()
        (self.state.root / 'incidents.json').unlink()
        result = self.check(False)
        self.assertEqual(result['checks']['observer']['code'], 'observer-not-run')
        self.assertFalse(result['schedules']['database']['ready'])
        atomic_json(self.state.root / 'incidents.json', {'schema_version': 1,
            'installation_uuid': self.state.uuid, 'checked_at': self.now - 901, 'active': {}})
        self.assertEqual(self.check(False)['checks']['observer']['code'], 'observer-stale')
        atomic_json(self.state.root / 'incidents.json', [])
        self.assertEqual(self.check(False)['checks']['observer']['code'], 'observer-stale')
        atomic_json(self.state.root / 'scheduler.json', {'last_tick_at': self.now - 301, 'scheduled_tick_at': self.now - 301})
        self.assertEqual(self.check(False)['checks']['scheduler']['code'], 'scheduler-not-running')
        self.envelope['tools']['crontab'] = self.script('crontab', "print('# no scheduler')")
        self.assertEqual(self.check()['checks']['scheduler']['code'], 'scheduler-missing')

    def test_config_check_turns_a_schedule_off_when_the_saved_folder_lost_its_permissions(self):
        folder = self.base / 'backups'
        folder.mkdir()
        folder.chmod(0o755)
        self.settings.update(local_path=str(folder), full_schedule='daily')
        args = cli.parser().parse_args(['--app', str(self.app), '--private-root', str(self.state.root), '--php', '/usr/bin/php', 'init'])
        with patch.object(cli, 'bridge', return_value=self.envelope), patch.object(tools, 'checks', side_effect=tool_reports):
            self.assertTrue(cli.check_config(args, self.state, {'settings': {'full_schedule': 'off'}})['valid'])
            with self.assertRaisesRegex(BackupError, 'destination-unsafe'):
                cli.check_config(args, self.state, {'settings': {'database_schedule': 'hourly'}})


class ReadinessTests(PrivateFixture):
    def full_plan(self, inventory=None):
        self.settings['mode'] = 'full-quiesced'
        with patch('paymenter_backups.engine.billing_admission'), patch('paymenter_backups.engine.schedule_admission'), patch('paymenter_backups.process.continuous_workers', return_value=False):
            return engine.plan(self.state, self.envelope, inventory or self.inventory())

    def test_unknown_resolved_store_is_never_assumed_safe_in_v2(self):
        self.envelope['framework'].pop('stores')
        self.envelope['framework'].update(cache_driver='file', session_driver='file', queue_driver='database', filesystem_driver='local')
        result = self.full_plan()
        self.assertIn('external-durable-state-unsupported', result['admission_errors'])
        self.assertTrue(all(item['supported'] is None for item in stores(self.envelope)[1:]))
