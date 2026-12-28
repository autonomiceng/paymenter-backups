<?php
namespace Paymenter\Extensions\Others\Backups\Admin\Pages\Concerns;

use Filament\Actions\Action;
use Filament\Forms\Components\Radio;
use Filament\Infolists\Components\TextEntry;
use Filament\Notifications\Notification;
use Filament\Schemas\Components\Actions;
use Filament\Schemas\Components\Group;
use Filament\Schemas\Components\Utilities\Get;
use Filament\Support\Enums\Alignment;
use Filament\Support\Enums\Size;
use Illuminate\Support\Facades\Auth;
use Paymenter\Extensions\Others\Backups\Messages;
use Paymenter\Extensions\Others\Backups\Messages\Codes;
use Paymenter\Extensions\Others\Backups\Panel\Support\Sheet;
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
            Notification::make()->title(str_replace(' queued', ' not queued', $title))->danger()->body(Codes::error($error instanceof \RuntimeException ? $error->getMessage() : 'engine-unavailable'))->send();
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
        // With no answer from the engine nothing can start, and the page says what to fix instead.
        return [$this->createBackupAction()->visible(fn () => $this->readable())->extraAttributes(['x-cloak' => true, 'x-show' => "backupsTab === 'backups'"])];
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
        $why = fn (string $mode) => implode('. ', array_unique(array_column($this->blockers($mode), 'title'))) . '.';
        return Action::make('createBackup')->label('Create backup')->icon('ri-add-line')
            ->modalHeading('Create backup')->modalWidth('lg')->modalFooterActionsAlignment(Alignment::End)
            ->fillForm(fn () => ['mode' => $this->preferredMode()])
            ->schema([
                Radio::make('mode')->hiddenLabel()->required()->live()->options(Messages::MODES)
                    ->descriptions(fn () => array_map(fn (string $mode) => $this->blockers($mode) === [] ? Messages::RESTORES[$mode] : Sheet::reason('Can\'t run yet. ' . $why($mode)),
                        ['full-quiesced' => 'full-quiesced', 'database-online' => 'database-online']))
                    ->disableOptionWhen(fn (string $value) => $this->blockers($value) !== []),
                Actions::make([$this->link('createBackupSetup', 'See what\'s needed', static::getUrl(['tab' => 'backups']) . '#setup')])
                    ->visible(fn () => $this->blockers('full-quiesced') !== [] || $this->blockers('database-online') !== []),
                Group::make([
                    Sheet::row(TextEntry::make('create_to')->label('Goes to')->state(fn () => $this->goesTo())),
                    Sheet::row(TextEntry::make('create_deletes')->label('Also deletes')->state(fn () => $this->cleanupWarning())),
                    Sheet::row(TextEntry::make('create_starts')->label('Starts')
                        ->state(fn (Get $get) => ucfirst(preg_replace('/^Starts /', '', $this->createInfoLine($get('mode')) ?? $this->startLine())) . ' The site stays online, and you can leave this page.')),
                ])->dense()->extraAttributes(['class' => 'backups-facts'])->visible(fn () => !$this->nothingCanStart()),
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
            return Messages::localCleanupWarning($saved['retention_keep_full'], $saved['retention_keep_database'], $s3);
        }
        // An unknown count also warrants a warning about copies left on this server.
        $copies = $this->retentionPending()['local'] !== 0;
        return $s3 || $copies ? Messages::s3CleanupWarning($s3, $copies) : null;
    }

    private function goesTo(): string
    {
        $here = $this->storage()['keep_local'] ?? true;
        if (!$this->uploadsToS3()) { return 'This server only'; }
        $s3 = 'S3 (' . (($this->encryption()['enabled'] ?? false) ? 'encrypted' : 'not encrypted') . ')';
        return $this->pendingKeyShort() !== null && $this->keyState() !== 'active' ? 'This server. Uploads to S3 wait for the recovery key' : ($here ? 'This server, then ' . $s3 : $s3);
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
        return Action::make('testStorage')->label('Test storage')->color('gray')->button()->outlined()->size(Size::Small)
            ->disabled(fn () => $this->activeRequest('destination-test') !== null)
            ->tooltip(fn () => $this->activeRequest('destination-test') ? null :
                Messages::storageTestHint($this->uploadsToS3(), $this->storage()['s3_bucket'] ?? null))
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
        return Action::make('applyRetention')->label('Run cleanup')->color('gray')->button()->outlined()->size(Size::Small)
            ->disabled(fn () => !$this->cleanupUseful())
            ->requiresConfirmation()->modalHeading('Run cleanup?')
            ->modalDescription(fn () => Messages::cleanupConfirmation($this->retentionPending(), $this->keepPlaces()))
            ->modalSubmitActionLabel('Delete old backups')
            ->action(function () {
                if (!$this->cleanupUseful()) { return; }
                $this->queue('retention', ['execute' => true], 'Cleanup queued');
            });
    }
}
