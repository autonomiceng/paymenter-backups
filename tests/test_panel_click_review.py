"""The page never hides a failed backup behind a running one or calls an unproven copy good."""
import json
import os
from pathlib import Path
import subprocess
import time
import unittest

from paymenter_backups import presentation

ROOT = Path(__file__).resolve().parents[1]
PHP = r'''
require $argv[1].'/vendor/autoload.php';
function view($name, $data = []) {
    return new class($name, $data) {
        public function __construct(private string $name, private array $data) {}
        public function render() {
            $compiler = new Illuminate\View\Compilers\BladeCompiler(new Illuminate\Filesystem\Filesystem, sys_get_temp_dir());
            $compiled = $compiler->compileString(file_get_contents($GLOBALS['argv'][2].'/extension/Backups/resources/views/'.str_replace('.', '/', substr($this->name, 9)).'.blade.php'));
            extract($this->data); ob_start(); eval('?>'.$compiled); return ob_get_clean();
        }
    };
}
$app = new Illuminate\Foundation\Application($argv[1]);
Illuminate\Support\Facades\Facade::setFacadeApplication($app);
$app->bind(Filament\Support\Contracts\LoadingIndicator::class, Filament\Support\View\DefaultLoadingIndicator::class);
$app->instance('config', new Illuminate\Config\Repository(['app' => ['locale' => 'en']]));
$app->instance('translator', new Illuminate\Translation\Translator(new Illuminate\Translation\ArrayLoader, 'en'));
$app->instance('request', Illuminate\Http\Request::create('https://fixture.invalid/admin/backups'));
spl_autoload_register(function ($class) use ($argv) {
    $prefix = 'Paymenter\\Extensions\\Others\\Backups\\';
    if (str_starts_with($class, $prefix)) {
        require $argv[2].'/extension/Backups/'.str_replace('\\', '/', substr($class, strlen($prefix))).'.php';
    }
});
$class = Paymenter\Extensions\Others\Backups\Admin\Pages\Backups::class;
// Inputs share this process, never a page, overview or form.
foreach (json_decode(file_get_contents('php://stdin'), true) as $input):
$page = new class extends Paymenter\Extensions\Others\Backups\Admin\Pages\Backups {
    public static function getUrl(array $parameters = [], bool $isAbsolute = true, ?string $panel = null, ?Illuminate\Database\Eloquent\Model $tenant = null, bool $shouldGuessMissingParameters = false, ?string $configuration = null): string { return '/admin/backups'.($parameters ? '?'.http_build_query($parameters) : ''); }
    public static function downloadUrl(string $runId): string { return '/admin/backups/download/'.$runId; }
};
$overview = ['initialized' => true, 'scheduler' => ['last_tick_at' => time(), 'scheduled_tick_at' => time()], 'runs' => $input['runs'] ?? [],
    'requests' => $input['requests'] ?? [],
    'configuration' => ['available' => true, 'valid' => true, 'checks' => $input['checks'] ?? [], 'installation' => ['storage_test' => ['state' => 'passed', 'waiting' => false, 'at' => 1, 'error' => null]], 'storage' => $input['storage'] ?? [],
        'readiness' => ['full-quiesced' => ['state' => 'waiting', 'items' => [['code' => 'job-lock-busy']]],
                        'database-online' => ['state' => 'ready', 'items' => []]],
        'admission' => ['full-quiesced' => ['job-lock-busy'], 'database-online' => []]]];
$overview = array_replace_recursive($overview, $input['overview'] ?? []);
(new ReflectionProperty($class, 'overviewCache'))->setValue($page, $overview);
$values = array_replace(Paymenter\Extensions\Others\Backups\Settings::DEFAULTS, $input['settings'] ?? []);
(new ReflectionProperty($class, 'storedForm'))->setValue($page, $values);
$call = fn ($name, ...$args) => (new ReflectionMethod($class, $name))->invoke($page, ...$args);
echo json_encode(match ($input['case']) {
    'copies' => array_map('strval', $call('newestRow', 'database-online')),
    'head' => $call('headState')['color'],
    'attention-link' => [$call('headState')['link'][1] ?? null,
        array_map(fn ($row) => $row->getExtraAttributes()['id'] ?? null, $call('attentionItems'))],
    'empty' => $call('noBackups'),
    'first' => collect(Filament\Schemas\Schema::make($page)->components([$call('noBackupsSection')])->getFlatComponents())
        ->first(fn ($component) => $component instanceof Filament\Schemas\Components\Text)->getContent(),
    'create-links' => collect($page->createBackupAction()->getSchema(Filament\Schemas\Schema::make($page))->getFlatComponents())
        ->filter(fn ($component) => $component instanceof Filament\Actions\Action)->map(fn ($action) => $action->getUrl())->values(),
    'cron' => $call('serverChecks')[0]['color'],
    'items' => array_map(fn ($item) => ['title' => $item['title'], 'text' => $item['text'], 'fixes' => array_column($item['fixes'], 'code'), 'leads' => array_column($item['fixes'], 'lead')], $call('setupGroups')['all']),
    'program-check' => collect($call('serverChecks'))->firstWhere('label', 'Programs'),
    'program' => ($text = $call('toolHelp', 'tar')) === null ? null : [$text->getContent(), $text->getColor()],
    'create' => [$call('startLine', 'database-online'), $call('startLine', 'full-quiesced'), $call('cleanupWarning')],
    'blocked' => $call('nothingCanStart'),
    'attention' => count($call('attentionItems')) + count($call('serverItems')),
    'unreadable' => $call('historyRows', false)[0]['status_tone'],
    's3' => [$call('s3Unreachable'), $call('uploadsWaitForKey'), $call('goesTo'),
        array_column($call('setupGroups')['all'], 'text', 'code')['archive-key-save-required'] ?? null],
});
echo "\n";
endforeach;
'''


DAILY = {'configuration': {'schedules': {'database': {'frequency': 'daily', 'next_at': None}}}}


def published(run):
    """A run written by hand, with what the engine says about its S3 copy."""
    return {**run, **presentation.s3_copy(run.get('remote', 'none'))}


def pages(test, inputs):
    """One result per input, from one PHP process."""
    inputs = [{**item, **{name: published(item[name]) if name == 'run' else [published(run) for run in item[name]]
                          for name in ('run', 'runs') if name in item}} for item in inputs]
    result = subprocess.run([os.environ['PHP_BINARY'], '-r', PHP, os.environ['PAYMENTER_TEST_APP'], str(ROOT)], input=json.dumps(inputs), capture_output=True, text=True)
    test.assertEqual(result.returncode, 0, result.stdout + result.stderr)
    results = [json.loads(line) for line in result.stdout.splitlines()]
    test.assertEqual(len(results), len(inputs))
    return results


@unittest.skipUnless(os.environ.get('PHP_BINARY') and os.environ.get('PAYMENTER_TEST_APP'),
                     'PHP_BINARY and PAYMENTER_TEST_APP required')
class ClickReview(unittest.TestCase):
    def page(self, case, **input):
        return pages(self, [{'case': case, **input}])[0]

    def test_create_uses_the_selected_wait_and_only_warns_about_possible_deletions(self):
        # A busy job lock delays only the full backup in this overview.
        database, full, cleanup = self.page('create', settings={'retention_keep_full': 17, 'retention_keep_database': 23})
        self.assertNotEqual(full, database)
        self.assertIn('17', cleanup)
        self.assertIn('23', cleanup)
        stale = self.page('create', overview={'scheduler': {'scheduled_tick_at': None}}, settings={'automatic_retention': False})
        self.assertEqual(stale[0], stale[1])
        self.assertNotIn(stale[0], (database, full))
        self.assertIsNone(stale[2])

    def test_the_first_full_backup_needs_both_a_working_cron_job_and_clear_checks(self):
        fresh = self.page('first')
        blocked = self.page('first', overview={'configuration': {'admission': {'full-quiesced': ['app-key-not-in-backup']}}})
        self.assertNotEqual(fresh, blocked)
        for tick in (None, time.time() - 3600):
            self.assertEqual(self.page('first', overview={'scheduler': {'scheduled_tick_at': tick}}), blocked)

    def test_create_links_to_setup_only_while_cron_is_missing_or_stale(self):
        self.assertEqual(self.page('create-links'), [])
        for tick in (None, time.time() - 3600):
            self.assertEqual(self.page('create-links', overview={'scheduler': {'scheduled_tick_at': tick}}), ['/admin/backups?tab=backups#setup'])

    def test_a_running_backup_does_not_hide_the_latest_finished_failure(self):
        now = time.time()
        run = {'request_id': None, 'mode': 'database-online', 'finished_at': None, 'verified_at': None,
               'remote': 'none', 'local': True, 'size': 1, 'download': 'none'}
        runs = [dict(run, run_id='fixture-running', status='running', created_at=now - 60),
                dict(run, run_id='fixture-failed', status='failed', created_at=now - 120),
                dict(run, run_id='fixture-good', status='ready', download='ready', created_at=now - 240)]
        self.assertEqual(self.page('head', runs=runs), 'danger')
        runs.insert(1, dict(run, run_id='fixture-new-good', status='ready', download='ready', remote='present', created_at=now - 90))
        self.assertEqual(self.page('head', runs=runs, overview=dict(DAILY, last_good={'database': 'fixture-new-good', 's3_database': 'fixture-new-good'}),
                                   storage={'upload_s3': True}, checks={'jobs': {'state': 'ok'}}), 'success')

    def test_a_waiting_retest_does_not_make_an_unreachable_bucket_reachable(self):
        def unreachable(**test):
            return self.page('s3', storage={'upload_s3': True}, overview={'configuration': {'installation': {'storage_test': test}}})[0]
        self.assertTrue(unreachable(state='failed'))
        self.assertTrue(unreachable(state='failed', waiting=True))
        self.assertFalse(unreachable(state='passed', waiting=True))

    def test_key_mismatch_links_to_the_saved_fingerprint_even_during_rotation(self):
        key = dict(state='active', acknowledged=True, short='1234567890abcdef', pending_short='abcdef0123456789')
        problem = dict(code='archive-key-mismatch', field='s3_encryption', detail={})
        overview = {'configuration': {'encryption': {'enabled': True, 'key': key}, 'readiness': {
            mode: {'state': 'needs-setup', 'items': [problem]} for mode in ('database-online', 'full-quiesced')}}}
        inputs = dict(overview=overview, storage={'upload_s3': True})
        link, targets = self.page('attention-link', **inputs)
        self.assertIsNotNone(link)
        destination, anchor = link.split('#')
        self.assertEqual(destination, '/admin/backups?tab=backups')
        self.assertIn(anchor, targets)
        comparison = self.page('items', **inputs)[targets.index(anchor)]
        self.assertIn(key['short'], comparison['title'] + comparison['text'])
        self.assertNotIn(key['pending_short'], comparison['title'] + comparison['text'])

    def test_only_encrypted_uploads_without_a_confirmed_key_wait_for_it(self):
        def waits(enabled=True, s3=True, **key):
            return self.page('s3', storage={'upload_s3': s3}, overview={'configuration': {'encryption': {'enabled': enabled, 'key': {'short': 'one', **key}}}})[1:]
        pending = dict(state='pending', pending_short='one')
        self.assertTrue(waits(**pending)[0])
        # A new key beside a confirmed one: still to save, but nothing waits for it, and no part of the page says so.
        replacing = waits(state='active', acknowledged=True, pending_short='two')
        self.assertIsNotNone(replacing[2])
        self.assertNotEqual(replacing[2], waits(**pending)[2])
        self.assertTrue(waits(state='active', acknowledged=False)[0])
        self.assertFalse(replacing[0])
        self.assertFalse(waits(s3=False, **pending)[0])
        off, where, row = waits(enabled=False, **pending)
        self.assertEqual((off, row), (False, None))
        self.assertEqual(where, waits(enabled=False, state='none')[1])

    def test_newest_verified_summary_excludes_backups_made_during_an_update(self):
        before = dict(run_id='before', mode='database-online', status='ready', local=True, remote='none',
                      download='ready', created_at=1000)
        during = dict(before, run_id='during', created_at=2000, pending_migrations=True)
        def server(runs):
            return self.page('copies', runs=runs)['server']
        self.assertEqual(server([during, before]), server([before]))
        self.assertEqual(server([during]), server([]))

    def test_head_never_calls_a_copy_good_that_the_engine_has_not_proven(self):
        run = {'run_id': 'fixture-unproven', 'request_id': None, 'mode': 'database-online', 'status': 'ready', 'created_at': time.time() - 60,
               'finished_at': None, 'verified_at': None, 'remote': 'present', 'local': False, 'size': 1, 'download': 'retrieve'}
        self.assertNotEqual(self.page('head', runs=[run], overview=dict(DAILY, last_good={'database': None}),
                                      storage={'upload_s3': True}, checks={'jobs': {'state': 'ok'}}), 'success')

    def test_head_counts_only_a_recent_copy_the_engine_checked_in_s3(self):
        now = time.time()
        run = {'request_id': None, 'mode': 'database-online', 'status': 'ready', 'finished_at': None, 'verified_at': None,
               'local': True, 'size': 1, 'download': 'ready'}
        # Uploaded, or still uploading, beside an older backup.
        runs = [dict(run, run_id='fixture-new', remote='present', created_at=now - 60),
                dict(run, run_id='fixture-uploading', remote='none', awaits_upload=True, created_at=now - 60),
                dict(run, run_id='fixture-day', remote='present', created_at=now - 86400),
                dict(run, run_id='fixture-old', remote='present', created_at=now - 5 * 86400)]
        def head(newest, in_s3, runs=runs):
            return self.page('head', runs=runs, overview=dict(DAILY, last_good={'database': newest, 's3_database': in_s3}),
                             storage={'upload_s3': True}, checks={'jobs': {'state': 'ok'}})
        self.assertEqual(head('fixture-new', 'fixture-new'), 'success')
        self.assertEqual(head('fixture-uploading', 'fixture-day'), 'success')
        self.assertEqual(head('fixture-new', None), 'info')
        self.assertEqual(head('fixture-uploading', None), 'info')
        self.assertEqual(head('fixture-uploading', 'fixture-old'), 'warning')
        stopped = [dict(item, remote='failed') if item['run_id'] == 'fixture-uploading' else item for item in runs]
        self.assertEqual(head('fixture-uploading', 'fixture-day', stopped), 'danger')

    def test_only_a_history_that_was_read_can_be_empty(self):
        def empty(*families):
            return self.page('empty', overview={'unreadable': [{'id': 'fixture', 'code': 'state-unreadable', 'family': family} for family in families]})
        self.assertTrue(empty())
        self.assertTrue(empty('requests'))
        self.assertFalse(empty('requests', 'runs'))

    def items(self, *problems):
        return self.page('items', overview={'configuration': {'available': True, 'valid': True, 'readiness': {
            mode: {'state': 'needs-setup', 'items': [{'code': code, 'detail': detail, 'field': None} for code, detail in problems]}
            for mode in ('database-online', 'full-quiesced')}}})

    def test_every_unreadable_record_names_its_file_and_stops_backups(self):
        ready = {mode: {'state': 'ready', 'items': []} for mode in ('database-online', 'full-quiesced')}
        def unreadable(case, *records, readiness=ready):
            return self.page(case, overview={'unreadable': [{'id': id, 'code': code, 'family': family} for family, id, code in records],
                                             'configuration': {'available': True, 'valid': True, 'readiness': readiness, 'admission': {mode: [] for mode in ready}}})
        # The engine's readiness reads no task records, so it stays ready here.
        records = [('requests', 'fixture-task', 'state-unreadable'), ('runs', 'fixture-run', 'history-identity-mismatch'), ('runs', 'fixture-owner', 'private-state-permissions')]
        items = unreadable('items', *records)
        self.assertEqual(len(items), 3)
        self.assertTrue(all(item['title'] for item in items))
        # A backup's record can be put back. An old copy of a task could run it again. Wrong permissions need neither.
        for item, expected in zip(items, (['cli.py .* set-aside requests/fixture-task'],
                                          ['^/.+/runs/fixture-run/journal.json', 'cli.py .* set-aside runs/fixture-run'], ['^/.+/runs/fixture-owner/journal.json'])):
            self.assertEqual(len(item['fixes']), len(expected))
            for fix, pattern in zip(item['fixes'], expected):
                self.assertRegex(fix, pattern + '$')
        # Only a backup's record is restored, before its command. Only a task's command comes with a word about the schedule.
        says = [[[word in lead.lower() for word in ('restore', 'schedule')] for lead in item['leads']] for item in items]
        self.assertEqual(says, [[[False, True]], [[True, False], [False, False]], [[False, False]]])
        self.assertEqual(unreadable('blocked'), False)
        self.assertEqual(unreadable('blocked', records[0]), True)
        self.assertEqual(unreadable('unreadable', records[0]), 'err')
        # Readiness names the first backup record too. It is still one item.
        named = {mode: {'state': 'needs-setup', 'items': [{'code': 'state-unreadable', 'detail': {'record': 'runs/fixture-run'}, 'field': None}]} for mode in ready}
        self.assertEqual(len(unreadable('items', ('runs', 'fixture-run', 'state-unreadable'), readiness=named)), 1)

    def test_incomplete_inventory_and_unidentified_process_are_not_crontab_failures(self):
        problems = self.items(('job-discovery-incomplete', {}), ('job-discovery-failed', {}),
                              ('continuous-worker-present', {}))
        self.assertEqual(len({p['title'] for p in problems}), 3)
        self.assertNotIn('crontab', problems[0]['title'].lower())
        self.assertIn('crontab', problems[1]['title'].lower())
        self.assertFalse(any(p['fixes'] for p in problems))

    def test_settings_failure_keeps_local_date_and_qualifies_the_s3_receipt(self):
        run = dict(run_id='copy', mode='database-online', status='ready', local=True, remote='present',
                   download='ready', created_at=1000)
        summary = self.page('copies', runs=[run], overview={'last_good': {'local_database': 'copy', 's3_database': 'copy'},
                            'configuration': {'available': False, 'valid': False, 'error': 'credentials-unreadable'}})
        self.assertIn('<time', summary['server'])
        self.assertIn('Unchecked', summary['s3'])
        self.assertIn('<time', summary['s3'])

    def test_service_repairs_do_not_install_a_second_scheduler_or_guess_the_manager(self):
        jobs = [
            dict(id='timer', source='systemd', label='shop.service', kind='scheduler', coordination='unsupported'),
            dict(id='worker', source='systemd', label=r'shop\x2dworker.service', kind='queue-worker', coordination='continuous'),
        ]
        items = [dict(code='job-command-unsupported', detail={'job': 'timer'}),
                 dict(code='continuous-worker-present', detail={'job': 'worker'})]
        problems = self.page('items', checks={'jobs': {'state': 'ok', 'items': jobs}},
                             overview={'configuration': {'readiness': {mode: {'state': 'needs-setup', 'items': items}
                                       for mode in ('database-online', 'full-quiesced')}}})
        self.assertEqual(len(problems), 2)
        for problem, job in zip(problems, jobs):
            self.assertIn(job['label'], problem['title'] + problem['text'])
            self.assertEqual(problem['fixes'], [])

    def test_distinct_blockers_keep_their_own_reasons_and_fixes(self):
        problems = [('disk-reserve-exceeded', {}), ('archive-key-unavailable', {}), ('archive-key-mismatch', {}),
                    ('tool-capability-unsupported', {'tool': 'dump'}), ('tool-capability-unsupported', {'tool': 'tar'})]
        items = self.items(*problems)
        self.assertEqual(len({item['title'] for item in items}), len(problems))
        self.assertTrue(all(item['title'] and item['text'] for item in items))

    def test_a_failed_configuration_read_still_explains_the_block(self):
        overview = {'configuration': {'available': False, 'valid': False, 'error': 'credentials-unreadable'}}
        self.assertTrue(self.page('blocked', overview=overview))
        self.assertEqual(self.page('attention', overview=overview), 1)

    def test_a_paused_page_keeps_the_failed_backup_repair_on_its_row(self):
        failed = dict(run_id='failed', remote='none', status='failed', error='database-changed-during-capture', created_at=1)
        unreadable = {'unreadable': [dict(id='broken', family='runs', code='state-unreadable')]}
        self.assertEqual(self.page('attention', runs=[failed]), self.page('attention') + 1)
        self.assertEqual(self.page('attention', runs=[failed], overview=unreadable),
                         self.page('attention', overview=unreadable))

    def test_full_backup_space_is_shown_once(self):
        full = [{'code': 'local-byte-budget-exceeded', 'detail': {}, 'field': None}]
        def attention(state, items):
            return self.page('attention', overview={'configuration': {'space': {'state': state, 'budget': 1}, 'readiness': {
                mode: {'state': 'needs-setup', 'items': items} for mode in ('database-online', 'full-quiesced')}}})
        self.assertEqual(attention('full', full), attention('full', []))
        self.assertEqual(attention('ok', full), attention('ok', []) + 1)

    def test_broken_encryption_program_is_not_reported_as_ready(self):
        path = '/opt/fixture/gpg'
        code = 'archive-encryption-tool-unusable'
        # The installation check covers capture programs. Only delivery checks GnuPG's helpers.
        inputs = dict(checks={'tools': {'gpg': dict(configured=path, ok=False, code=code)}},
                      overview={'configuration': {'readiness': {
                          mode: {'state': 'needs-setup', 'items': [dict(code=code, field='gpg')]}
                          for mode in ('database-online', 'full-quiesced')}}})
        self.assertNotEqual(self.page('program-check', **inputs)['color'], 'success')
        self.assertIn(path, self.page('items', **inputs)[0]['text'])

    def test_an_empty_path_names_the_program_in_use(self):
        def program(saved='', **found):
            return self.page('program', settings={'tar': saved}, checks={'tools': {'tar': {'resolved': '/opt/fixture/tar', 'ok': True, **found}}})
        text, color = program()
        self.assertIn('/opt/fixture/tar', text)
        self.assertNotEqual(color, 'danger')
        self.assertEqual(program(ok=False, code='tool-capability-unsupported')[1], 'danger')
        self.assertIsNone(program(saved='/usr/bin/tar'))
