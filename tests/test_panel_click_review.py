"""Demo click regressions against the installed Filament schemas and engine API."""
from html.parser import HTMLParser
import json
import os
import re
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from paymenter_backups import artifacts, commissioning, config, discovery, presentation, tools
from paymenter_backups.common import State, atomic_json
from test_engine_schedules import VERSION_03_ROWS, PrivateFixture, tool_reports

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
function flatten($components) {
    $result = [];
    foreach ($components as $component) {
        $result[] = $component;
        if (method_exists($component, 'getChildComponents')) $result = [...$result, ...flatten($component->getChildComponents())];
    }
    return $result;
}
$class = Paymenter\Extensions\Others\Backups\Admin\Pages\Backups::class;
// Inputs share this process, never a page, overview, form, schema or table.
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
// Panel rows and traces keep their parts private; read them as the Blade view does.
$part = fn ($object, $name) => (new ReflectionProperty($object, $name))->getValue($object);
$panelRows = function (array $sections) use ($page, $part) {
    $rows = [];
    foreach (flatten(Filament\Schemas\Schema::make($page)->components(array_map(fn ($section) => $section->toSchema(), $sections))->getComponents()) as $component) {
        if ($component instanceof Paymenter\Extensions\Others\Backups\Panel\Row) $rows[$part($component, 'rowLabel')] = $component;
    }
    return $rows;
};
if ($input['case'] === 'health') {
    echo json_encode(['setup' => $call('setupOpen'), 'full_blockers' => $call('blockers', 'full-quiesced'), 'full' => $call('typeCheck', 'full-quiesced'), 'create' => $call('createInfoLine', 'full-quiesced')]);
} elseif ($input['case'] === 'cron') {
    // The Cron job check and its Full backup diagnostics rows, beside whether Setup is open.
    $rows = array_filter($call('detectedRows'), fn ($row) => $row['label'] === 'Cron job' || str_starts_with($row['label'], 'Cron job ('));
    // Each Setup item as Setup renders it, and each Cron job row's rendered items: title and text.
    $entries = fn (array $components) => array_values(array_map(fn ($entry) => [$entry->getLabel(), $entry->getState()],
        array_filter(flatten(Filament\Schemas\Schema::make($page)->components($components)->getComponents()), fn ($component) => $component instanceof Filament\Infolists\Components\TextEntry)));
    $setup = $entries(array_map(fn ($item) => $call('setupItem', $item, 'setup'), array_merge(...array_values($call('setupGroups')))));
    echo json_encode(['setup' => $call('setupOpen'), 'items' => $setup, 'check' => $call('checkSteps')[0]['state']->label(),
        'diagnostics' => array_values(array_column($rows, 'value')), 'shown' => array_values(array_map(fn ($row) => $entries($row['content']), $rows)),
        // The fix lines that Setup item renders under its text.
        'fixes' => array_column($call('schedulerVerdict')['fix']['fixes'] ?? [], 'code')]);
} elseif ($input['case'] === 'queue') {
    echo json_encode($call('queueLine'));
} elseif ($input['case'] === 'details') {
    $run = ['run_id' => 'fixture-ready', 'status' => 'ready', 'mode' => 'database-online', 'created_at' => null, 'finished_at' => null, 'verified_at' => null,
            'remote' => 'none', 'in_s3' => false, 's3_usable' => false, 'local' => true, 'size' => 128, 'download' => 'ready'];
    $record = ['__key' => 'fixture-ready', 'kind' => 'run', 'run_id' => 'fixture-ready', 'run' => $run, 'origin' => 'Staff'];
    foreach ($page->table(Filament\Tables\Table::make($page))->getRecordActions() as $group) {
        if ($group instanceof Filament\Actions\ActionGroup) {
            foreach ($group->getActions() as $item) {
                if ($item->getName() === 'details') $action = $item->record($record);
            }
        }
    }
    $actions = $action->getExtraModalFooterActions();
    echo json_encode(['buttons' => array_values(array_map(fn ($a) => $a->getLabel(), $actions)),
        'url' => isset($actions['detailsDownload']) ? $actions['detailsDownload']->getUrl() : null,
        // Inline decoration avoids requiring an icon-pack provider in this isolated fixture.
        'html' => $action->icon(new Illuminate\Support\HtmlString('<svg aria-hidden="true"></svg>'))->toHtml()]);
} elseif ($input['case'] === 'detail-rows') {
    $run = $input['run'] + ['run_id' => 'fixture-run', 'mode' => 'database-online', 'created_at' => null, 'finished_at' => null, 'verified_at' => null,
            'remote' => 'none', 'remote_checked_at' => null, 'local' => true, 'size' => 128];
    $record = ['__key' => $run['run_id'], 'kind' => 'run', 'run_id' => $run['run_id'], 'run' => $run, 'origin' => 'Staff'];
    $rows = [];
    $kept = null;
    foreach (flatten(Filament\Schemas\Schema::make($page)->components($call('detailsSchema', $record))->getComponents()) as $component) {
        // Each row is its entry, then the actions beside it.
        if ($component instanceof Filament\Schemas\Components\Section) $entry = 'section ' . $component->getHeading();
        if ($component instanceof Filament\Infolists\Components\TextEntry) $entry = $component->getName();
        if ($component instanceof Filament\Infolists\Components\TextEntry && $entry === 'd_keep_local') $kept = $component->getState();
        if ($component instanceof Filament\Actions\Action && $component->isVisible()) {
            $rows[$entry][] = ['name' => $component->getName(), 'label' => $component->getLabel(), 'url' => $component->getUrl()];
        }
    }
    $verify = $upload = [];
    foreach ($page->table(Filament\Tables\Table::make($page))->getRecordActions() as $action) {
        // The table binds the record to the group before evaluating any child.
        $action->record($record);
        $actions = $action instanceof Filament\Actions\ActionGroup ? $action->getActions() : [$action];
        foreach ($actions as $item) {
            if (in_array($item->getName(), ['verifyFirst', 'verify'], true)) $verify[$item->getName()] = $item->isVisible();
            if (in_array($item->getName(), ['retryUpload', 'copy'], true) && $item->isVisible()) $upload[] = $item->getName();
        }
    }
    echo json_encode(['rows' => $rows, 'verify' => $verify, 'kept' => $kept, 'upload' => $upload]);
} elseif ($input['case'] === 'head') {
    $head = $call('head');
    echo json_encode([$part($head, 'state')?->value, $part($head, 'link')['url'] ?? null]);
} elseif ($input['case'] === 'warning') {
    echo json_encode($call('cleanupWarning'));
} elseif ($input['case'] === 'run-cleanup') {
    echo json_encode(['places' => $call('keepPlaces'), 'text' => (string) $page->applyRetentionAction()->livewire($page)->getModalDescription()]);
} elseif ($input['case'] === 'rows') {
    // Each section's rows: the notice key, each row's state and the actions it offers.
    $out = [];
    foreach (['schedule' => 'scheduleSection', 'storage' => 'storageSection'] as $name => $method) {
        foreach ($call($method)->rows as $row) {
            $value = $part($row, 'rowValue');
            $out[$name][] = ['key' => $row->getKey(false), 'label' => $part($row, 'rowLabel'), 'state' => ($value->state ?? $part($row, 'result')?->state)?->value, 'kind' => $value->kind, 'link' => $part($row, 'link')?->getUrl(),
                'actions' => array_map(fn ($action) => ['name' => $action->getName(), 'url' => $action->getUrl()], $part($row, 'controls'))];
        }
    }
    echo json_encode($out);
} elseif ($input['case'] === 'blocked') {
    $rows = $panelRows([$call('storageSection')]);
    $out = [];
    foreach (['This server', 'Keep'] as $label) {
        $row = $rows[$label];
        $out[$label] = ['reason' => $part($row, 'blocked'), 'disabled' => $part($row, 'controls')[0]->isDisabled()];
    }
    echo json_encode($out);
} elseif ($input['case'] === 'keep') {
    $value = $part($panelRows([$call('storageSection')])['Keep'], 'rowValue');
    echo json_encode(trim($value->word."\n".$value->sub));
} elseif ($input['case'] === 'hints') {
    $record = ['__key' => 'fixture-run', 'kind' => 'run', 'run_id' => 'fixture-run', 'origin' => 'Staff', 'run' => ['run_id' => 'fixture-run',
        'status' => 'ready', 'mode' => 'full-quiesced', 'created_at' => null, 'finished_at' => null, 'verified_at' => null, 'remote' => 'none', 'in_s3' => false, 's3_usable' => false, 'local' => true, 'size' => 1, 'download' => 'ready']];
    $hints = [];
    $tip = new ReflectionMethod(Paymenter\Extensions\Others\Backups\Panel\Row::class, 'tip');
    foreach ($panelRows([$call('scheduleSection'), $call('storageSection')]) as $label => $row) {
        if ($tip->invoke($row) !== null) $hints[$label] = ['label' => $tip->invoke($row)];
    }
    foreach (flatten(Filament\Schemas\Schema::make($page)->components($call('detailsSchema', $record))->getComponents()) as $component) {
        if (!$component instanceof Filament\Infolists\Components\TextEntry) continue;
        foreach ($component->getHintActions() as $hint) {
            $hints[$component->getName()] = ['label' => $hint->getLabel(), 'tooltip' => $hint->getTooltip(), 'icon_button' => $hint->isIconButton(),
                'click' => $hint->getAlpineClickHandler(), 'url' => $hint->getUrl()];
        }
    }
    echo json_encode($hints);
} elseif ($input['case'] === 'history') {
    $table = $page->table(Filament\Tables\Table::make($page));
    $order = fn (?string $direction) => array_map(fn ($row) => $row['__key'], $table->evaluate($table->getDataSource(), ['page' => 1, 'recordsPerPage' => 25,
        'search' => null, 'sortColumn' => $direction ? 'created_at' : null, 'sortDirection' => $direction])->items());
    echo json_encode(['sortable' => $table->getColumn('created_at')->isSortable(), 'default' => $order(null), 'asc' => $order('asc'), 'desc' => $order('desc')]);
} elseif ($input['case'] === 'checks') {
    $settings = $page->settingsForm(Filament\Schemas\Schema::make($page));
    $sections = [];
    foreach (flatten($settings->getComponents()) as $component) {
        if ($component instanceof Filament\Schemas\Components\Section && $component->getId() === 'full-backup-checks') $sections[] = ['title' => $component->getHeading(), 'description' => $component->getDescription()];
    }
    $serialize = function ($components) {
        return array_map(function ($component) {
            $html = [];
            foreach (flatten([$component]) as $child) {
                if ($child instanceof Filament\Schemas\Components\Html) $html[] = (string) $child->getContent();
                if ($child instanceof Filament\Schemas\Components\Text) $html[] = '<div class="command" '.new Illuminate\View\ComponentAttributeBag($child->getExtraAttributes()).'>'.e((string) $child->getContent()).'</div>';
            }
            return ['attributes' => $component->getExtraAttributes(), 'children' => array_map(fn ($child) => $child->getExtraAttributes(), $component->getChildComponents()), 'html' => $html];
        }, $components);
    };
    $checks = $call('checksSection');
    $steps = array_map(fn ($step) => ['label' => $step['label'], 'state' => $step['state']?->value], $part($checks->rows[0], 'steps'));
    $why = array_map(fn ($step) => ['state' => $step['state']?->value, 'link' => $step['link']?->getUrl(), 'reason' => $step['reason']], $part($checks->rows[0], 'steps'));
    echo json_encode(['sections' => $sections, 'backups' => ['steps' => $steps, 'why' => $why, 'note' => $checks->note, 'link' => $checks->link?->getUrl()],
        'diagnostics' => $serialize(Filament\Schemas\Schema::make($page)->components($call('detectedChecks'))->getComponents())]);
} elseif ($input['case'] === 'settings') {
    $rows = Filament\Schemas\Schema::make($page)->components($call('detectedChecks'))->getComponents();
    $command = null;
    foreach (flatten($rows) as $component) {
        if ($component instanceof Filament\Schemas\Components\Text && str_contains((string) $component->getContent(), '/usr/bin/flock')) $command = $component->getExtraAttributes();
    }
    $schema = $page->settingsForm(Filament\Schemas\Schema::make($page));
    $columns = [];
    foreach (flatten($schema->getComponents()) as $component) {
        if ($component instanceof Filament\Schemas\Components\Group) {
            $children = $component->getChildComponents();
            if (isset($children[0]) && $children[0] instanceof Filament\Schemas\Components\Text && in_array((string) $children[0]->getContent(), ['Full backups', 'Database backups'])) $columns[] = $component->getExtraAttributes();
        }
    }
    echo json_encode(['command' => $command, 'columns' => $columns]);
}
echo "\n";
endforeach;
'''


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

    def test_cron_lock_wait_does_not_open_setup_but_remains_waiting(self):
        result = self.page('health')
        self.assertFalse(result['setup'], 'An ordinary cron tick must not open Setup needed')
        self.assertEqual(result['full_blockers'], [])
        self.assertEqual(result['full']['state'], 'queued')

    def test_setup_the_cron_job_check_and_diagnostics_give_one_answer(self):
        line = {'kind': 'scheduler', 'source': 'crontab', 'command': '* * * * * php /app/artisan schedule:run', 'label': 'line 1'}
        locked = dict(line, id='locked', coordination='coordinated', reason=None, lock='/locks/scheduler.lock')
        stock = dict(line, id='stock', coordination='uncoordinated', reason='job-uncoordinated', lock=None)
        queue = dict(locked, id='queue', kind='queue-worker', lock='/locks/queue.lock')
        unreadable = [dict(queue, id='queue-odd', coordination='unsupported', command='* * * * * odd-queue'), dict(line, id='odd', coordination='unsupported', lock=None)]
        cases = [  # name, readiness item, detected jobs (None: before the first scan), seconds since the last tick (None: never), Setup open, Cron job state
            ('healthy', None, [locked], 0, False, 'OK'),
            ('scheduler lock at 0644', {'code': 'job-lock-unsafe', 'detail': {'job': 'locked', 'lock': '/locks/scheduler.lock'}}, [locked], 0, True, 'Needs review'),
            ('stock line without a lock file', {'code': 'job-uncoordinated', 'detail': {'job': 'stock'}}, [stock], 0, True, 'Needs review'),
            ('scheduler missing', {'code': 'scheduler-missing'}, [], 0, True, 'Needs review'),
            ('stale billing time', {'code': 'billing-guard-stale'}, [locked], 0, True, 'Needs review'),
            ('stale billing time 200 s after the tick', {'code': 'billing-guard-stale'}, [locked], 200, True, 'Needs review'),
            ('scheduler holds its lock', {'code': 'job-lock-busy', 'detail': {'job': 'locked'}}, [locked], 0, False, 'OK'),
            ('queue-only lock repair', {'code': 'job-lock-unsafe', 'detail': {'job': 'queue', 'lock': '/locks/queue.lock'}}, [locked, queue], 0, True, 'OK'),
            ('before the first scan', None, None, None, True, 'Not running'),
            # Both titled "Backups can't read a cron job", with different replacements: the row keeps the scheduler's.
            ('queue and scheduler lines unreadable', [{'code': 'job-unparseable', 'detail': {'job': 'queue-odd'}},
                                                     {'code': 'job-unparseable', 'detail': {'job': 'odd'}}], unreadable, 0, True, 'Needs review'),
        ]
        for name, item, jobs, ago, setup, state in cases:
            with self.subTest(name):
                items = item if isinstance(item, list) else [item] if item else []
                readiness = {'state': 'waiting' if items else 'ready', 'items': items}
                tick = None if ago is None else time.time() - ago
                overview = {'configuration': {'readiness': {'full-quiesced': readiness}, 'admission': {'full-quiesced': [entry['code'] for entry in items]}},
                            'scheduler': {'last_tick_at': tick, 'scheduled_tick_at': tick}}
                suggestions = {'scheduler': 'SCHEDULER-LINE', 'queue': 'QUEUE-LINE'}
                result = self.page('cron', overview=overview, checks={} if jobs is None else {'jobs': {'state': 'ok', 'items': jobs, 'suggestions': suggestions}})
                self.assertEqual((result['setup'], result['check']), (setup, state))
                self.assertEqual(result['diagnostics'], [state], 'Full backup diagnostics must give the Cron job check\'s answer')
                if state != 'OK':
                    # The fix in diagnostics is one of Setup's own items, title and text, as Setup renders it.
                    self.assertEqual(len(result['shown'][0]), 1)
                    self.assertIn(result['shown'][0][0], result['items'])
                if isinstance(item, list):
                    self.assertEqual(len(result['items']), 2, 'Different job repairs stay separate in Setup')
                    self.assertIn('SCHEDULER-LINE', result['fixes'])
                    self.assertNotIn('QUEUE-LINE', result['fixes'], 'The Cron job row shows the scheduler\'s fix, not the queue\'s')

    def test_checks_and_create_backup_give_the_same_wait_reason(self):
        billing = {'readiness': {'full-quiesced': {'state': 'waiting', 'items': [{'code': 'billing-window-protected'}]}},
                   'admission': {'full-quiesced': ['billing-window-protected']}}
        result = self.page('health', overview={'configuration': billing})
        self.assertEqual(result['full']['state'], 'queued')
        self.assertEqual(result['create'], result['full']['reason'])

    def test_help_queue_command_uses_the_detected_capture_lock(self):
        with tempfile.TemporaryDirectory(prefix='queue-help-') as scratch:
            base = Path(scratch)
            (base/'app').mkdir()
            state = State(base/'app', base/'private')
            lock = base/'actual-queue.lock'
            lock.touch(mode=0o600)
            line = f'* * * * * /usr/bin/flock -n {lock} /usr/bin/php {state.app}/artisan queue:work --stop-when-empty --max-time=50'
            job = discovery.record(line, state.app, 'crontab', 'line 1')
            inventory = {'state': 'ok', 'items': [job]}
            command = discovery.suggestions(state, {'tools': {'php': '/usr/bin/php'}}, inventory)['queue']
            shown = self.page('queue', checks={'jobs': dict(inventory, suggestions={'queue': command})})
            self.assertEqual(discovery.parse(shown, state.app)['lock'], str(lock), 'Help must use the lock that capture coordinates')

    def test_details_offers_download_and_closes_the_row_menu(self):
        result = self.page('details')
        # Verify sits in the Check row, as in the mock; the footer keeps Download only.
        self.assertEqual(result['buttons'], ['Download'])
        class Item(HTMLParser):
            attributes = None

            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if tag == 'button' and 'fi-ac-grouped-action' in attrs.get('class', '').split():
                    self.attributes = attrs

        item = Item()
        item.feed(result['html'])
        self.assertIsNotNone(item.attributes, result['html'])
        self.assertEqual(item.attributes.get('x-on:click.capture'), 'close()')
        self.assertIn("mountAction('details'", item.attributes.get('wire:click', ''))

    def detail_rows(self, **run):
        return self.page('detail-rows', run=run)['rows']

    def test_details_offer_verify_in_check_and_set_up_s3_beside_s3_off(self):
        rows = self.detail_rows(status='ready', download='ready')
        self.assertEqual([item['label'] for item in rows['d_verified']], ['Verify'])
        self.assertEqual(rows['d_s3'], [{'name': 'detailsSetUpS3', 'label': 'Set up S3', 'url': '/admin/backups?tab=settings#s3'}])

    def test_keep_summary_counts_each_backup_type(self):
        summary = self.page('keep', settings=dict(retention_keep_full=3, retention_keep_database=11))
        self.assertEqual(re.findall(r'\d+', summary), ['3', '11'])

    def test_keep_summary_follows_the_s3_rules_when_only_s3_keeps_backups(self):
        def rules(full, database):
            settings = {'retention_keep_full': 3, 'retention_keep_database': 11, 's3_retention_days_full': 40, 's3_retention_keep_database': 12,
                        's3_retention_policy_full': full, 's3_retention_policy_database': database, 'keep_local': False, 'upload_s3': True}
            return {'case': 'keep', 'settings': settings, 'storage': {'keep_local': False, 'upload_s3': True}}
        seen = pages(self, [rules(*policies) for policies in (('local-count', 'local-count'), ('keep-all', 'keep-all'), ('age', 'count'), ('age', 'keep-all'))])
        numbers = [[re.findall(r'\b\d+', line) for line in text.split('\n')] for text in seen]
        self.assertEqual(numbers, [[['3', '11']], [[]], [['40'], ['12']], [['40'], []]])

    def test_details_say_when_a_copy_here_goes_by_what_cleanup_does_with_it(self):
        def kept(automatic, keep_local=False, **run):
            return {'case': 'detail-rows', 'run': dict(status='ready', download='ready', **run),
                    'settings': {'keep_local': keep_local, 'upload_s3': True, 'automatic_retention': automatic, 'retention_keep_database': 11}}
        later, past = time.time() + 3600, time.time() - 3600
        cases = {
            'limit': [kept(True, True), kept(False, True, remote='delivered', local_download_until=later)],
            # Cleanup can't remove a copy without a proven S3 copy in the current bucket and folder.
            'waits': [kept(True), kept(False), kept(False, remote='failed', delivery_error='s3-delivery-failed'), kept(False, remote='scope-changed'), kept(False, remote='missing'),
                      kept(True, remote='delivered')],
            'cleanup': [kept(False, remote='delivered'), kept(False, remote='present', local_download_until=past)],
            'download': [kept(automatic, remote='present', local_download_until=later) for automatic in (True, False)],
        }
        shown = iter(pages(self, [case for group in cases.values() for case in group]))
        seen = {name: {next(shown)['kept'] for _ in group} for name, group in cases.items()}
        self.assertEqual({name: len(texts) for name, texts in seen.items()}, dict.fromkeys(cases, 1), seen)
        self.assertEqual(len(set.union(*seen.values())), len(cases), seen)
        self.assertEqual([name for name, texts in seen.items() if re.search(r'\b11\b', *texts)], ['limit'])

    def test_upload_to_s3_is_offered_only_where_a_new_upload_can_help(self):
        # A copy in an old bucket or folder can't be sent again: the engine keeps it bound to where it is.
        states = {'none': ['copy'], 'failed': ['retryUpload'], 'scope-changed': []}
        seen = pages(self, [{'case': 'detail-rows', 'run': {'status': 'ready', 'download': 'ready', 'remote': remote, 'delivery_error': None},
                             'settings': {'upload_s3': True}, 'storage': {'upload_s3': True}} for remote in states])
        self.assertEqual({remote: result['upload'] for remote, result in zip(states, seen)}, states)

    def test_details_offer_verify_wherever_the_row_does(self):
        # A damaged copy shows Verify on its row; its Details must offer it too.
        for run in ({'status': 'damaged', 'download': 'none'}, {'status': 'ready', 'download': 'none'},
                    {'status': 'ready', 'download': 'retrieve', 'local': False, 'remote': 'delivered'},
                    {'status': 'damaged', 'download': 'retrieve', 'local': False, 'remote': 'delivered'}):
            with self.subTest(run=run):
                rows = self.detail_rows(**run)
                self.assertEqual([item['name'] for item in (rows or {}).get('d_verified', [])], ['detailsVerify'])
                # The fixture has S3 off; only copies without an S3 copy offer Set up S3.
                expected_s3_actions = [] if run.get('remote') == 'delivered' else [
                    {'name': 'detailsSetUpS3', 'label': 'Set up S3', 'url': '/admin/backups?tab=settings#s3'}]
                self.assertEqual(rows.get('d_s3', []), expected_s3_actions)

    def test_verify_menu_complements_the_row_and_suppresses_active_requests(self):
        # A row without a request follows one with active work, so nothing carries over.
        cases = [({'run_id': 'fixture-run', 'status': status, 'download': download,
                   'local': download != 'retrieve', 'remote': 'delivered' if download == 'retrieve' else 'none'}, request_status)
                 for status in ('ready', 'damaged', 'failed') for download in ('none', 'ready', 'retrieve')
                 for request_status in ('pending', 'deferred', 'launching', 'running', None, 'failed')]
        results = pages(self, [{'case': 'detail-rows', 'run': run, 'requests': [
            {'action': 'verify', 'status': request_status, 'run_id': run['run_id']}] if request_status else []} for run, request_status in cases])
        for (run, request_status), result in zip(cases, results):
            with self.subTest(run=run, request_status=request_status):
                eligible = run['status'] in ('ready', 'damaged') and request_status not in ('pending', 'deferred', 'launching', 'running')
                self.assertEqual(result['verify'], {'verifyFirst': eligible and run['download'] == 'none',
                                                   'verify': eligible and run['download'] != 'none'})
                self.assertEqual(bool((result['rows'] or {}).get('d_verified')), eligible)

    def test_question_hints_explain_types_and_keep_without_a_request(self):
        hints = self.page('hints')
        self.assertEqual(set(hints), {'Full backups', 'Database backups', 'Keep', 'd_type'})
        # Each type's row and a backup of that type explain it the same way.
        self.assertEqual(hints['Full backups']['label'], hints['d_type']['label'])
        self.assertNotEqual(hints['Full backups']['label'], hints['Database backups']['label'])
        for name in ('d_type',):
            hint = hints[name]
            with self.subTest(hint=name):
                # The label is the button's accessible name; the tooltip shows the same words.
                self.assertEqual(hint['tooltip'], hint['label'])
                self.assertTrue(hint['icon_button'])
                # A tap focuses the button, which opens the tooltip, and sends nothing to the server.
                self.assertEqual(hint['click'], '$el.focus()')
                self.assertIsNone(hint['url'])

    def test_keep_hint_shows_only_when_some_place_keeps_copies(self):
        for storage, shown in (({'keep_local': True, 'upload_s3': False}, True), ({'keep_local': True, 'upload_s3': True}, True),
                               ({'keep_local': False, 'upload_s3': True}, True), ({'keep_local': False, 'upload_s3': False}, False)):
            with self.subTest(storage=storage):
                self.assertEqual('Keep' in self.page('hints', storage=storage), shown)

    def rows(self, **input):
        return {name: {row['label'] or row['key']: row for row in rows} for name, rows in self.page('rows', **input).items()}

    def test_a_running_backup_or_lock_problem_never_hides_a_stalled_database_capture(self):
        running = [{'run_id': 'fixture-running', 'request_id': None, 'status': 'running', 'mode': 'full-quiesced', 'created_at': 1_700_000_000,
                    'finished_at': None, 'verified_at': None, 'remote': 'none', 'local': True, 'size': None, 'download': 'none'}]
        for coordination in ('unverified', 'absent'):
            with self.subTest(coordination=coordination):
                schedule = self.rows(runs=running, overview={'job_wait_overdue': True, 'maintenance': True,
                                     'database_job_coordination': {'state': coordination, 'error': None}})['schedule']
                self.assertEqual(schedule['notice-running']['state'], 'running')
                self.assertEqual(schedule['Database backups']['state'], 'needs_review')
                self.assertEqual(schedule['Lock files']['state'], 'needs_review')
                self.assertEqual([action['name'] for action in schedule['Database backups']['actions']], ['scheduleDatabaseChange'])
        quiet = self.rows(overview={'database_job_coordination': {'state': 'coordinated'}})['schedule']
        self.assertNotIn('Lock files', quiet)
        self.assertEqual(quiet['Database backups']['kind'], 'plain')
        self.assertEqual([row['key'] for row in self.page('rows', overview={'maintenance': True})['schedule']][0], 'notice-maintenance')

    def test_head_takes_the_worst_row_state_and_leaves_jobs_in_their_rows(self):
        run = {'request_id': None, 'mode': 'database-online', 'finished_at': None, 'verified_at': None, 'remote': 'none', 'local': True, 'size': 1}
        runs = [dict(run, run_id='fixture-good', status='ready', download='ready', created_at=1_700_000_000),
                dict(run, run_id='fixture-running', status='running', download='none', created_at=1_700_000_100)]
        daily = {'last_good': {'database': 'fixture-good'}, 'configuration': {'schedules': {'database': {'frequency': 'daily', 'next_at': None}}}}
        self.assertEqual(self.page('head', runs=runs, overview=daily), ['ok', None])
        # Both types off: nothing runs on its own, so the head warns and links to the schedule.
        self.assertEqual(self.page('head', runs=runs), ['no_schedule', '/admin/backups?tab=settings#schedule'])
        full = {'configuration': {'space': {'state': 'full', 'used': 10, 'budget': 10}}}
        storage_fix = '/admin/backups?tab=settings#storage'
        self.assertEqual(self.page('head', runs=runs, overview=full), ['failed', storage_fix])
        self.assertEqual(self.page('head', runs=runs, overview={'s3_pending': {'count': 1}})[0], 'needs_review')
        # A failure outranks stopped cron and a blocker on both types, and its fix is the link.
        stale = {'scheduler': {'last_tick_at': 1_000_000_000, 'scheduled_tick_at': 1_000_000_000}}
        self.assertEqual(self.page('head', runs=runs, overview=stale), ['not_running', '#setup'])
        self.assertEqual(self.page('head', runs=runs, overview={**stale, **full}), ['failed', storage_fix])
        blocked = {'configuration': {'admission': {'full-quiesced': ['config-invalid'], 'database-online': ['config-invalid']}}}
        self.assertEqual(self.page('head', runs=runs, overview=blocked), ['needs_review', '#setup'])
        blocked['configuration']['installation'] = {'storage_test': {'state': 'failed', 'error': 'destination-test-failed'}}
        self.assertEqual(self.page('head', runs=runs, overview=blocked), ['failed', '#checks'])

    def test_create_backup_warns_with_the_saved_limits_while_cleanup_is_on(self):
        limits = {'retention_keep_full': 3, 'retention_keep_database': 11}
        s3 = {**limits, 'upload_s3': True}
        kept = {'s3_retention_policy_full': 'keep-all', 's3_retention_policy_database': 'keep-all'}
        off, local, both, all_kept, remote = pages(self, [{'case': 'warning', 'settings': settings} for settings in (
            {**limits, 'automatic_retention': False}, limits, s3, {**s3, **kept}, {**s3, 'keep_local': False})])
        self.assertIsNone(off)
        self.assertEqual(re.findall(r'\b\d+', local), ['3', '11'])
        self.assertEqual(all_kept, local, 'S3 keeps every backup')
        self.assertTrue('S3' in both and re.findall(r'\b\d+', both) == ['3', '11'])
        self.assertTrue('S3' in remote and not re.findall(r'\b\d+', remote))

    def test_copies_left_on_a_server_that_keeps_none_are_warned_about_and_never_promised(self):
        def case(name, local, **settings):
            settings = {'upload_s3': True, 'keep_local': False, **settings}
            pending = {'full': {'local': 0, 's3': 0}, 'database': {'local': local, 's3': 0}}
            return {'case': name, 'settings': settings, 'overview': {'configuration': {'retention': {'pending': pending}, 'storage': settings}}}
        kept = {'s3_retention_policy_full': 'keep-all', 's3_retention_policy_database': 'keep-all'}
        none, rules, copies, unread, both, off, s3_only, two_places = pages(self, [case('warning', 0, **kept), case('warning', 0), case('warning', 2, **kept),
            case('warning', None, **kept), case('warning', 2), case('warning', 2, automatic_retention=False), case('run-cleanup', 0), case('run-cleanup', 0, keep_local=True)])
        self.assertIsNone(none)
        self.assertTrue(rules and copies)
        self.assertEqual(unread, copies, 'Another task holds the lock, so the count is unknown and not zero')
        self.assertTrue(both.startswith(rules) and both != rules)
        self.assertIsNone(off)
        self.assertEqual([list(modal['places']) for modal in (s3_only, two_places)], [['s3'], ['local', 's3']])
        for modal in (s3_only, two_places):
            self.assertEqual([place for place, words in two_places['places'].items() if words in modal['text']], list(modal['places']))

    def test_a_running_backup_does_not_hide_the_latest_finished_failure(self):
        run = {'request_id': None, 'mode': 'database-online', 'finished_at': None, 'verified_at': None,
               'remote': 'none', 'local': True, 'size': 1, 'download': 'none'}
        runs = [dict(run, run_id='fixture-running', status='running', created_at=1_700_000_200),
                dict(run, run_id='fixture-failed', status='failed', created_at=1_700_000_100),
                dict(run, run_id='fixture-good', status='ready', download='ready', created_at=1_700_000_000)]
        self.assertEqual(self.page('head', runs=runs), ['failed', None])
        self.assertEqual(self.rows(runs=runs)['schedule']['notice-running']['state'], 'running')
        runs.insert(0, dict(run, run_id='fixture-new-good', status='ready', download='ready', created_at=1_700_000_150))
        daily = {'configuration': {'schedules': {'database': {'frequency': 'daily', 'next_at': None}}}}
        daily['last_good'] = {'database': 'fixture-new-good'}
        self.assertEqual(self.page('head', runs=runs, overview=daily), ['ok', None])

    def test_head_never_calls_a_copy_good_that_the_engine_has_not_proven(self):
        run = {'run_id': 'fixture-unproven', 'request_id': None, 'mode': 'database-online', 'status': 'ready', 'created_at': 1_700_000_000,
               'finished_at': None, 'verified_at': None, 'remote': 'present', 'local': False, 'size': 1, 'download': 'retrieve'}
        daily = {'last_good': {'database': None}, 'configuration': {'schedules': {'database': {'frequency': 'daily', 'next_at': None}}}}
        self.assertNotEqual(self.page('head', runs=[run], overview=daily)[0], 'ok')

    def test_a_failed_cleanup_shows_on_keep_and_in_the_head(self):
        failed = {'last_good': {'database': 'fixture-good'}, 'configuration': {'schedules': {'database': {'frequency': 'daily', 'next_at': None}},
                  'retention': {'last_apply': {'at': 1_700_000_000, 'error': 'state-unreadable'}}}}
        run = {'run_id': 'fixture-good', 'request_id': None, 'mode': 'database-online', 'status': 'ready', 'created_at': 1_700_000_000,
               'finished_at': None, 'verified_at': None, 'remote': 'none', 'local': True, 'size': 1, 'download': 'ready'}
        self.assertEqual(self.rows(runs=[run], overview=failed)['storage']['Keep']['state'], 'cleanup_failed')
        self.assertEqual(self.page('head', runs=[run], overview=failed)[0], 'cleanup_failed')
        # Running it again is how the failure ends, even with nothing left to delete.
        self.assertEqual(self.page('blocked', runs=[run], overview=failed)['Keep'], {'reason': None, 'disabled': False})

    def test_a_full_disk_never_hides_waiting_uploads_or_skipped_cleanup(self):
        storage = self.rows(storage={'keep_local': True, 'upload_s3': True, 's3_bucket': 'fixture-bucket'}, overview={
            's3_pending': {'count': 2}, 'configuration': {'space': {'state': 'full', 'used': 10, 'budget': 10}, 'encryption': {'enabled': False},
                                                         'retention': {'last_apply': {'skipped': ['one', 'two'], 'error': 'retention-pointer-update-failed'}}}})['storage']
        self.assertEqual(storage['notice-space']['state'], 'failed')
        self.assertEqual(storage['notice-space']['actions'], [{'name': 'alertSpace', 'url': '/admin/backups?tab=settings#storage'}])
        self.assertEqual(storage['This server']['state'], 'needs_review')
        self.assertEqual((storage['Keep']['state'], storage['Keep']['link']), ('cleanup_failed', '/admin/backups?tab=backups&search=cleanup+skipped#history'))
        calm = self.rows(storage={'keep_local': True, 'upload_s3': False})['storage']
        self.assertFalse(any(key.startswith('notice-') for key in calm))
        self.assertEqual({label: (row['state'], row['link']) for label, row in calm.items()}, {label: (None, None) for label in ('This server', 'S3', 'Keep')})

    def test_started_sorts_both_ways_and_defaults_to_newest_first(self):
        runs = [{'run_id': run_id, 'request_id': None, 'status': 'ready', 'mode': 'database-online', 'created_at': created,
                 'finished_at': None, 'verified_at': None, 'remote': 'none', 'local': True, 'size': 1, 'download': 'ready'}
                for run_id, created in (('older', 1_700_000_000), ('newest', 1_700_000_200), ('middle', 1_700_000_100))]
        result = self.page('history', runs=runs)
        self.assertTrue(result['sortable'])
        self.assertEqual(result['default'], ['newest', 'middle', 'older'])
        self.assertEqual(result['desc'], ['newest', 'middle', 'older'])
        self.assertEqual(result['asc'], ['older', 'middle', 'newest'])

    def test_settings_commands_can_shrink_and_schedule_columns_start_at_top(self):
        command = '/usr/bin/flock -n /fixture/paymenter-job-locks/scheduler.lock /usr/bin/php /app/artisan schedule:run'
        result = self.page('settings', checks={'jobs': {'state': 'ok', 'items': [{'kind': 'scheduler', 'coordination': 'coordinated', 'command': command, 'lock': '/fixture/paymenter-job-locks/scheduler.lock'}]}})
        self.assertIn('min-width: 0', result['command'].get('style', ''))
        self.assertEqual(len(result['columns']), 2)
        self.assertTrue(all('align-content: start' in col.get('style', '') for col in result['columns']))

    def test_diagnostics_share_readiness_rows_and_link_from_full_backups(self):
        command = '/usr/bin/flock -n /fixture/scheduler.lock /usr/bin/php /app/artisan schedule:run'
        result = self.page('checks', checks={'jobs': {'state': 'ok', 'items': [
            {'kind': 'scheduler', 'coordination': 'coordinated', 'command': command, 'lock': '/fixture/scheduler.lock'}]},
            'stores': [{'kind': 'cache', 'driver': 'redis', 'supported': False, 'env': 'CACHE_STORE', 'suggest': 'file'}]},
            overview={'configuration': {'schedules': {'full': {'frequency': 'daily', 'next_at': None}}}})
        self.assertEqual(len(result['sections']), 1)
        self.assertIn({'label': 'Full backups', 'state': 'queued'}, result['backups']['steps'])
        self.assertEqual(result['backups']['link'], '/admin/backups?tab=settings#full-backup-checks')
        self.assertEqual(len(result['diagnostics']), 1)
        diagnostics = ''.join(result['diagnostics'][0]['html'])
        self.assertIn('OK', diagnostics)
        self.assertIn('Needs setup', diagnostics)
        self.assertIn(command, diagnostics)
        self.assertIn('CACHE_STORE=file', diagnostics)
        self.assertIn('tabindex="0"', diagnostics)

    def test_storage_actions_are_blocked_only_while_their_reasons_apply(self):
        blocked = self.page('blocked', requests=[{'action': 'destination-test', 'status': 'pending', 'run_id': None, 'created_at': 1}])
        for row in blocked.values():
            self.assertTrue(row['reason'])
            self.assertTrue(row['disabled'])
        ready = self.page('blocked', overview={'configuration': {'retention': {'pending': {'full': {'local': 0, 's3': 0}, 'database': {'local': 1, 's3': 0}}}}})
        for row in ready.values():
            self.assertIsNone(row['reason'])
            self.assertFalse(row['disabled'])

    def test_s3_check_distinguishes_off_from_an_enabled_destination(self):
        for upload, code, expected in ((False, None, None), (True, 'storage-untested', 'not_verified'),
                                       (True, 's3-credentials-required', 'not_set')):
            with self.subTest(upload=upload, code=code):
                result = self.page('checks', storage={'upload_s3': upload},
                                   overview={'configuration': {'installation': {'checks': {
                                       'offsite': {'state': 'pending', 'code': code}}}}})
                steps = result['backups']['steps']
                matches = [step for step in steps if step['label'] == 'S3']
                self.assertEqual([step['state'] for step in matches], [] if expected is None else [expected])
                # The note counts what needs staff, then the checks with a state. Nothing to do means no note.
                need, total = sum(step['state'] not in (None, 'ok', 'queued') for step in steps), sum(step['state'] is not None for step in steps)
                self.assertEqual(result['backups']['note'] and re.findall(r'\d+', result['backups']['note']), [str(need), str(total)] if need else None)

    def test_a_queued_storage_test_is_counted_but_needs_nobody(self):
        checks = {status: self.page('checks', overview={'configuration': {'installation': {'storage_test': {
                      'state': 'failed', 'waiting': status == 'pending', 'error': 'destination-test-failed'}}}})['backups']
                  for status in ('pending', 'failed')}
        need, total = (int(number) for number in re.findall(r'\d+', checks['failed']['note']))
        self.assertIn({'label': 'Storage test', 'state': 'queued'}, checks['pending']['steps'])
        self.assertEqual(re.findall(r'\d+', checks['pending']['note'] or ''), [str(need - 1), str(total)] if need > 1 else [])

    def test_an_off_type_leaves_checks_whatever_its_readiness(self):
        recovery = {'readiness': {'full-quiesced': {'state': 'needs-recovery', 'items': [{'code': 'unresolved-run'}]}},
                    'admission': {'full-quiesced': ['unresolved-run']}}
        blocked = {'admission': {'full-quiesced': ['config-invalid'], 'database-online': ['config-invalid']}}
        for state, configuration in (('queued', {}), ('needs_review', blocked), ('needs_recovery', recovery)):
            with self.subTest(full=state):
                steps = self.page('checks', overview={'configuration': configuration})['backups']['steps']
                self.assertFalse({'Full backups', 'Database backups'} & {step['label'] for step in steps})
                daily = {**configuration, 'schedules': {'full': {'frequency': 'daily', 'next_at': None}}}
                steps = self.page('checks', overview={'configuration': daily})['backups']['steps']
                self.assertEqual([step for step in steps if step['label'].endswith(' backups')], [{'label': 'Full backups', 'state': state}])

    def test_a_failed_check_links_to_the_fix_that_setup_shows(self):
        code = 'private-state-permissions'
        configuration = {'installation': {'checks': {'local_storage': {'state': 'missing', 'code': code}}}}
        def failed():
            steps = self.page('checks', overview={'configuration': configuration})['backups']['why']
            return [(step['link'], bool(step['reason'])) for step in steps if step['state'] == 'failed']
        self.assertEqual(failed(), [(None, True)], 'Setup shows nothing to link to')
        configuration['readiness'] = {'full-quiesced': {'state': 'needs-setup', 'items': [{'code': code}]}}
        self.assertEqual(failed(), [('#setup', False)])

    def test_folders_that_the_first_save_creates_have_not_failed(self):
        checks = {key: {'state': 'missing', 'code': 'installation-not-initialized'} for key in ('private_state', 'local_storage')}
        steps = self.page('checks', overview={'configuration': {'installation': {'checks': checks}}})['backups']['why']
        self.assertEqual([(step['state'], step['link']) for step in steps[-2:]], [('not_set', '/admin/backups?tab=settings')] * 2)

    def test_a_health_check_that_never_ran_has_not_failed(self):
        def seen(code):
            overview = {'configuration': {'installation': {'checks': {'observer': {'state': 'missing', 'code': code}}}}}
            checks, head = pages(self, [{'case': 'checks', 'overview': overview}, {'case': 'head', 'overview': overview}])
            return checks['backups']['why'][-1]['state'], head
        self.assertEqual(seen('observer-not-run'), ('not_running', ['not_running', '#checks']))
        self.assertEqual(seen('observer-stale'), ('failed', ['failed', '#checks']))

    def test_a_missing_key_is_not_a_changed_setting(self):
        code = 'archive-key-required'
        def reason(error, *setup):
            configuration = {'installation': {'storage_test': {'state': 'stale', 'error': error}},
                             'readiness': {'full-quiesced': {'state': 'needs-setup', 'items': [{'code': item} for item in setup]}}}
            steps = self.page('checks', overview={'configuration': configuration})['backups']['why']
            return next(step['reason'] for step in steps if step['state'] == 'out_of_date')
        changed, missing = reason(None), reason(code)
        self.assertTrue(changed and missing)
        self.assertNotEqual(changed, missing)
        self.assertIsNone(reason(code, code), 'Setup says it already')

    def test_diagnostics_keep_unknown_failed_and_stale_inventory_visible(self):
        for jobs, expected in ((None, 'Not checked'), ({'state': 'failed'}, 'Failed'),
                               ({'state': 'stale', 'items': []}, 'Stale')):
            with self.subTest(jobs=jobs):
                result = self.page('checks', checks={'jobs': jobs})
                html = ''.join(result['diagnostics'][0]['html'])
                self.assertIn(expected, html)


@unittest.skipUnless(os.environ.get('PHP_BINARY') and os.environ.get('PAYMENTER_TEST_APP'),
                     'PHP_BINARY and PAYMENTER_TEST_APP required')
class StoreFromVersion03(PrivateFixture):
    def test_the_page_shows_no_schedule_and_still_offers_the_old_backup(self):
        now = time.time()
        self.backup('old', created_at=now - 86400, folder='artifacts')
        rows = dict(VERSION_03_ROWS, no_concurrent_ddl_acknowledged='1')
        config.normalize(rows)
        self.envelope['settings'] = rows
        # The cron job runs and everything else is in order.
        atomic_json(self.state.root / 'incidents.json', {'schema_version': 1, 'installation_uuid': self.state.uuid, 'checked_at': now, 'active': {}})
        atomic_json(self.state.root / 'scheduler.json', {'last_tick_at': now, 'scheduled_tick_at': now})
        atomic_json(self.state.root / 'billing-guard.json', {'fingerprint': config.billing_fingerprint(self.envelope['billing']),
                                                             'generated_at': now, 'instants': [now + 2 * 86400]})
        cron = discovery.suggestions(self.state, self.envelope)['scheduler']
        self.envelope['tools']['crontab'] = self.script('crontab', 'print(' + repr(cron) + ')')
        (self.state.root / 'scheduler.lock').touch(0o600)
        discovery.refresh_cache(self.state, self.envelope)
        with patch.object(tools, 'checks', side_effect=tool_reports):
            fresh = json.loads(json.dumps(presentation.overview(self.state, self.envelope)))
            commissioning.local_storage(self.state, self.envelope, prepare=True)
            overview = json.loads(json.dumps(presentation.overview(self.state, self.envelope)))
        before, rows, head = pages(self, [{'case': 'head', 'overview': fresh}, {'case': 'rows', 'overview': overview}, {'case': 'head', 'overview': overview}])
        self.assertEqual(before, ['needs_review', '/admin/backups?tab=settings'], 'The first Save makes the new backup folder')
        schedule = {row['label']: row['kind'] for row in rows['schedule'] if row['label']}
        self.assertEqual((schedule['Full backups'], schedule['Database backups']), ('plain', 'plain'))
        self.assertEqual(head, ['no_schedule', '/admin/backups?tab=settings#schedule'])
        self.assertEqual([(run['run_id'], run['download']) for run in overview['runs']], [('old', 'ready')])
        with tempfile.TemporaryFile() as output:
            self.assertEqual(artifacts.stream(self.state, 'old', output.fileno())['run_id'], 'old')
