<?php
namespace Paymenter\Extensions\Others\Backups\Admin\Pages\Concerns;

use Filament\Actions\Action;
use Filament\Actions\ActionGroup;
use Filament\Forms\Components\Radio;
use Filament\Infolists\Components\TextEntry;
use Filament\Notifications\Notification;
use Filament\Schemas\Components\Actions;
use Filament\Schemas\Components\Callout;
use Filament\Schemas\Components\Group;
use Filament\Schemas\Components\Text;
use Filament\Support\Enums\Alignment;
use Filament\Support\Enums\FontFamily;
use Filament\Support\Enums\Size;
use Filament\Tables\Columns\TextColumn;
use Filament\Tables\Table;
use Illuminate\Contracts\Support\Htmlable;
use Illuminate\Pagination\LengthAwarePaginator;
use Paymenter\Extensions\Others\Backups\Messages;
use Paymenter\Extensions\Others\Backups\Messages\Codes;
use Paymenter\Extensions\Others\Backups\Messages\Readiness;
use Paymenter\Extensions\Others\Backups\Messages\Statuses;
use Illuminate\Support\HtmlString;
use Paymenter\Extensions\Others\Backups\Admin\Support\HistorySearch;
use Paymenter\Extensions\Others\Backups\Panel\Head;
use Paymenter\Extensions\Others\Backups\Panel\Support\Sheet;
use Paymenter\Extensions\Others\Backups\Runtime;

trait BuildsHistoryTable
{
    /** Whether a request came from a schedule, by request ID. */
    private function scheduledRequests(): array
    {
        $scheduled = [];
        foreach ($this->overview()['requests'] as $request) {
            if ($request['action'] === 'run' && $request['request_id']) { $scheduled[$request['request_id']] = (bool) $request['scheduled']; }
        }
        return $scheduled;
    }

    /** When a higher priority problem takes the header, the failure and its repair stay on the history row. */
    private function failureInHeader(): ?array
    {
        if (!($this->configuration()['available'] ?? false) || ($this->overview()['unreadable'] ?? [])) { return null; }
        $last = null;
        foreach ($this->overview()['runs'] as $run) {
            if (in_array($run['status'], ['deleted', 'running'], true)) { continue; }
            if (!$last || $run['created_at'] > $last['created_at']) { $last = $run; }
        }
        return in_array($last['status'] ?? null, ['failed', 'interrupted', 'attention', 'damaged'], true) ? $last : null;
    }

    /** History rows: queued or refused backup requests, then backups. */
    private function historyRows(bool $showDeleted, array $extraRuns = []): array
    {
        $rows = [];
        $started = [];
        $scheduled = $this->scheduledRequests();
        $running = false;
        $updateModes = [];
        $runs = array_merge($this->overview()['runs'], $extraRuns);
        $skipped = $this->skippedRuns();
        $test = $this->configuration()['installation']['storage_test'] ?? [];
        $passedAt = $this->uploadsToS3() && ($test['state'] ?? null) === 'passed' ? ($test['at'] ?? null) : null;
        foreach ($runs as $run) {
            if ($run['request_id']) { $started[$run['request_id']] = true; }
            $running = $running || $run['status'] === 'running';
            // Only a backup of the same type can replace a copy when deleting it.
            if (!empty($run['pending_migrations']) && $run['status'] !== 'deleted') { $updateModes[$run['mode']] = true; }
        }
        foreach ($this->overview()['requests'] as $request) {
            if ($request['action'] !== 'run' || isset($started[$request['request_id']]) || $request['result_run_id']) { continue; }
            if (in_array($request['status'], ['complete', 'cancelled', 'satisfied'], true)) { continue; }
            $active = in_array($request['status'], self::ACTIVE, true);
            [$label, $color, $tone] = $active || in_array($request['status'], ['expired', 'skipped'], true) ? Statuses::taskStatus($request['status']) : ['Didn\'t start', 'danger', 'err'];
            $schedulerFresh = $this->schedulerFresh();
            $detail = match ($request['status']) {
                'pending' => $schedulerFresh ? ($running ? 'Starts after the running backup.' : 'Starts within a minute.') : $this->schedulerWaitLine(),
                'deferred' => $schedulerFresh ? Codes::error($request['error']) : $this->schedulerWaitLine(),
                'launching' => 'Starting.', 'running' => 'Running.',
                'expired' => 'Expired because the scheduler didn’t run in time.',
                default => Codes::error($request['error']),
            };
            $rows[] = ['__key' => 'request-' . $request['request_id'], 'kind' => 'request', 'request_id' => $request['request_id'],
                'created_at' => $request['created_at'], 'type' => Messages::type($request['mode'] ?: 'full-quiesced'), 'origin' => $request['scheduled'] ? 'Schedule' : 'Staff',
                'size' => null, 'size_label' => '—', 'status_label' => $label, 'status_color' => $color, 'status_tone' => $tone, 'detail' => $this->linkedNote($detail), 'location' => '—',
                'cancel_request' => in_array($request['status'], ['pending', 'deferred'], true) ? $request['request_id'] : null,
                'run_id' => null, 'run' => null];
        }
        foreach ($runs as $run) {
            if ($run['status'] === 'deleted' && !$showDeleted) { continue; }
            if (isset($updateModes[$run['mode']])) { $run['update_mode'] = $run['mode']; }
            [$label, $color, $tone] = Statuses::runStatus($run);
            $unchecked = $this->s3Unreachable();
            $tasks = $this->tasksFor($run['run_id']);
            // Deferred and cancelled uploads keep the error and finish time of their last attempt.
            $retested = $run['remote'] === 'failed' && $passedAt !== null && $passedAt > ($run['finished_at'] ?? INF)
                && !array_filter($tasks, static fn ($task) => $task['action'] === 'deliver' && !empty($task['error'])
                    && ($task['finished_at'] ?? INF) >= $passedAt);
            $detail = Statuses::runDetail($run + ['maintenance' => $this->overview()['maintenance'] ?? false,
                's3_unreachable' => $unchecked, 's3_retested' => $retested]);
            $cancel = $failed = null;
            $active = array_values(array_filter($tasks, static fn ($task) => in_array($task['status'], self::ACTIVE, true)));
            if ($active) {
                $task = $active[0];
                if ($task['action'] === 'deliver' && $task['status'] === 'deferred' && $task['error']) {
                    $detail = Codes::error($task['error']);
                }
                $detail = Statuses::taskProgress($task['action'], $task['status']) . ($detail ? ' ' . $detail : '');
                if (in_array($task['status'], ['pending', 'deferred'], true)) { $cancel = $task['request_id']; }
            } elseif (in_array($run['status'], ['ready', 'damaged'], true)) {
                // Only the newest finished task matters; a later success hides an older failure.
                $done = array_filter($tasks, static fn ($task) => in_array($task['status'], ['complete', 'failed'], true));
                usort($done, static fn ($a, $b) => $b['created_at'] <=> $a['created_at']);
                $note = ($done[0]['status'] ?? null) === 'failed' ? Statuses::failedTask($done[0], $run) : null;
                if ($note !== null && $done[0]['action'] === 'deliver') {
                    if ($unchecked || ($retested && Statuses::genericUploadError($done[0]['error']))) { $note = null; }
                }
                if ($note !== null) { [$detail, $failed] = [$note, $done[0]]; }
            }
            if ($unchecked && !$run['local'] && $run['in_s3']) { [$label, $color, $tone] = Statuses::S3_COPY['unknown']; }
            if ($run['remote'] === 'missing' && !$run['local'] && !$active && ($run['remote_checked_at'] ?? null)) { $detail = new HtmlString('Last checked ' . e($this->moment($run['remote_checked_at'])) . '.'); }
            // Use the flag saved at capture, even if the copy can't be checked now.
            // Keep storage and task problems on the same searchable status.
            $warning = !empty($run['pending_migrations']) ? Statuses::UNFINISHED_UPDATE : null;
            $detail = $this->linkedNote($detail);
            if ($warning && $tone === 'ok') {
                [$label, $color, $tone] = [$warning, 'warning', 'warn'];
            } elseif ($warning) {
                $detail = $detail ? new HtmlString(e($warning) . '. ' . e($detail)) : $warning;
            }
            $origin = $run['request_id'] && isset($scheduled[$run['request_id']]) ? ($scheduled[$run['request_id']] ? 'Schedule' : 'Staff') : null;
            $rows[] = ['__key' => $run['run_id'], 'kind' => 'run', 'request_id' => null, 'created_at' => $run['created_at'],
                'type' => Messages::type($run['mode']), 'origin' => $origin, 'size' => $run['size'], 'size_label' => Messages::bytes($run['size']), 'status_label' => $label, 'status_color' => $color, 'status_tone' => $tone,
                'detail' => $detail, 'warning' => $warning, 'location' => Statuses::location($run),
                'location_note' => $unchecked && $run['local'] && $run['in_s3'] ? Statuses::S3_COPY['unknown'][0] : null, 'cancel_request' => $cancel, 'failed_task' => $failed,
                'run_id' => $run['run_id'], 'run' => $run, 'cleanup' => in_array($run['run_id'], $skipped, true) ? 'Cleanup skipped' : null];
        }
        foreach ($this->overview()['unreadable'] ?? [] as $record) {
            $rows[] = self::unreadableHistoryRow($record['id'], null, $record['code'], $record['family'] === 'runs' ? 'Backup ID' : 'Task ID', '#setup');
        }
        usort($rows, static fn ($a, $b) => ($b['created_at'] ?? INF) <=> ($a['created_at'] ?? INF));
        return $rows;
    }

    /** A setting named in a note's next step links to where it is changed. */
    private function linkedNote(string|HtmlString|null $note): string|HtmlString|null
    {
        if (!is_string($note) || !str_contains($note, 'in Settings,')) { return $note; }
        $anchor = str_contains($note, 'Settings, This server') ? 'storage' : 's3';
        return new HtmlString(str_replace('in Settings,', 'in <a class="underline" href="' . e($this->settingsUrl($anchor)) . '">Settings</a>,', e($note)));
    }

    private function schedulerWaitLine(): \Illuminate\Support\HtmlString
    {
        $url = static::getUrl(['tab' => 'backups']) . '#setup';
        return Messages::schedulerWaitLine($url);
    }

    private function hasDeletedRuns(): bool
    {
        return ($this->overview()['recent_runs'] ?? []) !== []
            || array_filter($this->overview()['runs'], static fn ($run) => $run['status'] === 'deleted') !== [];
    }

    /** Select a page from live rows and terminal filenames before loading payloads. */
    private function historyPage(int $page, int $perPage, ?string $search, bool $ascending): LengthAwarePaginator
    {
        $recent = $this->showDeleted ? ($this->overview()['recent_runs'] ?? []) : [];
        $rows = $this->historyRows($this->showDeleted);
        $load = function (array $ids): array {
            $runs = [];
            foreach (array_chunk($ids, 100) as $chunk) {
                $result = Runtime::command(['history-page', 'runs', '--limit', '100', '--ids', implode(',', $chunk)], null, 20);
                $runs = array_merge($runs, $result['items'] ?? []);
            }
            return $runs;
        };
        // Explicit full-field searches keep their existing semantics. Ordinary
        // page reads only open the selected terminal payloads.
        if (trim($search ?? '') !== '' && $recent) {
            $rows = $this->historyRows($this->showDeleted, $load(array_column($recent, 'run_id')));
            $loaded = array_column($rows, null, '__key');
            foreach ($recent as $entry) {
                if (!isset($loaded[$entry['run_id']])) {
                    $rows[] = self::unreadableHistoryRow($entry['run_id'], $entry['created_at']);
                }
            }
            $recent = [];
        }
        $rows = HistorySearch::filter($rows, $search);
        foreach ($recent as $entry) {
            $rows[] = ['__key' => $entry['run_id'], 'created_at' => $entry['created_at'], 'history_pending' => true];
        }
        // An unreadable record has no time, and it stops new backups, so it comes first in either order.
        $first = $ascending ? -INF : INF;
        usort($rows, static fn ($a, $b) => (($b['created_at'] ?? $first) <=> ($a['created_at'] ?? $first)) ?: strcmp($b['__key'], $a['__key']));
        if ($ascending) { $rows = array_reverse($rows); }
        $total = count($rows);
        $rows = array_slice($rows, ($page - 1) * $perPage, $perPage);
        $ids = array_column(array_filter($rows, static fn ($row) => $row['history_pending'] ?? false), '__key');
        if ($ids) {
            $loaded = array_column($this->historyRows(true, $load($ids)), null, '__key');
            $rows = array_map(static fn ($row) => ($row['history_pending'] ?? false)
                ? ($loaded[$row['__key']] ?? self::unreadableHistoryRow($row['__key'], $row['created_at'])) : $row, $rows);
        }
        return new LengthAwarePaginator($rows, $total, $perPage, $page);
    }

    /** $fix is where the page already shows the reason and what to do. Without one, the note says it. */
    private static function unreadableHistoryRow(string $id, ?float $createdAt, string $code = 'state-unreadable', string $name = 'Backup ID', ?string $fix = null): array
    {
        return ['__key' => $id, 'kind' => 'history-error', 'run_id' => null, 'run' => null,
            'request_id' => null, 'created_at' => $createdAt, 'type' => 'Unknown', 'origin' => null,
            'status_label' => 'Unreadable', 'status_color' => 'danger', 'status_tone' => Sheet::tone('danger'), 'status_url' => $fix, 'detail' => new HtmlString(($fix ? '' : e(Codes::error($code)) . '<br>') . $name . ': ' . e($id)),
            'size' => null, 'size_label' => '—', 'location' => '—', 'cancel_request' => null];
    }

    public function table(Table $table): Table
    {
        $isRun = static fn (array $record) => $record['kind'] === 'run';
        return $table
            ->records(function (int|string $page, int|string $recordsPerPage, ?string $search, ?string $sortColumn = null, ?string $sortDirection = null) {
                $result = $this->historyPage(max(1, (int) $page), max(1, (int) $recordsPerPage), $search, $sortDirection === 'asc');
                // A failure explained above the list is still searchable. Keep separate task errors on the row.
                $failed = $this->failureInHeader();
                if (($failed['status'] ?? null) !== 'failed') { return $result; }
                return $result->through(static function ($row) use ($failed) {
                    if (($row['run_id'] ?? null) === $failed['run_id'] && !$row['failed_task'] && !$row['cancel_request']) { $row['detail'] = $row['warning']; }
                    return $row;
                });
            })
            ->paginated([5, 10, 25, 50, 100])->defaultPaginationPageOption(5)
            ->searchable()->searchPlaceholder('Search backups')
            ->recordClasses(fn (array $record) => ($record['run']['status'] ?? null) === 'running' ? 'backups-row-running' : null)
            ->columnManagerTriggerAction(fn (Action $action) => $action->label('Columns')->button())
            ->stackedOnMobile()
            // Merge, so the skin's shared table class set for every table stays.
            ->extraAttributes(['class' => 'backups-own-table backups-history', 'id' => 'history'], merge: true)
            ->headerActions($this->hasDeletedRuns() ? [
                Action::make('toggleDeleted')->label(fn () => $this->showDeleted ? 'Hide deleted' : 'Show deleted')->link()->color('gray')
                    ->action(function () { $this->showDeleted = !$this->showDeleted; $this->resetPage(); }),
            ] : [])
            ->columns([
                TextColumn::make('created_at')->label('Started')->visibleFrom('sm')->sortable()
                    ->formatStateUsing(fn ($state) => $this->moment($state)),
                // A phone shows one cell with everything a row says, and the row's buttons under it.
                TextColumn::make('phone')->label('')->hiddenFrom('sm')->weight('medium')
                    // A cell with no state shows no status or note either.
                    ->state(fn (array $record) => $record['created_at'] ?? '—')->formatStateUsing(fn (array $record) => $this->moment($record['created_at']))
                    ->description(fn (array $record) => view('backups::partials.phone-status', ['record' => $record])),
                TextColumn::make('type')->label('Type')->visibleFrom('sm')->toggleable(),
                TextColumn::make('status_label')->label('Status')->badge()->color(fn (array $record) => $record['status_color'])->url(fn (array $record) => $record['status_url'] ?? null)
                    ->description(fn (array $record) => $record['detail'])->wrap()
                    ->extraCellAttributes(fn (array $record) => ['data-backups-tone' => $record['status_tone']])->visibleFrom('sm')->toggleable(),
                TextColumn::make('location')->label('Where')->description(fn (array $record) => $record['location_note'] ?? null)->visibleFrom('sm')->toggleable(),
                TextColumn::make('size_label')->label('Size')->alignEnd()->extraCellAttributes(['class' => 'tabular-nums'])->visibleFrom('sm')->toggleable(),
                TextColumn::make('origin')->label('Started by')->visibleFrom('sm')->toggleable(isToggledHiddenByDefault: true),
            ])
            // Restore steps on every backup that can be restored, and at most one button for what the backup needs now.
            ->recordActions([
                $this->restoreStepsAction('restoreSteps')->icon('ri-history-line')->button()->outlined()->size(Size::Small)
                    ->visible(fn (array $record) => $isRun($record) && self::restorable($record['run'])),
                Action::make('prepareDownload')->label('Get from S3')->icon('ri-download-cloud-2-line')->button()->outlined()->size(Size::Small)->color('gray')
                    ->visible(fn (array $record) => $isRun($record) && $record['run']['download'] === 'retrieve'
                        && !$this->activeRequest('retrieve', $record['run_id']))
                    ->action(fn (array $record) => $this->getFromS3($record['run_id'])),
                Action::make('retryUpload')->label('Upload to S3')->icon('ri-upload-cloud-2-line')->button()->outlined()->size(Size::Small)->color('gray')
                    ->disabled(fn () => $this->s3Unreachable())->tooltip(fn () => $this->s3Unreachable() ? 'Test storage must pass first.' : null)
                    ->visible(fn (array $record) => $isRun($record) && ($record['run']['remote'] ?? null) === 'failed' && $record['run']['status'] === 'ready'
                        && $record['run']['local'] && $this->uploadsToS3() && !$this->activeRequest('deliver', $record['run_id']))
                    ->action(fn (array $record) => $this->queue('deliver', ['run_id' => $record['run_id']], 'Upload to S3 queued')),
                Action::make('verifyFirst')->label('Verify')->icon('ri-shield-check-line')->button()->outlined()->size(Size::Small)->color('gray')
                    ->tooltip('Checks the backup against its checksums.')
                    ->visible(fn (array $record) => $isRun($record) && self::verifiesOnRow($record['run']) && !$this->activeRequest('verify', $record['run_id']))
                    ->action(fn (array $record) => $this->queue('verify', ['run_id' => $record['run_id']], 'Verification queued')),
                Action::make('cancelQueued')->label('Cancel')->icon('ri-close-line')->button()->outlined()->size(Size::Small)->color('gray')
                    ->visible(fn (array $record) => $record['kind'] === 'request' && $record['cancel_request'] !== null)
                    ->requiresConfirmation()->modalHeading('Cancel this backup?')->modalDescription('It hasn\'t started. Scheduled backups still run.')
                    ->modalSubmitActionLabel('Cancel backup')->modalCancelActionLabel('Keep')
                    ->action(fn (array $record) => $this->callCancel($record['cancel_request'])),
                ActionGroup::make([
                    Action::make('details')->label('Details')->icon('ri-information-line')
                        ->visible(static fn (array $record) => $record['kind'] !== 'history-error')
                        ->modalHeading(fn (array $record) => $isRun($record) ? Messages::mode($record['run']['mode']) : 'Queued backup')
                        ->modalDescription(fn (array $record) => $this->detailsLine($record))
                        ->modalWidth('2xl')->modalSubmitAction(false)->modalCancelActionLabel('Close')
                        ->extraAttributes(['x-on:click.capture' => 'close()'])
                        ->extraModalFooterActions(fn (array $record) => $isRun($record) ? [
                            $this->downloadAction('detailsDownload', $record['run']),
                            $this->restoreStepsAction('detailsRestoreSteps')->visible(self::restorable($record['run'])),
                        ] : [])
                        ->extraModalWindowAttributes(['class' => 'backups-details'])
                        ->schema(fn (array $record) => $this->detailsRows($record)),
                    Action::make('download')->label('Download')->icon('ri-download-2-line')
                        ->url(fn (array $record) => static::downloadUrl($record['run_id']))
                        ->visible(fn (array $record) => $isRun($record) && $record['run']['download'] === 'ready'),
                    Action::make('verify')->label('Verify')->icon('ri-shield-check-line')
                        ->visible(fn (array $record) => $isRun($record) && self::verifiesInMenu($record['run']) && !$this->activeRequest('verify', $record['run_id']))
                        ->action(fn (array $record) => $this->queue('verify', ['run_id' => $record['run_id']], 'Verification queued')),
                    Action::make('copy')->label('Upload to S3')->icon('ri-upload-cloud-2-line')
                        // A new upload never replaces an encrypted copy, so it can't repair one or move one out of an old folder.
                        ->visible(fn (array $record) => $isRun($record) && $record['run']['status'] === 'ready' && !$record['run']['in_s3']
                            && !(in_array($record['run']['remote'], ['missing', 'damaged'], true) && ($record['run']['remote_format'] ?? null) !== 'plaintext-v1')
                            && !in_array($record['run']['remote'], ['failed', 'scope-changed'], true) && $this->uploadsToS3() && !$this->activeRequest('deliver', $record['run_id']))
                        ->disabled(fn () => $this->s3Unreachable())
                        ->action(fn (array $record) => $this->queue('deliver', ['run_id' => $record['run_id']], 'Upload to S3 queued')),
                    Action::make('cancelTask')->label(fn (array $record) => 'Cancel ' . strtolower($this->pendingTaskLabel($record)))->icon('ri-close-circle-line')
                        ->visible(fn (array $record) => $isRun($record) && $record['cancel_request'] !== null)
                        ->requiresConfirmation()->modalHeading(fn (array $record) => 'Cancel ' . strtolower($this->pendingTaskLabel($record)) . '?')->modalDescription('It hasn\'t started.')
                        ->modalSubmitActionLabel('Cancel task')->modalCancelActionLabel('Keep')
                        ->action(fn (array $record) => $this->callCancel($record['cancel_request'])),
                    Action::make('delete')->label('Delete')->icon('ri-delete-bin-line')->color('danger')
                        ->visible(fn (array $record) => $isRun($record) && in_array($record['run']['status'], ['ready', 'damaged', 'delete-interrupted'], true)
                            && !$this->activeRequest('delete', $record['run_id']))
                        // A plain form dialog, not Filament's centered confirmation with its warning icon.
                        ->modalWidth('lg')->modalAlignment(Alignment::Start)->modalFooterActionsAlignment(Alignment::End)
                        ->modalHeading('Delete this backup?')
                        ->modalDescription(fn (array $record) => $this->backupLine($record))
                        ->fillForm(fn (array $record) => ['location' => $this->defaultDeletionLocation($record)])
                        ->schema(fn (array $record) => [
                            // A choice appears only when the backup is in more than one place.
                            Radio::make('location')->label('Delete from')->required()->live()
                                ->options($places = $this->deletionPlaces($record['run']))
                                ->descriptions($this->newestInS3($record['run_id']) ? array_map(Sheet::reason(...), $this->deletionNotes($record['run'])) : $this->deletionNotes($record['run']))
                                ->disableOptionWhen(fn (string $value) => $value !== 'local' && $this->newestInS3($record['run_id']))
                                ->visible(count($places) > 1)
                                ->rule('in:all,local,s3'),
                            Text::make($this->deletionNotes($record['run'])[array_key_first($places)])->visible(count($places) === 1),
                            Callout::make('Can\'t delete')->danger()
                                ->description(fn () => Codes::error($this->deletePreview($record['run_id'], $this->currentDeletionLocation($record))['refusal'], $record['run']['update_mode'] ?? null))
                                ->visible(fn () => (bool) $this->deletePreview($record['run_id'], $this->currentDeletionLocation($record))['refusal']),
                            Text::make('This can\'t be undone.'),
                        ])
                        ->modalSubmitAction(fn (Action $action, array $record) => $this->deletePreview($record['run_id'], $this->currentDeletionLocation($record))['refusal'] ? false : $action)
                        ->modalSubmitActionLabel('Delete backup')->modalCancelActionLabel('Keep')
                        ->action(fn (array $record, array $data) => $this->queue('delete', ['run_id' => $record['run_id'], 'location' => $data['location'] ?? $this->defaultDeletionLocation($record), 'execute' => true], 'Deletion queued')),
                ])->label('More actions')->icon('ri-more-2-fill')->color('gray')->tooltip('More actions'),
            ])
            ->emptyStateIcon('ri-save-line')
            ->emptyStateHeading(fn () => filled($this->getTableSearch()) ? 'No matching backups.' : 'No backups yet')
            ->emptyStateDescription(fn () => filled($this->getTableSearch()) ? 'Try another backup ID, type, status or location.' : null);
    }

    /** Ready or damaged copies without Download or Get from S3 use row Verify. */
    private static function verifiesOnRow(array $run): bool
    {
        return in_array($run['status'], ['ready', 'damaged'], true) && !in_array($run['download'], ['ready', 'retrieve'], true);
    }

    /** The remaining ready or damaged copies use menu Verify, never both. */
    private static function verifiesInMenu(array $run): bool
    {
        return in_array($run['status'], ['ready', 'damaged'], true) && !self::verifiesOnRow($run);
    }

    private function pendingTaskLabel(array $record): string
    {
        foreach ($this->tasksFor($record['run_id'] ?? '') as $task) {
            if ($task['request_id'] === $record['cancel_request']) { return Statuses::TASKS[$task['action']] ?? 'Task'; }
        }
        return 'Task';
    }

    private function callCancel(string $requestId): void
    {
        $this->authorizeAction();
        try {
            Runtime::command(['requests', 'cancel', $requestId]);
            $this->overviewCache = null;
            Notification::make()->title('Task cancelled')->success()->send();
        } catch (\Throwable $error) {
            Notification::make()->title('Task not cancelled')->danger()->body(Codes::error($error->getMessage()))->send();
        }
    }

    private function defaultDeletionLocation(array $record): string
    {
        return $record['run']['local'] && $record['run']['s3_usable'] && !$this->newestInS3($record['run_id']) ? 'all' : ($record['run']['local'] ? 'local' : 's3');
    }

    private function currentDeletionLocation(array $record): string
    {
        // getData() is populated only after submission. The original mounted
        // action owns the live radio state; the injected footer action does not.
        $location = $this->getMountedAction()?->getRawData()['location'] ?? $this->defaultDeletionLocation($record);
        return in_array($location, ['local', 's3', 'all'], true) ? $location : 'invalid';
    }

    private function deletePreview(string $runId, string $location = 'all'): array
    {
        $key = $runId . ':' . $location;
        if (isset($this->deletePreviews[$key])) { return $this->deletePreviews[$key]; }
        try {
            $preview = Runtime::command(['delete', $runId, '--location', $location], null, 20);
        } catch (\Throwable $error) {
            $preview = ['refusal' => $error instanceof \RuntimeException ? $error->getMessage() : 'engine-unavailable', 'local_copy' => false, 'remote_copy' => null, 'survivors' => []];
        }
        return $this->deletePreviews[$key] = $preview;
    }

    /** @return array<string, string> Where this backup can be deleted from. */
    private function deletionPlaces(array $run): array
    {
        return array_filter([
            'local' => $run['local'] ? ($run['in_s3'] ? 'This server only' : 'This server') : null,
            'all' => $run['local'] && $run['in_s3'] ? 'This server and S3' : null,
            's3' => !$run['local'] || $run['in_s3'] ? ($run['local'] ? 'S3 only' : 'S3') : null,
        ]);
    }

    /** What each choice leaves behind. */
    private function deletionNotes(array $run): array
    {
        $versions = 'If the bucket keeps old versions, they stay there.';
        $kept = $this->newestInS3($run['run_id']) ? Codes::error('delete-latest-remote-copy', $run['update_mode'] ?? null) : null;
        return array_intersect_key(['local' => $run['in_s3'] ? 'The S3 copy stays.' : 'Deletes the only copy of this backup.', 'all' => $kept ?? $versions,
            's3' => $kept ?? ($run['local'] ? 'The copy on this server stays. ' : 'Deletes the only copy of this backup. ') . $versions], $this->deletionPlaces($run));
    }

    /** The engine never deletes the newest copy in S3. */
    private function newestInS3(string $runId): bool { return ($this->overview()['latest_s3'] ?? null) === $runId; }

    /** "Full backup, Dec 28, 2026, 3:00 AM UTC, 154 MiB" under a dialog's title. */
    private function backupLine(array $record): HtmlString
    {
        return new HtmlString(e(Messages::mode($record['run']['mode'])) . ', ' . e($this->moment($record['created_at'])) . ($record['run']['size'] === null ? '' : ', ' . e(Messages::bytes($record['run']['size']))));
    }

    /** The status line under a backup's title. What went wrong has its own row, so only progress gets a sentence. */
    private function detailsLine(array $record): Htmlable
    {
        $quiet = $record['run'] !== null && ($this->failureCode($record) !== null || $record['status_color'] === 'success');
        return Head::line($record['status_label'], $record['status_color'], $quiet ? null : $record['detail']);
    }

    private function failureCode(array $record): ?string
    {
        $run = $record['run'];
        return $record['failed_task']['error'] ?? $run['delete_error'] ?? $run['error'] ?? $run['verification_error'] ?? $run['delivery_error'] ?? $run['remote_error'] ?? $run['retention_error'] ?? null;
    }

    /** What cleanup does to the copy in one place, by the saved limits. */
    private function keepLine(array $run, bool $s3): string
    {
        $values = $this->formValues();
        $kind = self::KINDS[$run['mode']];
        $type = strtolower(Messages::type($run['mode']));
        $automatic = $values['automatic_retention'] ?? true;
        $keepsHere = $values['keep_local'] ?? true;
        $local = (int) ($values['retention_keep_' . $kind] ?? 0);
        $limit = static fn (string $rule) => $rule . ($automatic ? '' : ', when you run cleanup');
        if (!$s3) {
            // With Keep backups here off no limit applies: a copy goes once its S3 copy is proven.
            return match (true) {
                $keepsHere => ($run['awaits_upload'] ?? false) ? Messages::WAIT_FOR_UPLOAD : $limit(Messages::deletedAfter($local, $type)),
                !$automatic && $run['s3_usable'] => Messages::VERIFY_BEFORE_CLEANUP,
                default => Messages::WAIT_FOR_S3,
            };
        }
        return match ($values['s3_retention_policy_' . $kind] ?? 'local-count') {
            'count' => $limit(Messages::deletedAfter((int) ($values['s3_retention_keep_' . $kind] ?? 0), $type)),
            'age' => $limit('Deleted ' . (int) ($values['s3_retention_days_' . $kind] ?? 0) . ' days after it was made'),
            'keep-all' => 'Kept. Cleanup never deletes it',
            default => $limit(Messages::deletedAfter($local, $type)),
        };
    }

    /** "41 seconds" between start and finish, or null when the finish wasn't recorded. */
    private function took(array $run): ?string
    {
        if (($run['finished_at'] ?? null) === null || $run['created_at'] === null) { return null; }
        return Messages::duration($run['finished_at'] - $run['created_at']);
    }

    /** One list: what went wrong and what to do first, then when, where and how it was checked. */
    private function detailsRows(array $record): array
    {
        $row = static fn (string $name, string $label, string|HtmlString|null $value, string|HtmlString|null $below = null, array $actions = []) => Sheet::row(
            TextEntry::make('d_' . $name)->label($label)->state($value)->belowContent(blank($below) ? [] : [Text::make($below)]), $actions);
        $mono = fn (string $name, string $label, string $value) => Sheet::row(
            TextEntry::make('d_' . $name)->label($label)->state($value)->fontFamily(FontFamily::Mono),
            [$this->copyAction('copyDetails_' . $name, 'Copy', $value)->extraAttributes(['aria-label' => 'Copy ' . lcfirst($label)])]);
        if ($record['kind'] !== 'run') {
            return [$row('created', 'Queued', $this->moment($record['created_at'])), $row('type', 'Type', $record['type']),
                $row('origin', 'Started by', $record['origin']), $mono('task', 'Task ID', $record['request_id'])];
        }
        $run = $record['run'];
        $code = $this->failureCode($record);
        [$reason, $next] = Codes::reasonAndNext($code, $run['update_mode'] ?? null);
        $action = $code ? (Readiness::readinessItem($code, [], $this->readinessContext())['action'] ?? null) : null;
        $stopped = in_array($run['status'], ['failed', 'interrupted', 'attention'], true);
        $took = $this->took($run);
        $kept = !$stopped && $run['status'] !== 'running' && $run['status'] !== 'deleted';
        $format = Statuses::remoteFormat($run['remote_format'] ?? null, $run['key_short'] ?? null);
        [$s3, $below] = match (true) {
            $run['in_s3'] && $this->s3Unreachable() => ['Unchecked', null],
            $run['s3_usable'] => ['Yes' . ($format ? ', ' . lcfirst($format) : ''), ($run['remote_checked_at'] ? 'Checked ' . $this->ago($run['remote_checked_at']) . '. ' : '') . $this->keepLine($run, true)],
            $run['remote'] === 'failed' => ['No, the upload failed', null],
            $run['remote'] !== 'none' => [Statuses::s3State($run), Statuses::runDetail(['local' => false, 'delete_error' => null] + $run)],
            $this->uploadsToS3() => ['Not uploaded yet', null],
            default => ['Off', null],
        };
        $rows = [];
        if ($code !== null) {
            $rows[] = $row('reason', 'What went wrong', $reason);
            $rows[] = $row('next', 'What to do', $next ?? 'Run paymenter_backups overview --offline on the server (Help, Command line).', null,
                $action && $action['kind'] === 'settings' ? [$this->link('detailsFix', $action['label'], $this->settingsUrl($action['target'] ?? 'settings'))] : []);
        }
        if ($stopped) { $rows[] = $row('kept', 'Kept', 'Nothing. There is no file to restore.'); }
        $rows[] = $row('created', 'Started', $this->moment($run['created_at']), $took === null ? null : ($stopped ? 'Stopped after ' : 'Took ') . $took);
        $rows[] = $row('origin', 'Started by', $record['origin'] ?? 'Not recorded');
        if ($kept) {
            $rows[] = $row('size', 'Size', Messages::bytes($run['size']));
            $rows[] = $row('local', 'On this server', $run['local'] ? 'Yes, not encrypted' : 'No', match (true) {
                !$run['local'] => null,
                // Cleanup leaves a fetched copy alone until then, whatever the limits say.
                ($run['local_download_until'] ?? 0) > time() => new HtmlString('Fetched from S3. Kept here until ' . e($this->moment($run['local_download_until']))),
                default => $this->keepLine($run, false),
            });
            $rows[] = $row('s3', 'In S3', $s3, $below, $run['remote'] === 'none' && !$this->uploadsToS3() ? [$this->link('detailsSetUpS3', 'Set up S3', $this->settingsUrl('s3'))] : []);
            $rows[] = $row('verified', 'Last verified', $run['verified_at'] ? $this->moment($run['verified_at']) : 'Not verified yet',
                $run['verified_at'] ? 'The file matched its checksums. That isn\'t a test restore.' : 'Verify checks the file against its checksums.', [
                Action::make('detailsVerify')->label('Verify')->button()->outlined()->size(Size::Small)->color('gray')
                    ->visible((self::verifiesOnRow($run) || self::verifiesInMenu($run)) && !$this->activeRequest('verify', $run['run_id']))
                    ->action(fn () => $this->queue('verify', ['run_id' => $run['run_id']], 'Verification queued'))]);
        }
        $rows[] = $mono('id', 'Backup ID', $run['run_id']);
        if ($code !== null) { $rows[] = $mono('code', 'Error code', $code); }
        return $rows;
    }

    private function downloadAction(string $name, array $run): Action
    {
        return Action::make($name)->label('Download')->icon('ri-download-2-line')->color('gray')
            ->visible($run['download'] === 'ready')->url($run['download'] === 'ready' ? static::downloadUrl($run['run_id']) : null);
    }

    private function getFromS3(string $runId): void
    {
        $this->queue('retrieve', ['run_id' => $runId], 'Get from S3 queued',
            'Copying it from S3 to this server. ' . $this->startLine() . ' It stays here for 24 hours.');
    }
}
