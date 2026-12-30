<?php
/** Minimal fluent stand-ins capture the real table's records callback; no database or engine mock. */
namespace Test {
    class Fluent {
        public array $args = [];
        public array $options = [];
        public static function make(...$arguments): static { $item = new static; $item->args = $arguments; return $item; }
        public function __call(string $name, array $arguments): static { $this->options[$name] = $arguments; return $this; }
    }
}
namespace Filament\Actions { class Action extends \Test\Fluent {} class ActionGroup extends \Test\Fluent {} }
namespace Filament\Tables { class Table extends \Test\Fluent {} }
namespace Filament\Tables\Columns { class TextColumn extends \Test\Fluent {} }
namespace Filament\Schemas\Components {
    class Component extends \Test\Fluent {}
    class Section extends Component {} class Flex extends Component {} class Group extends Component {} class Actions extends Component {}
    class Html extends Component {} class Text extends Component {} class Callout extends Component {} class UnorderedList extends Component {}
}
namespace Filament\Infolists\Components { class TextEntry extends \Filament\Schemas\Components\Component { public function getName() { return $this->args[0]; } } }
namespace Filament\Forms\Components { class Radio extends \Filament\Schemas\Components\Component {} }
namespace Filament\Support\Enums { enum FontFamily { case Mono; } enum Size { case Small; } enum Alignment { case Start; case End; } }
namespace Illuminate\Contracts\Support { interface Htmlable { public function toHtml(); } }
namespace Illuminate\Support {
    // Schema traversal records the clipboard handler without executing it.
    class Js {
        public static function from($value): string { return json_encode($value, JSON_HEX_TAG | JSON_HEX_APOS | JSON_HEX_AMP | JSON_HEX_QUOT | JSON_THROW_ON_ERROR); }
    }
    class HtmlString implements \Illuminate\Contracts\Support\Htmlable {
        public function __construct(private string $html = '') {}
        public function toHtml() { return $this->html; }
        public function __toString(): string { return $this->html; }
    }
}
namespace Illuminate\Pagination {
    class LengthAwarePaginator {
        public function __construct(public array $items, public int $total, public int $perPage, public int $currentPage) {}
    }
}
namespace {
    function filled($value) { return !($value === null || $value === [] || (is_string($value) && trim($value) === '')); }
    // The restore steps name the site user. The CLI that runs this may lack the extension.
    if (!function_exists('posix_geteuid')) {
        function posix_geteuid() { return 0; } function posix_getegid() { return 0; }
        function posix_getpwuid($id) { return ['name' => 'site']; } function posix_getgrgid($id) { return ['name' => 'site']; }
    }
    function blank($value) { return !filled($value); }
    function e($value) { return htmlspecialchars((string) $value, ENT_QUOTES, 'UTF-8'); }
    function request() { return new class { public function isSecure() { return true; } }; }
    // The head line renders as its badge word and sentence, enough to read the status line.
    function view($name, $data = []) { return new class($data) { public function __construct(private array $data) {} public function render() { return '[' . $this->data['label'] . '] ' . $this->data['sentence']; } }; }

    $root = $argv[1];
    require $root . '/extension/Backups/Messages.php';
    foreach (['Messages/Codes', 'Messages/Statuses', 'Messages/Readiness', 'Admin/Support/HistorySearch', 'Panel/Support/Sheet', 'Panel/Head'] as $name) {
        $file = $root . '/extension/Backups/' . $name . '.php';
        if (is_file($file)) { require $file; }
    }
    require $root . '/extension/Backups/Admin/Pages/Concerns/BuildsHistoryTable.php';
    require $root . '/extension/Backups/Admin/Pages/Concerns/BuildsCommands.php';
    require $root . '/extension/Backups/Admin/Pages/Concerns/BuildsRestoreSteps.php';
    function base_path($path = '') { return '/var/www/paymenter/' . $path; }
    class HistoryPage {
        use \Paymenter\Extensions\Others\Backups\Admin\Pages\Concerns\BuildsHistoryTable;
        use \Paymenter\Extensions\Others\Backups\Admin\Pages\Concerns\BuildsCommands;
        use \Paymenter\Extensions\Others\Backups\Admin\Pages\Concerns\BuildsRestoreSteps;
        private const KINDS = ['full-quiesced' => 'full', 'database-online' => 'database'];
        private function s3Unreachable(): bool { return $this->fixture['s3_unreachable'] ?? false; }
        private function readinessContext(): array { return $this->fixture['context'] ?? []; }
        private function checks(): array { return []; }
        private const ACTIVE = ['pending', 'deferred', 'launching', 'running'];
        public bool $showDeleted = false;
        public array $fixture;
        private function overview(): array { return $this->fixture; }
        private function configuration(): array { return $this->fixture['configuration'] ?? []; }
        private function skippedRuns(): array { return $this->fixture['skipped'] ?? []; }
        // The codes that Setup shows.
        private function setupGroups(): array { return $this->fixture['setup'] ?? []; }
        private function hasItem(array $codes, string $code): bool { return in_array($code, $codes, true); }
        private function formValues(): array { return ($this->fixture['settings'] ?? []) + ['retention_keep_full' => 7, 'retention_keep_database' => 24]; }
        private function uploadsToS3(): bool { return $this->fixture['uploads'] ?? true; }
        private function schedulerFresh(): bool { return true; }
        private function tasksFor(string $id): array { return array_values(array_filter($this->fixture['requests'], static fn ($request) => ($request['run_id'] ?? null) === $id)); }
        private function activeRequest(string $action, ?string $runId = null): ?array { return null; }
        private function moment(?float $timestamp): string { return $timestamp === null ? '—' : 'at ' . $timestamp; }
        private function ago(?float $timestamp): string { return $timestamp === null ? '' : 'ago ' . $timestamp; }
        private function backupAction(string $name) { return \Filament\Actions\Action::make($name); }
        public static function getUrl(array $parameters = []): string { return '/admin/backups?' . http_build_query($parameters); }
        public static function downloadUrl(string $id): string { return '/admin/backups/download/' . $id; }
    }

    /** Every entry of a schema as {label: state}, and every text in order. */
    function read($value, array &$entries, array &$texts): void
    {
        if (is_array($value)) { foreach ($value as $item) { read($item, $entries, $texts); } return; }
        if (!$value instanceof \Test\Fluent) { return; }
        $plain = static fn ($text) => html_entity_decode(strip_tags((string) ($text instanceof \Closure ? $text() : $text)), ENT_QUOTES);
        if ($value instanceof \Filament\Infolists\Components\TextEntry) { $entries[$value->options['label'][0]] = $plain($value->options['state'][0]); return; }
        if ($value instanceof \Filament\Schemas\Components\Text) { $texts[] = $plain($value->args[0]); return; }
        read([$value->args, $value->options['schema'] ?? []], $entries, $texts);
    }

    $input = json_decode(stream_get_contents(STDIN), true, flags: JSON_THROW_ON_ERROR);
    $page = new HistoryPage;
    $page->fixture = $input['overview'];
    $page->showDeleted = $input['deleted'] ?? false;
    $table = $page->table(new \Filament\Tables\Table);
    $records = $table->options['records'][0];
    $result = $records($input['page'] ?? 1, $input['perPage'] ?? 25, $input['search'] ?? null, 'created_at', $input['direction'] ?? null);
    // Linked notes are HTML; tests read their markup.
    $plain = array_map(static fn ($row) => array_map(static fn ($value) => $value instanceof \Illuminate\Contracts\Support\Htmlable ? $value->toHtml() : $value, $row), $result->items);
    $output = ['items' => $plain, 'classes' => array_map($table->options['recordClasses'][0], $result->items)];
    foreach ($table->options['columns'][0] as $column) {
        if ($column->args[0] !== 'status_label') { continue; }
        foreach ($result->items as $row) {
            $output['status'][$row['__key']] = $row['status_label'] . ' ' . strip_tags((string) $column->options['description'][0]($row));
        }
    }
    $record = array_values(array_filter($result->items, static fn ($row) => $row['__key'] === $input['details']))[0];
    foreach ($table->options['recordActions'][0] as $action) {
        if ($action->args[0] === 'retryUpload') { $output['retryVisible'] = $action->options['visible'][0]($record); }
    }
    foreach (['details' => fn () => $this->detailsRows($record), 'steps' => fn () => $this->restoreSteps($record['run'])] as $key => $build) {
        $entries = $texts = [];
        read($build->call($page), $entries, $texts);
        $output[$key] = ['entries' => $entries, 'texts' => $texts];
    }
    echo json_encode($output, JSON_THROW_ON_ERROR);
}
