<?php
namespace Paymenter\Extensions\Others\Backups\Admin\Pages\Concerns;

use Filament\Actions\Action;
use Filament\Forms\Components\Select;
use Filament\Notifications\Notification;
use Filament\Schemas\Components\Callout;
use Filament\Schemas\Components\Text;
use Filament\Schemas\Components\Utilities\Get;
use Filament\Support\Enums\Alignment;
use Illuminate\Support\Facades\Auth;
use Paymenter\Extensions\Others\Backups\Messages;
use Paymenter\Extensions\Others\Backups\Runtime;

trait QueuesBackupActions
{
    /** One sentence about when queued work starts. Promises a minute only while the cron job checks in and nothing else is running. */
    private function startLine(): string
    {
        if (!$this->schedulerFresh()) {
            return $this->lastScheduledTick() ? 'Starts when Paymenter\'s cron job runs again (last run ' . $this->ago($this->lastScheduledTick()) . ').' : 'Starts once Paymenter\'s cron job is added and runs.';
        }
        return $this->hasActiveWork() ? 'Starts after the current task finishes.' : 'Starts within a minute.';
    }

    /** Queue one durable request. The scheduler tick does the work. */
    private function queue(string $action, array $arguments, string $title, ?string $body = null): bool
    {
        $this->authorizeAction();
        $arguments['actor'] = (int) Auth::id();
        $start = $this->startLine();
        try {
            Runtime::command(['requests', 'create', '--action', $action], $arguments);
        } catch (\Throwable $error) {
            Notification::make()->title(str_replace(' queued', ' not queued', $title))->danger()->body(Messages::error($error instanceof \RuntimeException ? $error->getMessage() : 'engine-unavailable'))->send();
            return false;
        }
        $this->overviewCache = null;
        $notification = Notification::make()->title($title)->success();
        $notice = $body ?? $start;
        if ($notice !== '') { $notification->body($notice); }
        $notification->send();
        return true;
    }

    protected function getHeaderActions(): array
    {
        return [$this->createBackupAction()->extraAttributes(['x-cloak' => true, 'x-show' => "backupsTab === 'backups'"])];
    }

    /** A type that can start now, database first because it never takes the site offline. */
    private function preferredMode(): string
    {
        foreach (['full-quiesced', 'database-online'] as $mode) {
            if (($this->scheduleFor($mode)['frequency'] ?? 'off') !== 'off' && $this->blockers($mode) === []) { return $mode; }
        }
        foreach (['database-online', 'full-quiesced'] as $mode) {
            if ($this->blockers($mode) === []) { return $mode; }
        }
        return 'database-online';
    }

    public function createBackupAction(): Action
    {
        $blockedTitle = fn () => match (true) {
            $this->nothingCanStart() => 'Backups aren\'t ready',
            $this->blockers('full-quiesced') !== [] => 'Full backups aren\'t ready',
            default => 'Database backups aren\'t ready',
        };
        $blockedText = function () {
            $modes = $this->nothingCanStart() ? ['database-online', 'full-quiesced'] : [$this->blockers('full-quiesced') !== [] ? 'full-quiesced' : 'database-online'];
            $titles = [];
            foreach ($modes as $mode) { foreach ($this->blockers($mode) as $item) { $titles[$item['title']] = true; } }
            return implode('. ', array_keys($titles)) . '.';
        };
        $base = [
            'full-quiesced' => 'The database and all Paymenter files, except logs, cache and sessions. The site stays online.',
            'database-online' => 'The database only. The site stays online.',
        ];
        return Action::make('createBackup')->label('Create backup')->icon('ri-add-line')
            ->modalHeading('Create backup')->modalWidth('lg')->modalFooterActionsAlignment(Alignment::End)
            ->fillForm(fn () => ['mode' => $this->preferredMode()])
            ->schema([
                Select::make('mode')->label('Type')->required()->live()->selectablePlaceholder(false)
                    ->options(Messages::MODES)
                    ->helperText(fn (Get $get) => isset($base[$get('mode')]) ? $base[$get('mode')] . ($this->blockers($get('mode')) !== [] ? ' Not ready yet.' : '') : null)
                    // A type that cannot start is shown but not selectable; the callout says why.
                    ->disableOptionWhen(fn (string $value) => !$this->nothingCanStart() && $this->blockers($value) !== []),
                Callout::make($blockedTitle)->warning()
                    ->description($blockedText)
                    ->actions([$this->link('createBackupSetup', 'See what\'s needed', static::getUrl(['tab' => 'backups']) . '#setup')])
                    ->visible(fn () => $this->blockers('full-quiesced') !== [] || $this->blockers('database-online') !== []),
                Callout::make(fn () => $this->cleanupWarning())->warning()
                    ->actions([$this->link('createBackupLimits', 'Go to Settings', $this->settingsUrl('storage'))])
                    ->visible(fn () => !$this->nothingCanStart() && $this->cleanupWarning() !== null),
                Text::make(fn (Get $get) => ($this->createInfoLine($get('mode')) ?? $this->startLine()) . ' You can leave this page.')->color('gray')
                    ->visible(fn () => !$this->nothingCanStart()),
            ])
            ->modalSubmitAction(fn (Action $action) => $this->nothingCanStart() ? false : $action)
            ->modalSubmitActionLabel('Create backup')
            ->modalCancelActionLabel(fn () => $this->nothingCanStart() ? 'Close' : 'Cancel')
            ->action(function (array $data, Action $action) {
                $mode = in_array($data['mode'] ?? null, array_keys(self::KINDS), true) ? $data['mode'] : null;
                if ($mode === null || ($items = $this->blockers($mode)) !== []) {
                    $reason = isset($items) && $items ? implode('. ', array_map(static fn ($item) => $item['title'], $items)) . '.' : 'Choose a backup type that\'s ready.';
                    Notification::make()->title('Backup not queued')->danger()->body($reason)->send();
                    $action->halt();
                }
                if (!$this->queue('run', ['mode' => $mode], 'Backup queued', $this->schedulerFresh() ? null : '')) { $action->halt(); }
            });
    }

    /** What automatic cleanup may delete when a new backup runs, by the saved limits. Null when it can delete nothing. */
    private function cleanupWarning(): ?string
    {
        $saved = $this->formValues();
        if (!$saved['automatic_retention']) { return null; }
        $s3 = $saved['upload_s3'] && [$saved['s3_retention_policy_full'], $saved['s3_retention_policy_database']] !== ['keep-all', 'keep-all'];
        if ($saved['keep_local']) {
            return 'This run can delete older backups beyond the newest ' . $saved['retention_keep_full'] . ' full and ' . $saved['retention_keep_database'] . ' database backups'
                . ($s3 ? ' on this server. It can also delete older backups in S3 under your S3 rules.' : '.');
        }
        // Copies from when this server kept backups go too, even the newest, once their S3 copy is proven. An unknown count warns.
        $copies = $this->retentionPending()['local'] !== 0 ? 'delete copies on this server once they are verified in S3.' : null;
        if (!$s3) { return $copies === null ? null : 'This run can ' . $copies; }
        return 'This run can delete older backups under your S3 rules.' . ($copies === null ? '' : ' It can also ' . $copies);
    }

    /** At most one line about when a new backup starts. */
    private function createInfoLine(?string $mode): ?string
    {
        $mode = in_array($mode, array_keys(self::KINDS), true) ? $mode : 'database-online';
        if ($request = $this->activeRequest('run')) { return 'A ' . strtolower(Messages::mode($request['mode'] ?: $mode)) . ' is already queued.'; }
        if (!$this->schedulerFresh()) {
            return $this->lastScheduledTick() ? 'It waits for Paymenter\'s cron job, which last ran ' . $this->ago($this->lastScheduledTick()) . '.' : 'It waits for Paymenter\'s cron job, which hasn\'t run yet.';
        }
        return $this->typeState($mode)['wait'];
    }

    public function testStorageAction(): Action
    {
        return Action::make('testStorage')->label('Test storage')->color('gray')
            ->disabled(fn () => $this->activeRequest('destination-test') !== null)
            ->tooltip(fn () => $this->activeRequest('destination-test') ? null : 'Writes, reads and deletes a small test file in ' . ($this->uploadsToS3() ? 'the S3 bucket' . (filled($this->storage()['s3_bucket'] ?? null) ? ' ' . $this->storage()['s3_bucket'] : '') : 'the backup folder') . '.')
            ->action(fn () => $this->queue('destination-test', [], 'Storage test queued'));
    }

    /** Backups that cleanup would delete now, per place, from the engine. Null when it couldn't count them, such as while
     * another task holds the lock.
     * @return array{local: ?int, s3: ?int} */
    private function retentionPending(): array
    {
        $pending = $this->configuration()['retention']['pending'] ?? [];
        $count = static function (string $place) use ($pending): ?int {
            $counts = [$pending['full'][$place] ?? null, $pending['database'][$place] ?? null];
            return in_array(null, $counts, true) ? null : (int) array_sum($counts);
        };
        return ['local' => $count('local'), 's3' => $count('s3')];
    }

    private function cleanupError(): ?string { return $this->configuration()['retention']['last_apply']['error'] ?? null; }

    /** A failed cleanup can run again with nothing left to delete, because only a run that works ends the failure. */
    private function cleanupUseful(): bool { return array_sum($this->retentionPending()) > 0 || $this->cleanupError() !== null; }

    public function applyRetentionAction(): Action
    {
        $count = static fn (int $n) => $n . ($n === 1 ? ' backup' : ' backups');
        return Action::make('applyRetention')->label('Run cleanup')->color('gray')
            ->disabled(fn () => !$this->cleanupUseful())
            ->requiresConfirmation()->modalHeading('Run cleanup?')
            ->modalDescription(function () use ($count) {
                $pending = $this->retentionPending();
                $places = array_filter([$pending['local'] ? $count($pending['local']) . ' on this server' : null, $pending['s3'] ? $count($pending['s3']) . ' in S3' : null]);
                return ($places ? 'Deletes ' . implode(' and ', $places) . '. ' : '') . 'The newest verified backup of each type ' . implode(' and ', $this->keepPlaces()) . ' is always kept.';
            })
            ->modalSubmitActionLabel('Delete old backups')
            ->action(function () {
                if (!$this->cleanupUseful()) { return; }
                $this->queue('retention', ['execute' => true], 'Cleanup queued');
            });
    }
}
