<?php
namespace Paymenter\Extensions\Others\Backups\Admin\Pages\Concerns;

use Filament\Actions\Action;
use Filament\Infolists\Components\TextEntry;
use Filament\Schemas\Components\Actions;
use Filament\Schemas\Components\Component;
use Filament\Schemas\Components\Group;
use Filament\Schemas\Components\Section;
use Filament\Schemas\Components\Text;
use Filament\Support\Enums\Size;
use Illuminate\Support\HtmlString;
use Paymenter\Extensions\Others\Backups\Messages;
use Paymenter\Extensions\Others\Backups\Messages\Codes;
use Paymenter\Extensions\Others\Backups\Panel\Support\Sheet;

/** Restore steps for one backup: the same steps, in the same order, as docs/RECOVERY.md, with this shop's paths. */
trait BuildsRestoreSteps
{
    private const COPY = '/srv/paymenter-copy';

    private static function restorable(array $run): bool { return $run['status'] === 'ready' && in_array($run['download'], ['ready', 'retrieve'], true); }

    private function restoreStepsAction(string $name): Action
    {
        $title = static fn (array $record) => !empty($record['run']['pending_migrations']) ? 'Inspect backup' : 'Restore steps';
        return Action::make($name)->label($title)->color('gray')
            ->modalHeading($title)->modalDescription(fn (array $record) => $this->backupLine($record))
            ->modalWidth('2xl')->modalAutofocus(false)->modalSubmitAction(false)->modalCancelActionLabel('Close')
            ->schema(fn (array $record) => $this->restoreSteps($record['run']))
            ->extraModalFooterActions([$this->link($name . 'Guide', 'Restore guide', Messages::RESTORE_GUIDE)->openUrlInNewTab()]);
    }

    private function restoreSteps(array $run): array
    {
        [$full, $database, $note] = $run['mode'] === 'database-online' ? $this->backupsFor($run) : [$run, null, null];
        $pending = !empty($run['pending_migrations']);
        $intro = $pending ? [
            Text::make('This backup was made during an update. Don’t use it to reopen the shop.')->color('warning'),
            Text::make('To undo the update, choose the verified full backup made just before it.')->color('neutral'),
        ] : [Text::make('To undo an update, use only the full backup made just before it.')->color('neutral')];
        if ($note !== null) { $intro[] = Text::make($note)->color('neutral'); }
        if ($full === null) { return $intro; }
        $steps = [];
        $php = self::shell($this->binary('php', PHP_BINDIR . '/php'));
        $restore = self::shell($this->binary('python', '/usr/bin/python3')) . ' -I ' . self::shell(dirname(__DIR__, 3) . '/runtime/restore.py');
        $copy = self::COPY . '/app';
        $number = 0;
        $step = static function (string $title, string $text, array $content = []) use (&$number): Component {
            return Group::make([Text::make(new HtmlString('<strong>' . ++$number . '. ' . e($title) . '</strong> ' . $text))->color('neutral'), ...$content])->dense();
        };
        if (!$pending) { $steps[] = Text::make('The closed copy cannot charge customers or renew services.')->color('neutral'); }
        if ($database !== null) {
            $steps[] = $step('Get both backups onto this server.', 'A database backup needs Paymenter\'s files from a full one.',
                [$this->restoreFile('This database backup', $database), $this->restoreFile('Earlier full backup', $full)]);
        } elseif (!$full['local']) {
            $steps[] = $step('Get the backup onto this server.', '', [$this->restoreFile('This full backup', $full)]);
        }
        $steps = [...$steps,
            $step('Create a new, empty database', 'for this copy only, with its own user, and a folder for the copy. As root:', [$this->command('install -d -o ' . self::shell($this->siteUser()) . ' -g ' . self::shell($this->siteGroup()) . ' ' . self::COPY)]),
            $step('Make the copy.', 'Run this on the server as ' . e($this->siteUser()) . '. It checks the backup, then asks for the new database.'
                . ($pending ? '' : ' Check the newest order and invoice, then keep the private link for step ' . ($number + 4) . '.'), [
                $this->command($restore . " \\\n  " . self::shell($this->backupPath($full)) . " \\\n" . ($database ? '  --database ' . self::shell($this->backupPath($database)) . " \\\n" : '')
                    . '  --php ' . $php . " \\\n  --to " . $copy)]),
        ];
        if (!$pending) {
            $steps = [...$steps,
                $step('Close the shop.', 'This page closes too, so open ' . $this->guideLink('part 3 of the restore guide', '#3-make-it-the-shop') . ' first and go on from there. Also stop the shop\'s cron job and queue worker.', [$this->command($php . ' ' . self::shell(base_path('artisan')) . ' down')]),
                $step('Check for settings outside .env.', 'If PHP-FPM, a service or a container sets DB_ values, APP_KEY, or the cache, session or queue driver, remove them for the copy. They win over its .env.'),
                $step('Give the copy its settings:', '', [
                    $this->command('mv ' . $copy . '.env ' . $copy . '/.env'),
                    Text::make('Then point the shop\'s web address at ' . $copy . '/public. It stays in maintenance mode: sign in with the private link from step ' . ($number - 2)
                        . '. In Backups, Settings, the data folder must be ' . $copy . '-backups-private. If it isn\'t, stop.')->color('neutral')]),
                $step('Account for what came later.', 'The copy ends at ' . e($this->moment(($database ?? $full)['created_at'])) . '. Keep the shop closed, with no cron job or queue worker, '
                    . 'until you have accounted for every order, payment, refund, cancellation and renewal since shortly before then. Compare each with the copy first, and add only what is missing. '
                    . 'If you can\'t, leave it closed and ask for help. ' . $this->guideLink('What to compare', '#account-for-what-came-later')),
                $step('Only then open the shop:', '', [
                    $this->command($php . ' ' . $copy . '/artisan up'),
                    Text::make('Then start one new cron job and one queue worker in ' . $copy . '. In the admin area, check that the cron job ran. '
                        . 'Then set up Backups again: its schedules and S3 uploads are off.')->color('neutral')]),
            ];
        }
        $downloads = [
            $this->downloadAction('restoreDownload', $full)->label($database ? 'Download full' : 'Download')->button()->outlined()->size(Size::Small),
            ...($database ? [$this->downloadAction('restoreDownloadDatabase', $database)->label('Download database')->button()->outlined()->size(Size::Small)] : []),
        ];
        $steps[] = ($pending ? Actions::make($downloads) : Sheet::plainRow(
            Text::make('Restoring on another server? Download ' . ($database ? 'both backups' : 'the backup') . ' and follow the restore guide.'), $downloads
        ))->visible($full['download'] === 'ready' || ($database['download'] ?? null) === 'ready');
        if ($pending) {
            $steps = [Section::make('Make a private copy for inspection')->contained(false)->schema($steps)];
        }
        // The page doesn't update behind a dialog, so these steps follow their own download from S3.
        $runs = array_filter([$full['run_id'], $database['run_id'] ?? null]);
        return [Group::make([...$intro, ...$steps])->key('restoreSteps')
            ->poll(fn () => array_filter($runs, fn ($id) => $this->activeRequest('retrieve', $id) !== null) ? '5s' : null)];
    }

    /** One backup the steps need: here already, or a button that gets it. */
    private function restoreFile(string $label, array $run): Component
    {
        $ready = $run['local'] && $run['download'] === 'ready';
        $getting = $this->activeRequest('retrieve', $run['run_id']) !== null;
        $last = array_values(array_filter($this->tasksFor($run['run_id']), static fn ($task) => $task['action'] === 'retrieve'))[0] ?? null;
        $failed = !$ready && !$getting && ($last['status'] ?? null) === 'failed';
        $entry = TextEntry::make('restore_' . $run['mode'])->label($label);
        return Sheet::row(($ready || $getting ? Sheet::state($entry, $ready ? 'Ready' : 'Getting it from S3', $ready ? 'success' : 'info') : $entry->state('Only in S3'))
            ->belowContent([Text::make($this->moment($run['created_at'])), Text::make($failed ? 'It couldn\'t be copied here. ' . Codes::error($last['error']) : '')->color('danger')->visible($failed)]), $ready || $getting ? [] : [
            Action::make('restoreGet' . self::KINDS[$run['mode']])->label($failed ? 'Try again' : 'Get from S3')->icon('ri-download-cloud-2-line')->button()->outlined()->size(Size::Small)->color('gray')
                ->action(fn () => $this->getFromS3($run['run_id']))]);
    }

    /**
     * The files for a database backup: the newest full backup before it with the same updates. Files from before an
     * update don't fit, so then a full backup alone is the answer: the next one, which has everything this one has.
     * @return array{?array, ?array, null|string|HtmlString} The full backup, the database backup if they go together, and what to say.
     */
    private function backupsFor(array $database): array
    {
        $unknown = $before = $next = null;
        $unfinished = false;
        foreach ($this->overview()['runs'] as $run) {
            if ($run['mode'] !== 'full-quiesced' || !self::restorable($run)) { continue; }
            if (!empty($run['pending_migrations'])) { $unfinished = true; continue; }
            if ($run['created_at'] > $database['created_at']) { $next = $run; continue; }
            $known = isset($run['updates'], $database['updates']);
            if ($known && $run['updates'] === $database['updates']) { return [$run, $database, null]; }
            if ($before === null && !$known) { $unknown = $run; }
            $before ??= $run;
        }
        if ($unknown !== null) {
            return [$unknown, $database, 'One of these backups doesn\'t say which updates it has, so this page can\'t tell whether they fit together. '
                . 'The restore command checks that, and stops before it changes anything if they don\'t.'];
        }
        if (!$next && !$before && $unfinished) {
            return [null, null, 'No full backup here has files you can rely on. The database update was unfinished.'];
        }
        $full = $next ?? $before;
        $why = $before === null ? 'A database backup needs Paymenter\'s files from a full backup made before it, and there is none.'
            : 'Paymenter or an extension was updated between this database backup and the full backup before it, so they don\'t fit together.';
        return [$full, null, new HtmlString(e($why) . ($full === null ? ' Create a full backup to have one you can restore.'
            : ' These steps use the full backup from ' . e($this->moment($full['created_at'])) . ' instead.' . ($next === null ? ' Nothing after that time is in it.' : '')))];
    }

    /** The file as the engine recorded it, or where Get from S3 puts it. */
    private function backupPath(array $run): string { return $run['path'] ?? $this->backupFolder() . '/' . $run['run_id'] . '.tar.gz'; }

    private function siteUser(): string { return posix_getpwuid(posix_geteuid())['name'] ?? 'paymenter'; }

    private function siteGroup(): string { return posix_getgrgid(posix_getegid())['name'] ?? $this->siteUser(); }
}
