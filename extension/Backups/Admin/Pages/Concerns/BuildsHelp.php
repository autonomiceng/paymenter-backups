<?php
namespace Paymenter\Extensions\Others\Backups\Admin\Pages\Concerns;

use Filament\Actions\Action;
use Filament\Infolists\Components\RepeatableEntry;
use Filament\Infolists\Components\RepeatableEntry\TableColumn;
use Filament\Infolists\Components\TextEntry;
use Filament\Schemas\Components\Group;
use Filament\Schemas\Components\Section;
use Filament\Schemas\Components\Text;
use Filament\Support\Enums\FontFamily;
use Filament\Support\Enums\Size;
use Illuminate\Support\HtmlString;
use Illuminate\Support\Js;
use Paymenter\Extensions\Others\Backups\Messages;
use Paymenter\Extensions\Others\Backups\Panel\Support\Sheet;

trait BuildsHelp
{
    private function jobGuide(): HtmlString
    {
        return new HtmlString('For full backups, run one scheduler every minute (Artisan schedule:run) and only workers that finish between runs, each directly under an exclusive flock lock. '
            . '<a class="underline" href="' . Messages::JOB_GUIDE . '" target="_blank" rel="noopener noreferrer">Scheduler and worker guide</a>');
    }

    /** What to keep today, then how to restore, then reference sections that stay closed. */
    private function helpSections(): array
    {
        $text = static fn (string|HtmlString|\Closure $line) => Text::make($line)->color('neutral');
        $row = static fn (string $name, string $label, string|HtmlString|\Closure $value, ?string $below = null, array $actions = []) => Sheet::row(
            TextEntry::make('help_' . $name)->label($label)->state($value)->belowContent($below === null ? [] : [Text::make($below)]), $actions);
        $more = static fn (string $id, string $title, array|\Closure $rows): Section => Sheet::section($title)->id($id)->collapsible()->collapsed()->schema(Sheet::contentRows($rows));
        $s3 = $this->uploadsToS3();
        // Turning uploads off leaves what is already in the bucket.
        $bucket = $this->formValues()['s3_bucket'] ?? null;
        $backupsUrl = static::getUrl(['tab' => 'backups']) . ($this->readable() && !$this->noBackups() ? '#history' : '');
        $opens = ' Follow the restore guide' . ($this->keyState() === 'none' ? '.' : ', which opens them with your recovery key.');
        return [
            Sheet::section('Before you need it')->id('before-you-need-it')->schema([
                Sheet::contentRow($text('Keep these outside this server. If it\'s lost, this page is lost too.')),
                $row('guide', 'Restore guide', new HtmlString($this->guideLink('Open the guide')), 'Restores a backup without this page.', [
                    Action::make('copyGuide')->label('Copy link')->icon('ri-file-copy-line')->button()->outlined()->size(Size::Small)->color('gray')
                        ->visible(request()->isSecure())->alpineClickHandler(self::copyJs(Messages::RESTORE_GUIDE))]),
                ...($this->keyState() === 'none' ? [] : [$row('key', 'Recovery key', fn () => $this->pendingKeyShort() ?? $this->keyInfo()['short'] ?? '',
                    'Opens the backups in S3. Its download includes the restore steps.', [$this->showRecoveryKeyAction()])]),
                ...($s3 || filled($bucket) ? [$row('provider', 'S3 provider login', 'Your own login to the provider', 'The S3 keys saved here are lost with the server.')] : []),
            ]),
            Sheet::section('Restore a backup')->id('restoring')->schema([
                $row('works', 'This page works', 'Choose Restore steps beside a backup.', null, [$this->link('helpBackups', 'Go to Backups', $backupsUrl)]),
                $row('down', 'The shop is down', fn () => 'Backups are files in ' . $this->backupFolder() . '. Follow the restore guide.'),
                $row('lost', 'The server is lost', match (true) {
                    $s3 => 'Get a backup\'s files from S3.' . $opens,
                    filled($bucket) => 'Uploads to S3 are off now. Backups uploaded before are still in the bucket ' . $bucket . '.' . $opens . ' Newer ones are lost with the server.',
                    default => 'Backups that are only on this server are lost with it. If you ever uploaded some, they\'re still in that bucket.',
                }, null, $s3 ? [] : [$this->link('helpSetUpS3', filled($bucket) ? 'S3 settings' : 'Set up S3', $this->settingsUrl('s3'))]),
            ]),
            Sheet::section('What\'s in a backup')->id('backup-contents')->collapsible()->collapsed()->schema([
                RepeatableEntry::make('contents')->hiddenLabel()
                    ->table([TableColumn::make('Part')->hiddenHeaderLabel(), TableColumn::make('Full'), TableColumn::make('Database')])
                    ->schema([TextEntry::make('part')->hiddenLabel()->weight('medium'), TextEntry::make('full')->label('Full'), TextEntry::make('database')->label('Database')])
                    ->state(array_map(static fn ($row) => array_combine(['part', 'full', 'database'], $row), [
                        ['Database', 'Yes', 'Yes'],
                        ['Paymenter\'s files, uploads and extensions', 'Yes', 'No'],
                        ['.env and APP_KEY', 'Yes', 'No'],
                        ['Logs, cache and sessions', 'No', 'No'],
                        ['Saved S3 keys and recovery keys', 'No', 'No'],
                        ['Enough to restore the shop', 'Yes', 'Only with the files from a full backup'],
                    ])),
                Sheet::contentRow($text('Backups hold customer data. Copies on this server and downloads aren\'t encrypted, so keep them private.')),
            ]),
            $more('encryption', 'Recovery key', [$this->bullets([
                'Backups are encrypted on this server with GnuPG (AES-256) before they go to S3.',
                'Keep the key in a password manager or another safe place outside this server. APP_KEY and your S3 keys can\'t replace it.',
                'A new key applies to new uploads only. Keep every key you\'ve saved: earlier backups still need theirs.',
                'If you turn encryption off, turn on encryption in the bucket itself if you need it.',
            ])]),
            $more('schedules', 'Schedules, missed backups and cleanup', [$this->bullets([
                'A new or changed schedule starts at its next time.',
                'If a backup was missed in the last 8 days, one backup of that type runs once the cron job is back.',
                'When both types are due together, the full backup runs and counts as the database backup too.',
                'Full backups never start close to Paymenter\'s daily billing run.',
                'If extension files change during a full backup, it tries again at the next full backup time.',
                'After changing the bucket or folder, use Upload to S3 to restart an unfinished upload from its verified local copy. Completed copies stay in their original location, marked “old S3 folder” in history.',
                'When the clocks change, a skipped time doesn\'t run that day and a repeated time runs once.',
                'Cleanup always keeps the newest verified backup of each type wherever you\'ve chosen to keep backups. It also keeps backups waiting for upload, backups that failed verification, backups in an old S3 folder, and copies fetched from S3 in the last 24 hours.',
            ])]),
            $more('how-backups-run', 'Scheduler and queue worker', [
                $text($this->jobGuide()),
                $text('Cron examples only. Keep the site’s paths and options. Never add a second scheduler.'),
                $this->command(fn () => $this->schedulerLine()),
                $this->command(fn () => $this->queueLine()),
                Group::make([
                    $text(new HtmlString('<strong>Also for full backups:</strong>')),
                    $this->bullets(['Keep cache, sessions, queue and files in the database or on this server. Data in Redis isn\'t in the backup.',
                        'Let nothing else write to Paymenter\'s database or files, such as a sync script or manual SQL.']),
                ])->dense()->id('full-backups'),
                Text::make('Copying needs HTTPS. Over HTTP, select the text to copy it.')->visible(fn () => !request()->isSecure()),
            ]),
            $more('command-line', 'Command line', [
                $text(fn () => 'Run these on the server as ' . $this->siteUser() . '. First, once per login:'),
                $this->command(fn () => $this->terminalFunction()),
                Group::make([
                    $text(new HtmlString('Before importing, ' . $this->guideLink('check for a pending key', '#recovery-keys-and-encrypted-s3-copies') . '. Use the private JSON export or convert your text download to JSON.')),
                    $this->command('paymenter_backups encryption-key import < /private/key.json'),
                ])->dense()->id('import-key'),
                ...array_map(fn ($line) => Group::make([$text($line[0]), $this->command('paymenter_backups ' . $line[1])])->dense(), [
                    ['See backups and queued tasks:', 'overview --offline'],
                    ['Copy a backup out, with its manifest. This needs the live database:', 'export BACKUP-ID --output /new/folder'],
                    ['Check a backup on this server and show its contents:', 'verify BACKUP-ID --show'],
                    ['After an interrupted full backup, see what needs fixing. Changes nothing:', 'recover'],
                    ['Take the site out of the backup\'s maintenance mode, after reading the output above:', 'recover --execute'],
                    ['Let new backups start, if you fixed the site by hand:', 'recover acknowledge --run BACKUP-ID'],
                ]),
                Text::make(fn () => 'BACKUP-ID is under Details of a backup. Installation ID: ' . ($this->overview()['installation_uuid'] ?? 'not created yet') . '.'),
            ])->description('Works even when Paymenter won\'t start'),
        ];
    }

    /** Says Copied only once the browser copied it. Without HTTPS or permission it says what to do instead. */
    private static function copyJs(string $text): string
    {
        return '(navigator.clipboard?.writeText(' . Js::from($text) . ') ?? Promise.reject())'
            . '.then(() => $tooltip(\'Copied\', { theme: $store.theme, timeout: 2000 }), () => $tooltip(\'Not copied. Select the text and copy it.\', { theme: $store.theme, timeout: 5000 }))';
    }
}
