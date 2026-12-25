"""The page never hides a failed backup behind a running one or calls an unproven copy good."""
import json
import os
from pathlib import Path
import subprocess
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

    def rows(self, **input):
        return {name: {row['label'] or row['key']: row for row in rows} for name, rows in self.page('rows', **input).items()}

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
