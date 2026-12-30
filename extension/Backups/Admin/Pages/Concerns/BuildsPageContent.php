<?php
namespace Paymenter\Extensions\Others\Backups\Admin\Pages\Concerns;

use App\Admin\Pages\Settings as ShopSettings;
use Filament\Actions\Action;
use Filament\Infolists\Components\RepeatableEntry;
use Filament\Infolists\Components\RepeatableEntry\TableColumn;
use Filament\Infolists\Components\TextEntry;
use Filament\Schemas\Components\Actions;
use Filament\Schemas\Components\Callout;
use Filament\Schemas\Components\Component;
use Filament\Schemas\Components\EmbeddedSchema;
use Filament\Schemas\Components\EmbeddedTable;
use Filament\Schemas\Components\Grid;
use Filament\Schemas\Components\Group;
use Filament\Schemas\Components\Section;
use Filament\Schemas\Components\Tabs;
use Filament\Schemas\Components\Tabs\Tab;
use Filament\Schemas\Components\Text;
use Filament\Schemas\Schema;
use Illuminate\Contracts\Support\Htmlable;
use Illuminate\Support\Facades\Route;
use Illuminate\Support\HtmlString;
use Paymenter\Extensions\Others\Backups\Messages;
use Paymenter\Extensions\Others\Backups\Messages\Codes;
use Paymenter\Extensions\Others\Backups\Messages\Readiness;
use Paymenter\Extensions\Others\Backups\Panel\Head;
use Paymenter\Extensions\Others\Backups\Panel\Support\Sheet;

trait BuildsPageContent
{
    public function content(Schema $schema): Schema
    {
        // A sheet with nothing to say leaves no gap.
        $sheet = static fn (Component ...$sections) => Sheet::make($sections)->hiddenWhenAllChildComponentsHidden();
        // The target can be in a hidden tab or a closed section when the browser first looks for it.
        $showRepair = <<<'JS'
            if (location.hash) $nextTick(() => {
                const target = document.getElementById(location.hash.slice(1))
                if (!target || !$el.contains(target)) return
                const section = target.id === 'setup' ? target.querySelector('#server-instructions') : target.closest('.fi-sc-section')
                if (section) $dispatch('expand-section', { id: section.id })
                $nextTick(() => requestAnimationFrame(() => {
                    const anchor = target.querySelector('header') || target
                    anchor.scrollIntoView({ block: target.id === 'programs' ? 'start' : 'center' })
                }))
            })
            JS;
        return $schema->components([
            Callout::make('Settings save needs attention')
                ->warning()
                ->description(fn () => Codes::withWriterCause(
                    Codes::error($this->overviewError), $this->overviewErrorCause
                ))
                ->visible(fn () => $this->overview() && $this->overviewError !== null
                    && $this->overviewErrorCause !== null && $this->privateRootProblem() === null),
            Tabs::make('Backups')
                ->contained(false)
                ->persistTabInQueryString('tab')
                // The header sits outside the tabs, which switch without a server request.
                ->extraAlpineAttributes([
                    'x-effect' => 'backupsTab = tab',
                    'x-init' => $showRepair,
                    'x-on:hashchange.window' => $showRepair,
                ])
                ->tabs([
                    Tab::make('Backups')->id('backups')->key('backups', isInheritable: false)->schema([
                        $sheet($this->cannotStartSection(), $this->noBackupsSection(), $this->newestSection()),
                        $sheet($this->attentionSection(), $this->serverSection())->id('setup'),
                        EmbeddedTable::make()->visible(fn () => $this->readable() && ($this->historyRows(false) !== [] || $this->hasDeletedRuns())),
                        $sheet($this->storageSection(), $this->checksSection()),
                    ]),
                    Tab::make('Settings')->id('settings')->key('settings', isInheritable: false)->schema([
                        EmbeddedSchema::make('settingsForm'),
                    ]),
                    Tab::make('Help')->id('help')->schema([Sheet::make($this->helpSections())]),
                ]),
        ]);
    }

    /** The engine answered and setup is done, so the page knows which backups exist. */
    private function readable(): bool { return $this->overview() && $this->overviewError === null && $this->initialized(); }

    /** History can still be read when the engine couldn’t load this site’s settings. */
    private function configured(): bool { return $this->readable() && ($this->configuration()['available'] ?? false); }

    public function getHeading(): string|Htmlable { return 'Backups'; }

    /** One line under the title: whether the shop is backed up, or the first thing in the way. */
    public function getSubheading(): string|Htmlable|null
    {
        $state = $this->headState();
        return Head::line($state['label'], $state['color'], $state['step'] ?? null, $state['link'] ?? null);
    }

    /** @return array{label: string, color: string, step?: string|Htmlable, link?: array{string, string}} */
    private function headState(): array
    {
        $state = static fn (string $color, string $label, ?array $link = null) => array_filter(compact('color', 'label', 'link'));
        $this->overview();
        if ($this->overviewError !== null) { return $state('danger', 'Backups can\'t start'); }
        if (!($this->configuration()['available'] ?? false)) { return $state('danger', 'Backup settings can’t be read'); }
        if (!$this->initialized()) { return $state('warning', 'Not set up'); }
        // What broke comes before anything that waits.
        if ($this->overview()['unreadable'] ?? []) { return $state('danger', 'Backups paused'); }
        if ($failed = $this->failureInHeader()) {
            $step = null;
            if ($failed['status'] === 'failed' && !$this->hasItem($this->setupGroups(), $failed['error'] ?? '')
                && !(($failed['error'] ?? null) === 'local-byte-budget-exceeded' && $this->spaceFull())) {
                $code = $failed['error'] ?? 'capture-failed';
                $step = self::serverFailure($code) ? Codes::reasonAndNext($code)[0] : Codes::error($code);
            }
            return $state('danger', match ($failed['status']) {
                'attention' => 'Backup needs recovery',
                'damaged' => 'Last backup is damaged',
                'interrupted' => 'Last backup was interrupted',
                default => 'Last backup failed',
            }) + ['step' => $step];
        }
        if (!empty($this->overview()['latest_full_pending'])) {
            return $state('warning', 'Latest full backup mid-update')
                + ['step' => new HtmlString('<br>After the update, make a new full backup.')];
        }
        if ($this->spaceFull()) { return $state('danger', 'Backup space is full'); }
        if ($this->hasItem($this->setupGroups(), 'archive-key-mismatch')) {
            return $state('warning', 'Recovery key mismatch', ['Check fingerprint', static::getUrl(['tab' => 'backups']) . '#compare-recovery-key']);
        }
        if ($this->uploadProblem() !== null) { return $state('danger', 'Uploads to S3 failed'); }
        if ($this->storageTestState() === 'failed') { return $state('danger', $this->uploadsToS3() ? 'S3 can\'t be used' : 'Storage test failed'); }
        if (!$this->schedulerFresh()) { return $state('warning', 'Backups aren\'t running'); }
        if ($this->nothingCanStart()) { return $state('warning', 'Backups can\'t run yet'); }
        if ($this->encryptsUploads() && $this->keyState() === 'active' && $this->pendingKeyShort() !== null) {
            return $state('warning', 'Confirm new recovery key', ['Go to key', $this->settingsUrl('recovery-key')]);
        }
        if ($this->uploadsWaitForKey()) { return $state('warning', 'Uploads to S3 are waiting', ['Confirm recovery key', $this->settingsUrl('recovery-key')]); }
        foreach (['full-quiesced' => 'Full', 'database-online' => 'Database'] as $mode => $type) {
            if ($this->blockers($mode) !== []) { return $state('warning', $type . ' backups can\'t run yet'); }
        }
        $scheduled = array_filter(array_keys(self::KINDS), fn ($mode) => $this->scheduled($mode));
        if ($this->attentionItems() !== [] || $this->serverItems() !== []) { return $state('warning', 'Needs attention'); }
        if (!$scheduled) { return $state('warning', 'No backups scheduled', $this->overview()['runs'] ? null : ['Set a schedule', $this->settingsUrl('schedule')]); }
        foreach ($scheduled as $mode) {
            $type = Messages::type($mode);
            $newest = $this->lastGood($mode);
            if ($newest === null) { return $state('warning', 'No ' . strtolower($type) . ' backup yet'); }
            if ($this->overdue($newest, $mode)) { return $state('warning', $type . ' backup is overdue'); }
        }
        if (!$this->uploadsToS3()) { return $state('warning', 'Only on this server'); }
        // The copies the table shows. A newer backup may still be uploading.
        $copies = array_map(fn ($mode) => $this->lastGood($mode, 's3_'), array_combine($scheduled, $scheduled));
        foreach (array_filter($copies) as $mode => $copy) {
            if ($this->overdue($copy, $mode)) { return $state('warning', 'S3 copy is overdue', ['Check storage', static::getUrl(['tab' => 'backups']) . '#storage-overview']); }
        }
        if (in_array(null, $copies, true)) { return $state('info', 'Newest backup isn\'t in S3 yet'); }
        foreach ($this->serverChecks() as $check) {
            if ($check['color'] !== 'success') { return $state('warning', $check['label'] . ' needs attention', [Messages::SEE_THE_FIX, static::getUrl(['tab' => 'backups']) . '#checks']); }
        }
        return $state('success', 'Backed up');
    }

    private function spaceFull(): bool { return ($this->configuration()['space']['state'] ?? null) === 'full'; }

    /** What the last finished test said: 'none', 'passed', 'failed' or 'stale'. A new one changes that only once it ran. */
    private function storageTestState(): string { return $this->configuration()['installation']['storage_test']['state'] ?? 'none'; }

    private function storageTestWaiting(): bool { return $this->configuration()['installation']['storage_test']['waiting'] ?? false; }

    /** Without the saved destination or after a failed test, S3 dates are historical only. */
    private function s3Unreachable(): bool
    {
        return !($this->configuration()['available'] ?? false) || ($this->uploadsToS3() && $this->storageTestState() === 'failed');
    }

    /** Backups whose upload failed and that aren't in S3, or null. */
    private function uploadProblem(): ?int
    {
        return count(array_filter($this->overview()['runs'], fn ($run) => $run['remote'] === 'failed' && $run['status'] === 'ready' && $this->uploadsToS3())) ?: null;
    }

    // ---------------------------------------------------------------- Needs attention

    private function attentionSection(): Section
    {
        return Sheet::section('Needs attention')
            ->schema(fn () => $this->attentionItems())
            ->visible(fn () => $this->attentionItems() !== []);
    }

    private static function serverFailure(string $code): bool
    {
        return in_array($code, ['database-changed-during-capture', 'app-key-not-in-backup', 'external-symlink-target', 'maintenance-unsafe',
            'owner-mismatch', 'database-connection-failed', 'database-connection-invalid', 'database-pdo-driver-unavailable'], true);
    }

    private static function serverWork(array $item): bool
    {
        return ($item['job'] ?? false) || $item['fixes'] || self::serverFailure($item['code']) || ($item['scheduler'] ?? false)
            || in_array($item['code'], ['external-durable-state-unsupported', 'credentials-unreadable'], true);
    }

    /** The shop owner can see the cause without reading commands or private paths. */
    private function serverItems(): array
    {
        $items = [];
        foreach ($this->setupGroups() as $group) {
            foreach ($group as $item) {
                if (self::serverWork($item) && ($item['page'] || $this->configured())) { $items[] = $item; }
            }
        }
        $failed = $this->failureInHeader();
        $code = $failed['error'] ?? '';
        if (($failed['status'] ?? null) === 'failed' && self::serverFailure($code) && !$this->hasItem($this->setupGroups(), $code)) {
            $items[] = Readiness::readinessItem($code, [], $this->readinessContext()) + ['code' => $code, 'in_header' => true];
        }
        return $items;
    }

    private function serverSection(): Section
    {
        return Sheet::section('Instructions for your server administrator')->id('server-instructions')
            ->collapsible()->collapsed()
            ->description(function () {
                $items = array_filter($this->serverItems(), static fn ($item) => !($item['in_header'] ?? false));
                $preview = implode('. ', array_unique(array_column($items, 'title')));
                return $preview === '' ? null : new HtmlString('<span x-show="isCollapsed">' . e($preview) . '</span>');
            })
            ->schema(function () {
                $items = $this->serverItems();
                $rows = array_map(fn ($item) => ($item['in_header'] ?? false)
                    ? Sheet::contentRow(Text::make($item['text'])) : $this->setupItem($item), $items);
                if (array_column($items, 'job')) { $rows[] = Sheet::contentRow(Text::make($this->jobGuide())); }
                return $rows;
            })
            ->visible(fn () => $this->serverItems() !== []);
    }

    /** Everything staff must fix, broken things first. Each cause is here once, with its fix. */
    private function attentionItems(): array
    {
        $first = array_filter($this->setupGroups()['all'], static fn ($item) => $item['page'] ?? false);
        if (!$this->initialized() || !($this->configuration()['available'] ?? false)) {
            // Setup itself has its own section, so only what stops it is left.
            return array_values(array_map(fn ($item) => $this->setupItem($item), array_filter($first, static fn ($item) => $item['code'] !== 'installation-not-initialized' && !self::serverWork($item))));
        }
        $items = [];
        if ($this->spaceFull()) {
            $items[] = $this->issue('space', 'Backup space is full', 'Backups on this server reached the ' . Messages::bytes($this->configuration()['space']['budget'] ?? null)
                . ' limit. New backups wait. Delete old backups or raise the limit.', [], [$this->button('alertSpace', 'Change space limit', $this->settingsUrl('storage'))]);
        }
        $failed = $this->storageTestState() === 'failed';
        $uploads = $this->uploadProblem();
        $count = $uploads . ($uploads === 1 ? ' backup is' : ' backups are') . ' only on this server';
        $recover = 'Use Upload to S3 where available.';
        if ($failed) {
            $target = $this->uploadsToS3() ? 's3' : 'storage';
            $actions = $target === 'storage' && $this->spaceFull() ? [] : [$this->button('alertStorage', $this->uploadsToS3() ? 'Go to S3 settings' : Messages::GO_TO_SETTINGS, $this->settingsUrl($target))];
            $why = $this->configuration()['installation']['storage_test']['error'] ?? 'destination-probe-failed';
            $title = $uploads ? $count : ($this->uploadsToS3() ? 'S3 storage test failed' : 'Local storage test failed');
            $next = !$this->uploadsToS3() ? 'Test storage again after the repair.'
                : ($uploads ? 'When the storage test passes, ' . lcfirst($recover) : 'Test storage again before changing the schedule.');
            $items[] = $this->issue('storage', $title, Codes::error($why) . ' ' . $next, [], [...$actions, $this->testStorageAction()]);
        } elseif ($uploads !== null) {
            $next = $this->storageTestState() === 'passed' ? 'Storage test passed. ' . $recover : $recover;
            $items[] = $this->issue('storage', $count, $next);
        }
        foreach ($this->setupGroups() as $group) {
            foreach ($group as $item) {
                if (self::serverWork($item)) { continue; }
                if ($item['code'] === 'local-byte-budget-exceeded' && $this->spaceFull()) { continue; }
                $items[] = $this->setupItem($item);
            }
        }
        if ($this->overview()['job_wait_overdue'] ?? false) {
            $items[] = $this->issue('job-wait', 'Database backups have waited a day', 'A scheduler or queue worker has held its lock file since then. Find the job that never finishes. Waiting backups then start by themselves.');
        }
        $coordination = $this->overview()['database_job_coordination'] ?? [];
        $locks = match ($coordination['state'] ?? null) {
            'unverified' => Codes::error($coordination['error'] ?? null),
            'absent' => 'Database backups run without them and can overlap scheduled jobs.',
            default => null,
        };
        if ($locks !== null) { $items[] = $this->issue('job-locks', 'Check the job locks', $locks); }
        if ($this->cleanupError() !== null) {
            $items[] = $this->issue('cleanup', 'Cleanup failed', Codes::error($this->cleanupError()), [], [$this->applyRetentionAction()]);
        }
        return $items;
    }

    private function withShopSettings(?string $code, string $text): string|HtmlString
    {
        if (!in_array($code, ['billing-settings-unreadable', 'staff-mail-not-configured'], true)) { return $text; }
        if (!ShopSettings::canAccess() || !Route::has(ShopSettings::getRouteName())) {
            return $text . ' This requires access to the shop settings.';
        }
        return new HtmlString(e($text) . ' <a class="underline" href="' . e(ShopSettings::getUrl()) . '">Open shop settings</a>');
    }

    private function setupItem(array $item): Component
    {
        $name = 'setup' . preg_replace('/[^A-Za-z0-9]/', '', ucwords($item['code'], '-'));
        $action = $item['action'];
        $row = $this->issue($item['id'] ?? $item['code'], $item['title'], $this->withShopSettings($item['code'], $item['text']), $item['fixes'], match ($action['kind'] ?? null) {
            'settings' => [$this->button($name, $action['label'], $this->settingsUrl($action['target'] ?? 'settings'))],
            'help' => [$this->button($name, $action['label'], static::getUrl(['tab' => 'help']) . '#' . ($action['target'] ?? 'help'))],
            'guide' => [$this->button($name, $action['label'], Messages::RESTORE_GUIDE . '#' . $action['target'])->openUrlInNewTab()],
            'recovery-key' => [$this->showRecoveryKeyAction()],
            'storage-test' => [$this->testStorageAction()],
            default => [],
        });
        return $item['code'] === 'archive-key-mismatch' ? $row->extraAttributes(['id' => 'compare-recovery-key'], merge: true) : $row;
    }

    /** One problem: what is wrong, what it means, the exact fix and its buttons. */
    private function issue(string $key, string $title, string|HtmlString $text, array $fixes = [], array $actions = []): Component
    {
        $below = [];
        foreach ($fixes as $fix) {
            if (filled($fix['lead'] ?? null)) { $below[] = Text::make($fix['lead']); }
            $below[] = $this->command($fix['code']);
        }
        return Sheet::block(TextEntry::make('issue_' . md5($key))->label($title)->state($text)
            ->belowContent($below ? [Group::make($below)->grow()->maxWidth('full')] : []), $actions);
    }

    /** The engine gave no answer. The page then says so, and where the backup files are, instead of showing none. */
    private function cannotStartSection(): Section
    {
        $startupProblem = fn () => Readiness::readinessItem($this->overviewError ?? 'engine-unavailable', [], $this->readinessContext());
        return Sheet::section(fn () => $startupProblem()['title'])->id('cannot-start')
            ->schema(function () use ($startupProblem) {
                $problem = $startupProblem();
                $action = $problem['action'];
                return [Sheet::contentRow(Group::make([
                    Text::make($this->withShopSettings($this->overviewError, $problem['text'])),
                    ...(($action['kind'] ?? null) === 'settings' ? [Actions::make([$this->button('cannotStartSettings', $action['label'], $this->settingsUrl($action['target']))])] : []),
                    Text::make(new HtmlString('Restore existing copies from ' . e($this->backupFolder()) . '. ' . $this->guideLink())),
                ]))];
            })
            // A data folder problem has its own row in Needs attention.
            ->visible(fn () => $this->overview() && $this->overviewError !== null && $this->overviewErrorCause === null && $this->privateRootProblem() === null);
    }

    private function noBackupsSection(): Section
    {
        return Sheet::section('No backups yet')->id('no-backups')->schema(fn () => [Sheet::contentRow(Group::make([
            Text::make(match (true) {
                !$this->initialized() => 'Choose where to keep backups and when to run them.',
                !$this->schedulerFresh() || $this->blockers('full-quiesced') !== [] => 'Full backups must wait for the fixes below.',
                $this->anyScheduled() => 'There is nothing to restore from until the first backup finishes.',
                default => 'Create a full backup so you have a copy to restore.',
            }),
            Actions::make([Action::make('setUpBackups')->label('Set up backups')->url($this->settingsUrl())])->visible(!$this->initialized()),
        ]))])->visible(fn () => $this->noBackups() && ($this->configuration()['available'] ?? false));
    }

    /** A record that can't be read may be a backup, so only a history that was read can be empty. */
    private function noBackups(): bool
    {
        return $this->overview() && $this->overviewError === null && $this->overview()['runs'] === [] && !$this->hasDeletedRuns()
            && !in_array('runs', array_column($this->overview()['unreadable'] ?? [], 'family'), true);
    }

    // ---------------------------------------------------------------- Newest verified backups

    /** The question this page answers first: is there a good recent backup, and where. */
    private function newestSection(): Section
    {
        $hasRuns = fn () => $this->overview()['runs'] !== [];
        $unknown = fn () => !$hasRuns() && in_array('runs', array_column($this->overview()['unreadable'] ?? [], 'family'), true);
        return Sheet::section(fn () => $hasRuns() || $unknown() ? 'Newest verified backups' : 'Schedule')->id('newest')
            ->afterHeader(fn () => !$this->configured() || $this->setupHasAction('schedule') ? [] : [
                $this->link('changeSchedule', $this->anyScheduled() ? 'Change schedule' : 'Set a schedule', $this->settingsUrl('schedule')),
            ])
            ->schema(function () use ($hasRuns, $unknown) {
                // A schedule can exist before the first backup. Don't report an unreadable history as empty.
                $copies = $hasRuns();
                $localOnly = $this->localOnly();
                $notice = $unknown() ? [Sheet::contentRow(Text::make('No verified backup can be shown while the history is unreadable.'))] : [];
                if (!$copies && (!$this->configured() || !$this->anyScheduled())) { return $notice; }
                $columns = [];
                if ($copies) { $columns['server'] = 'On this server'; }
                if ($copies && !$localOnly) { $columns['s3'] = 'In S3'; }
                if ($this->configured()) { $columns['next'] = 'Next backup'; }
                $entries = [TextEntry::make('type')->hiddenLabel()->weight('medium')];
                $headings = [TableColumn::make('Type')->hiddenHeaderLabel()->width('19%')];
                foreach ($columns as $key => $label) {
                    $headings[] = TableColumn::make($label);
                    $entries[] = TextEntry::make($key)->label($label);
                }
                return [
                    ...$notice,
                    RepeatableEntry::make('newest')->hiddenLabel()
                        ->state(fn () => array_map(fn ($mode) => $this->newestRow($mode), ['full-quiesced', 'database-online']))
                        ->table($headings)->schema($entries),
                    ...($localOnly ? [Sheet::plainRow(Text::make('If this server is lost, these backups are lost too.'),
                        $this->setupHasAction('s3') ? [] : [$this->link('newestSetUpS3', 'Set up S3', $this->settingsUrl('s3'))])] : []),
                ];
            })->visible(fn () => $this->readable() && ($hasRuns() || $unknown() || ($this->configured() && $this->anyScheduled())));
    }

    private function localOnly(): bool
    {
        return $this->configured() && !$this->uploadsToS3() && ($this->overview()['last_good']['local'] ?? null)
            && !array_filter($this->overview()['runs'], static fn ($run) => !in_array($run['remote'], ['none', 'failed', 'missing'], true));
    }

    private function newestRow(string $mode): array
    {
        $local = null;
        foreach ($this->overview()['runs'] as $run) {
            if ($run['mode'] === $mode && empty($run['pending_migrations']) && $run['status'] === 'ready'
                && $run['local'] && $run['download'] === 'ready' && $run['created_at'] > ($local['created_at'] ?? 0)) { $local = $run; }
        }
        $copy = fn (?array $run) => $run === null ? self::twoLines('None')
            : self::twoLines($this->moment($run['created_at']), ucfirst($this->ago($run['created_at'])));
        $remote = $this->lastGood($mode, 's3_');
        $same = $remote && $local && $remote['run_id'] === $local['run_id'] && !$this->s3Unreachable();
        $next = $this->scheduleFor($mode)['next_at'] ?? null;
        $repeats = $this->repeats($mode);
        return ['type' => Messages::type($mode), 'server' => $copy($local),
            's3' => match (true) {
                $this->s3Unreachable() => self::twoLines('Unchecked', $remote ? $this->moment($remote['created_at']) : ''),
                $same => self::twoLines('Same backup'),
                default => $copy($remote),
            },
            'next' => match (true) {
                !$this->scheduled($mode) => self::twoLines('Off'),
                $this->spaceFull() => self::twoLines('Waits for space', $repeats),
                !$this->schedulerFresh() => self::twoLines('Waits for the scheduler', $repeats),
                $this->blockers($mode) !== [] => self::twoLines('Can\'t run yet', $repeats),
                $next === null => self::twoLines('None in the next 8 days', $repeats),
                default => self::twoLines($this->moment($next), $repeats),
            }];
    }

    /** A value with a quieter line under it. */
    private static function twoLines(string|HtmlString $value, string|HtmlString $below = ''): HtmlString
    {
        return new HtmlString(e($value) . ($below === '' ? '' : '<span class="fi-sc-text" style="display: block">' . e($below) . '</span>'));
    }

    private function scheduled(string $mode): bool { return ($this->scheduleFor($mode)['frequency'] ?? 'off') !== 'off'; }

    private function anyScheduled(): bool { return $this->scheduled('full-quiesced') || $this->scheduled('database-online'); }

    /** The days and time are in the next run's date, so this says only how often. */
    private function repeats(string $mode): string
    {
        $schedule = $this->scheduleFor($mode);
        $hours = (int) ($schedule['every_hours'] ?? 1);
        $days = count($schedule['weekdays'] ?? []);
        return match ($schedule['frequency'] ?? 'off') {
            'hourly' => $hours === 1 ? 'Every hour' : 'Every ' . $hours . ' hours',
            'daily' => 'Daily',
            'weekly' => $days > 1 ? $days . ' days a week' : 'Weekly',
            default => '',
        };
    }

    /** The longest time between two backups of a type, in seconds. */
    private function interval(string $mode): int
    {
        $schedule = $this->scheduleFor($mode);
        return match ($schedule['frequency'] ?? 'off') { 'hourly' => 3600 * (int) ($schedule['every_hours'] ?? 1), 'weekly' => 7 * 86400, default => 86400 };
    }

    /** Schedule summary for a mode from the overview. */
    private function scheduleFor(string $mode): array
    {
        return $this->configuration()['schedules'][self::KINDS[$mode]] ?? ['frequency' => 'off', 'next_at' => null];
    }

    /** Newest backup of a mode with a proven copy, or with one in S3 for 's3_'. The engine decides. */
    private function lastGood(string $mode, string $where = ''): ?array { return $this->run($this->overview()['last_good'][$where . self::KINDS[$mode]] ?? null); }

    /** Twice its interval and an hour: long enough for a retry, too long to call the shop backed up. */
    private function overdue(array $run, string $mode): bool { return time() - $run['created_at'] > 2 * $this->interval($mode) + 3600; }

    // ---------------------------------------------------------------- Storage

    /** Targets already covered by the space and storage test warnings. */
    private function storageAlerts(): array
    {
        $targets = $this->spaceFull() ? ['storage' => true] : [];
        if ($this->storageTestState() === 'failed') {
            $targets[$this->uploadsToS3() ? 's3' : 'storage'] = true;
            $targets['storage-test'] = true;
        }
        return $targets;
    }

    /** When a warning has the action, omit it from the regular row. */
    private function setupHasAction(string $target): bool
    {
        if (isset($this->storageAlerts()[$target])) { return true; }
        foreach ($this->setupGroups() as $group) {
            foreach ($group as $item) {
                if (($item['action']['target'] ?? $item['action']['kind'] ?? null) === $target) { return true; }
            }
        }
        return false;
    }

    private function storageSection(): Section
    {
        $below = static fn (?string $text) => filled($text) ? [Text::make($text)] : [];
        return Sheet::section('Storage')->id('storage-overview')->visible(fn () => $this->configured())->schema(function () use ($below) {
            $space = $this->configuration()['space'] ?? null;
            $here = (bool) ($this->storage()['keep_local'] ?? true);
            $bucket = $this->storage()['s3_bucket'] ?? null;
            $s3 = $this->uploadsToS3();
            [$word, $color] = Messages::STORAGE_TEST[$this->storageTestWaiting() ? 'waiting' : $this->storageTestState()] ?? Messages::STORAGE_TEST['none'];
            $tested = $this->configuration()['installation']['storage_test']['at'] ?? null;
            $pending = $this->retentionPending();
            $skipped = count($this->skippedRuns());
            return [
                Sheet::row(TextEntry::make('store_server')->label('This server')
                    ->state($space && $space['used'] !== null ? ($space['used'] ? Messages::bytes($space['used']) . ' of ' . Messages::bytes($space['budget']) . ' used' : 'Empty, ' . Messages::bytes($space['budget']) . ' limit') : 'Not read yet')
                    ->belowContent($below($here ? $this->keeps(false) : 'Each backup is deleted here once its S3 copy is verified')),
                    $this->setupHasAction('storage') ? [] : [$this->link('storageServer', 'Change', $this->settingsUrl('storage'))]),
                Sheet::row(TextEntry::make('store_s3')->label('S3')
                    ->state(!$s3 ? 'Off' : (filled($bucket) ? $bucket . (($this->encryption()['enabled'] ?? false) ? ', encrypted' : ', not encrypted') : 'No bucket set'))
                    ->belowContent($below($s3 ? $this->keeps(true) : null)),
                    $this->localOnly() || $this->setupHasAction('s3') ? [] : [$this->link('storageS3', $s3 ? 'Change' : 'Set up S3', $this->settingsUrl('s3'))]),
                Sheet::row(Sheet::state(TextEntry::make('store_test')->label('Storage test'), $word, $color)
                    ->belowContent($tested === null || $this->storageTestWaiting() ? [] : [Text::make(new HtmlString($this->moment($tested) . ', ' . ($s3 ? Messages::IN_S3 : Messages::ON_SERVER)))]),
                    $this->setupHasAction('storage-test') ? [] : [$this->testStorageAction()]),
                Sheet::row(TextEntry::make('store_cleanup')->label('Cleanup')->afterLabel($this->keepHint() === '' ? [] : [Sheet::tip('cleanupTip', $this->keepHint())])
                    ->state(match (true) { in_array(null, $pending, true) => 'Can\'t count old backups yet', array_sum($pending) === 0 => 'Nothing to delete now',
                        default => array_sum($pending) . (array_sum($pending) === 1 ? ' old backup' : ' old backups') . ' to delete now' })
                    ->belowContent([Text::make(($this->formValues()['automatic_retention'] ?? true) ? 'Runs after each backup' : Messages::CLEANUP_OFF),
                        ...($skipped ? [$this->link('cleanupSkipped', $skipped . ($skipped === 1 ? ' backup skipped' : ' backups skipped'), static::getUrl(['tab' => 'backups', 'search' => 'cleanup skipped']) . '#history')] : [])]),
                    $this->cleanupError() !== null ? [] : [$this->applyRetentionAction()]),
            ];
        });
    }

    /** What cleanup keeps in one place, by the saved limits. S3 can follow this server's. */
    private function keeps(bool $s3): string
    {
        $values = $this->formValues();
        $rules = [];
        foreach (self::KINDS as $kind) {
            $policy = $s3 ? $values['s3_retention_policy_' . $kind] : 'local-count';
            $rules[$kind] = match ($policy) {
                'keep-all' => ['all', 0],
                'age' => ['age', (int) $values['s3_retention_days_' . $kind]],
                'count' => ['newest', (int) $values['s3_retention_keep_' . $kind]],
                default => ['newest', (int) $values['retention_keep_' . $kind]],
            };
        }
        return Messages::keeps($rules);
    }

    /** What cleanup never deletes, named only for the places that keep copies. */
    private function keepHint(): string { return Messages::keepHint($this->keepPlaces()); }

    private function keepPlaces(): array
    {
        return array_filter(['local' => ($this->storage()['keep_local'] ?? true) ? Messages::ON_SERVER : null,
            's3' => $this->uploadsToS3() ? Messages::IN_S3 : null]);
    }

    /** Backups the last cleanup skipped. */
    private function skippedRuns(): array { return $this->configuration()['retention']['last_apply']['skipped'] ?? []; }

    // ---------------------------------------------------------------- Server checks

    private function checksSection(): Section
    {
        $failing = fn () => array_filter($this->serverChecks(), static fn ($check) => $check['color'] !== 'success');
        return Sheet::section('Server checks')->id('checks')->visible(fn () => $this->configured())
            // Closed while everything passes or Needs attention already has the fix.
            ->collapsible()->collapsed(fn () => !array_filter($failing(), static fn ($check) => $check['fix_here']))
            ->afterHeader(function () use ($failing) {
                $all = count($this->serverChecks());
                $bad = count($failing());
                if (!$bad && $this->headState()['color'] !== 'success') { return []; }
                return [Sheet::badge($bad ? ($all - $bad) . ' of ' . $all . ' passed' : 'All ' . $all . ' passed', $bad ? 'warning' : 'success')];
            })
            ->schema(fn () => [Grid::make(['default' => 1, 'md' => 2])->schema(array_map(static fn ($check, $index) => Sheet::row(
                Sheet::state(TextEntry::make('check_' . $index)->label($check['label']), $check['word'], $check['color'])
                    ->belowContent(blank($check['detail']) ? [] : [Text::make($check['detail'])])), $this->serverChecks(), array_keys($this->serverChecks())))]);
    }

    /** What backups need from this server. 'fix_here': only this row says what to do.
     * @return list<array{label: string, word: string, color: string, detail: string|HtmlString|null, fix_here: bool}> */
    private function serverChecks(): array
    {
        $rows = [];
        $add = function (string $label, string $word, string $color, string|HtmlString|null $detail = null, bool $fixHere = false) use (&$rows) {
            $rows[] = ['label' => $label, 'word' => $word, 'color' => $color, 'detail' => $detail, 'fix_here' => $fixHere];
        };
        $last = $this->lastScheduledTick();
        [$word, $color] = $this->schedulerState();
        $add('Scheduler', $word, $color, $last === null ? 'Hasn\'t run yet' : new HtmlString('Ran ' . $this->moment($last)));
        $jobs = $this->checks()['jobs'] ?? [];
        if (($jobs['state'] ?? 'unknown') !== 'ok') {
            $add('Job check', ($jobs['state'] ?? null) === 'failed' ? 'Can\'t be read' : 'Not checked', ($jobs['state'] ?? null) === 'failed' ? 'warning' : 'gray', 'Checked every few minutes by the scheduler');
        }
        foreach ($jobs['items'] ?? [] as $job) {
            if (!is_array($job) || ($job['kind'] ?? null) === 'scheduler') { continue; }
            [$word, $color, $detail] = match ($job['coordination'] ?? null) {
                'coordinated' => ['OK', 'success', 'Pauses during full backups'],
                'continuous' => ['Never stops', 'warning', 'Full backups can\'t pause it'],
                'unsupported' => ['Can\'t be read', 'warning', 'Backups don\'t know its lock file'],
                default => ['No lock file', 'warning', 'Full backups can\'t pause it'],
            };
            $add(($job['kind'] ?? null) === 'queue-worker' ? 'Queue worker' : 'Other scheduled job', $word, $color, $detail);
        }
        foreach (['observer', 'tools', 'private_state', 'local_storage'] as $key) {
            ['state' => $state, 'code' => $code] = ($this->configuration()['installation']['checks'][$key] ?? []) + ['state' => 'ready', 'code' => null];
            // The backup folder shows only when it needs something: Storage already names what is in it.
            if ($state === 'ready' && $key === 'local_storage') { continue; }
            // The installation check excludes GnuPG. Delivery can still require a program repair.
            if ($key === 'tools' && $this->setupHasAction('programs')) {
                $add(Messages::INSTALLATION_CHECKS[$key], 'Failed', 'danger');
                continue;
            }
            $fixHere = $state !== 'ready' && !$this->hasItem($this->setupGroups(), (string) $code);
            $add(Messages::INSTALLATION_CHECKS[$key], match (true) { $state === 'ready' => 'OK', $code === 'observer-not-run' => 'Not running', $code === 'backup-folder-not-created' => 'Not created yet', default => 'Failed' },
                $state === 'ready' ? 'success' : ($state === 'pending' || $code === 'observer-not-run' ? 'warning' : 'danger'),
                $state === 'ready' ? match ($key) { 'tools' => null, 'private_state' => $this->safePrivateRoot(), default => 'Emails you when backups fail or are late' } : ($fixHere ? $this->withShopSettings($code, Codes::error($code)) : null),
                $fixHere);
        }
        foreach ($this->checks()['stores'] ?? [] as $store) {
            if (!is_array($store) || ($store['kind'] ?? null) === 'maintenance') { continue; }
            [$word, $color] = match ($store['supported'] ?? null) { true => ['OK', 'success'], false => ['Not in backups', 'warning'], default => ['Unknown', 'gray'] };
            $add(Messages::STORES[$store['kind'] ?? ''] ?? 'Storage', $word, $color, (string) ($store['driver'] ?? 'Not detected'));
        }
        return $rows;
    }
}
