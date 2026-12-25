"""The guarded scheduler launcher stays exact through discovery, coordination and the command the page shows, and counts
only while its script is root-owned and no one else can write it, checked again at admission and after the lock."""
import contextlib
import json
import os
import pathlib
import shlex
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from paymenter_backups import discovery, process
from paymenter_backups.common import State, atomic_json

from guarded_scheduler_fixture import guarded_host


class GuardedSchedulerTests(unittest.TestCase):
    def setUp(self):
        contexts = contextlib.ExitStack()
        self.addCleanup(contexts.close)
        self.host = contexts.enter_context(guarded_host())
        self.script = self.host.script
        temporary = tempfile.TemporaryDirectory(prefix='backups-guarded-scheduler-')
        self.addCleanup(temporary.cleanup)
        base = pathlib.Path(temporary.name)
        (base / 'app').mkdir()
        (base / 'private').mkdir(mode=0o700)
        self.state = State(base / 'app', base / 'private', initialize=False)
        self.state.app = pathlib.Path('/app')
        self.lock = self.state.root / 'scheduler.lock'
        self.lock.touch(mode=0o600)
        self.line = f'* * * * * /usr/bin/flock -n {self.lock} /usr/local/bin/php /opt/paymenter/scheduler.php'
        self.envelope = {'settings': {'job_lock_paths': []}, 'tools': {'php': '/usr/local/bin/php'}}

    def test_exact_guarded_launcher_is_discovered_coordinated_and_round_trips(self):
        with patch.object(discovery, 'probe', return_value=(0, (self.line + '\n').encode(), b'')), patch.object(discovery, 'systemd', return_value=[]):
            inventory = discovery.discover(self.state, self.envelope, now=100)
        self.assertEqual(len(inventory['items']), 1)
        row = inventory['items'][0]
        self.assertEqual((row['kind'], row['coordination']), ('scheduler', 'coordinated'))
        expected = f'/usr/bin/flock -n {self.lock} /usr/local/bin/php /opt/paymenter/scheduler.php'
        self.assertEqual(row['command'], expected)
        self.assertEqual(discovery.admission(self.envelope, inventory), ([], [str(self.lock)]))
        self.assertEqual(discovery.parse(row['command'], self.state.app, cron=False)['command'], expected)
        atomic_json(self.state.root / 'discovery.json', inventory)
        self.assertEqual(discovery.cached(self.state, now=101)['items'], inventory['items'])

    def assert_guard_refused(self):
        self.assertEqual(discovery.parse(self.line, self.state.app)['coordination'], 'unsupported')
        row = discovery.record(self.line, self.state.app, 'crontab', 'line 1')
        self.assertEqual(row['coordination'], 'unsupported')
        errors, _ = discovery.admission(self.envelope, {'state': 'ok', 'items': [row]})
        self.assertIn('job-command-unsupported', [item['code'] for item in errors])

    def test_guarded_script_group_and_world_writable_modes_refuse(self):
        for mode in (0o664, 0o646, 0o666):
            with self.subTest(mode=oct(mode)):
                self.script.chmod(mode)
                self.assert_guard_refused()

    def test_guarded_script_nonroot_owner_refuses(self):
        self.host.owner_uid = 1000
        self.assert_guard_refused()

    def test_admission_rechecks_script_after_discovery(self):
        row = discovery.record(self.line, self.state.app, 'crontab', 'line 1')
        self.assertEqual(row['coordination'], 'coordinated')
        self.script.chmod(0o666)
        errors, _ = discovery.admission(self.envelope, {'state': 'ok', 'items': [row]})
        self.assertIn('job-command-unsupported', [item['code'] for item in errors])

    def test_running_guarded_scheduler_is_checked_after_lock_acquisition(self):
        real_path = type(self.state.root)
        proc = self.state.root / 'proc'
        child = proc / str(os.getpid() + 100000)
        child.mkdir(parents=True)
        (child / 'cwd').symlink_to('/')
        cmdline = child / 'cmdline'
        cmdline.write_bytes(b'/usr/local/bin/php\0/opt/paymenter/scheduler.php\0')
        with patch.object(process.pathlib, 'Path', side_effect=lambda value: proc if str(value) == '/proc' else real_path(value)):
            self.assertIn(int(child.name), process.app_workers(self.state.app))
            self.assertEqual(process.app_workers(real_path('/other')), [])
            with patch.dict(os.environ, {'PAYMENTER_BACKUPS_GUARDED_SCHEDULER': ''}):
                self.assertIn(int(child.name), process.app_workers(self.state.app))
            cmdline.write_bytes(b'/usr/local/bin/php\0/opt/paymenter/scheduler.php\0--quiet\0')
            self.assertIn(int(child.name), process.app_workers(self.state.app))
            cmdline.write_bytes(b'/usr/bin/php\0/opt/paymenter/scheduler.php\0')
            self.assertEqual(process.app_workers(self.state.app), [])


ROOT = pathlib.Path(__file__).resolve().parents[1]
PHP = shutil.which('php')
PROGRAM = r'''
namespace Paymenter\Extensions\Others\Backups {
    class Runtime {
        public static function privateRoot(): string { return '/private/default'; }
        public static function guardedSchedulerPath(): string { return getenv('PAYMENTER_BACKUPS_GUARDED_SCHEDULER') ?: ''; }
    }
}
namespace {
    function base_path($path = '') {
        return $GLOBALS['input']['app'] . ($path === '' ? '' : '/' . $path);
    }
    require $argv[1] . '/extension/Backups/Admin/Pages/Concerns/BuildsCommands.php';
    class SchedulerPage {
        use \Paymenter\Extensions\Others\Backups\Admin\Pages\Concerns\BuildsCommands {
            schedulerLine as public schedulerSuggestion;
        }
        private function checks(): array { return $GLOBALS['input']['checks']; }
        private function formValues(): array { return ['php' => '/fixture/php']; }
    }
    $GLOBALS['input'] = json_decode(file_get_contents('php://stdin'), true, 64, JSON_THROW_ON_ERROR);
    echo json_encode((new SchedulerPage)->schedulerSuggestion(), JSON_THROW_ON_ERROR);
}
'''


@unittest.skipUnless(PHP, 'PHP CLI required for scheduler commands')
class GuardedSchedulerUI(unittest.TestCase):
    COMMAND = "/usr/bin/flock -n '/private/existing jobs.lock' /usr/local/bin/php /opt/paymenter/scheduler.php"

    def setUp(self):
        contexts = contextlib.ExitStack()
        self.addCleanup(contexts.close)
        contexts.enter_context(guarded_host())

    def scheduler_line(self, app='/app', items=None, suggestion=None):
        jobs = {'items': items or []}
        if suggestion is not None:
            jobs['suggestions'] = {'scheduler': suggestion}
        result = subprocess.run(
            [PHP, '-r', PROGRAM, str(ROOT)],
            input=json.dumps({'app': app, 'checks': {'jobs': jobs}}),
            capture_output=True, text=True, check=True, timeout=5,
        )
        return json.loads(result.stdout)

    def guarded_item(self, **changes):
        return dict({'kind': 'scheduler', 'coordination': 'coordinated',
                     'command': self.COMMAND, 'lock': '/private/existing jobs.lock'}, **changes)

    def test_configured_script_with_spaces_and_percent_is_cron_escaped(self):
        path = '/opt/paymenter/custom % runner.php'
        command = shlex.join(['/usr/bin/flock', '-n', '/private/existing jobs.lock', '/usr/local/bin/php', path])
        with guarded_host(path):
            line = self.scheduler_line(items=[self.guarded_item(command=command)])
            self.assertEqual(discovery.parse(line, pathlib.Path('/app'))['command'], command)
