<?php
namespace Paymenter\Extensions\Others\Backups\Admin\Pages\Concerns;

use Filament\Actions\Action;
use Filament\Forms\Components\Checkbox;
use Filament\Forms\Components\CheckboxList;
use Filament\Forms\Components\Select;
use Filament\Forms\Components\TextInput;
use Filament\Forms\Components\Textarea;
use Filament\Forms\Components\Toggle;
use Filament\Infolists\Components\TextEntry;
use Filament\Schemas\Components\Actions;
use Filament\Schemas\Components\EmbeddedSchema;
use Filament\Schemas\Components\Flex;
use Filament\Schemas\Components\Form;
use Filament\Schemas\Components\Grid;
use Filament\Schemas\Components\Group;
use Filament\Schemas\Components\Html;
use Filament\Schemas\Components\Text;
use Filament\Schemas\Components\Utilities\Get;
use Filament\Schemas\JsContent;
use Filament\Schemas\Schema;
use Filament\Support\Enums\FontFamily;
use Filament\Support\Enums\FontWeight;
use Filament\Support\Enums\IconPosition;
use Illuminate\Support\HtmlString;
use Paymenter\Extensions\Others\Backups\Messages;
use Paymenter\Extensions\Others\Backups\Messages\Codes;
use Paymenter\Extensions\Others\Backups\Panel\Presentation\State;
use Paymenter\Extensions\Others\Backups\Panel\Support\Sheet;
use Paymenter\Extensions\Others\Backups\PrivateStore;
use Paymenter\Extensions\Others\Backups\Settings;

trait BuildsSettingsForm
{
    public function settingsForm(Schema $schema): Schema
    {
        // Private properties are rebuilt on each Livewire request. Read the
        // current native rows before deciding which repair fields validate.
        $this->formValues();
        $positive = static fn (string $key) => in_array($key, Settings::POSITIVE, true) ? 1 : 0;
        $label = static fn (string $key) => Settings::LABELS[$key][0];
        $integer = fn (string $key, ?string $suffix = null, string|\Closure|null $help = null) => TextInput::make($key)->label($label($key))
            ->integer()->required()->minValue($positive($key))->suffix($suffix)->helperText($help);
        $gib = fn (string $key, string $help, bool $positive) => TextInput::make($key)->label($label($key))->suffix('GiB')->helperText($help)
            ->numeric()->required()->inputMode('decimal')->step(0.01)
            ->rules(['numeric', $positive ? 'gt:0' : 'min:0', 'max:1000000', 'decimal:0,2'])
            ->validationMessages(['gt' => 'Enter more than 0.', 'decimal' => 'Use at most two decimals.']);
        $path = static fn (string $key, string|\Closure|null $help = null) => TextInput::make($key)->label($label($key))
            ->helperText($help)->rules(['nullable', 'string', 'regex:/^\/[^\x00]*$/'])
            ->validationMessages(['regex' => 'Enter a full path starting with /.']);
        // Plain Laravel rules: Filament evaluates closures in rules() as its own utilities.
        $lineList = static fn (string $key, string $help) => Textarea::make($key)->label($label($key))->helperText($help)->rows(3)
            ->rules(['nullable', 'string', 'regex:' . Settings::PATH_LINES])
            ->validationMessages(['regex' => 'Put one full path on each line, starting with /.']);
        $time = static fn (string $key) => TextInput::make($key)->label($label($key))->type('time')->required()->rules(['regex:' . Settings::TIME])
            ->validationMessages(['regex' => 'Enter a time as HH:MM.']);
        $days = static fn (string $key, string $schedule) => CheckboxList::make($key)->label($label($key))->options(array_map('strval', Messages::WEEKDAYS))->columns(['default' => 2])
            ->required(fn (Get $get) => $get($schedule) === 'weekly')
            ->rules(['array'])->nestedRecursiveRules(['in:0,1,2,3,4,5,6'])
            ->validationMessages(['required' => 'Choose at least one day.'])
            ->visibleJs("\$get('{$schedule}') === 'weekly'");
        $s3Policy = fn (string $type) => [
            Select::make('s3_retention_policy_' . $type)->label($label('s3_retention_policy_' . $type))->options(Settings::SELECTS['s3_retention_policy_' . $type])
                ->required()->selectablePlaceholder(false),
            $integer('s3_retention_keep_' . $type, 'backups')
                ->visibleJs("\$get('s3_retention_policy_{$type}') === 'count'"),
            $integer('s3_retention_days_' . $type, 'days', 'The newest backup in S3 is always kept.')
                ->visibleJs("\$get('s3_retention_policy_{$type}') === 'age'"),
        ];
        $tool = fn (string $key) => $path($key, fn () => $this->detectedTool($key));
        $dataFolder = PrivateStore::defaultPath(realpath(base_path()));
        $zones = array_combine(\DateTimeZone::listIdentifiers(), \DateTimeZone::listIdentifiers());

        return $schema->components([
            Form::make([Sheet::split([
                Sheet::section('Public web folders need correction')->visible(fn () => in_array('extra_docroots', $this->malformedKeys, true))
                    ->description('The saved list is damaged. Enter the complete list, confirm it, and save it by itself first.')
                    ->schema(Sheet::contentRows([
                        $lineList('extra_docroots', 'One full path per line. Leave empty only if this account has no other public web folders.'),
                        Checkbox::make('confirm_public_directories')->label('I have listed all public web folders for this account.')
                            ->accepted()->validationMessages(['accepted' => 'Confirm the complete list before saving.']),
                    ])),
                Sheet::section('First-time setup')->id('first-time-setup')
                    ->description(Messages::DATA_FOLDER_SETUP)
                    ->visible(fn () => !$this->initialized())
                    ->schema(Sheet::contentRows([
                        $path('private_root', Messages::dataFolderHelp($dataFolder))
                            ->visible(fn () => !$this->initialized()),
                        $lineList('extra_docroots', 'Document roots of other sites on this account, one per line. Backups are never stored inside them.')
                            ->visible(fn () => !$this->initialized() && !in_array('extra_docroots', $this->malformedKeys, true)),
                    ])),

                Sheet::section('Schedule')->id('schedule')->schema(Sheet::contentRows([
                    // Both columns hold the same rows in the same order: frequency, time, days, then one sentence. Text under
                    // a field would push only its own column down.
                    Grid::make(['default' => 1, 'md' => 2])->schema([
                        Group::make()->columns(1)->extraAttributes(['style' => 'align-content: start; align-self: start; min-width: 0'])->schema([
                            Text::make('Full backups')->weight(FontWeight::SemiBold)->columnSpanFull(),
                            Select::make('full_schedule')->label($label('full_schedule'))->options(Settings::SELECTS['full_schedule'])->required()->selectablePlaceholder(false),
                            $time('full_time')->visibleJs("\$get('full_schedule') !== 'off'"),
                            $days('full_weekdays', 'full_schedule'),
                            Text::make(fn () => $this->billingSentence())->visible(fn () => $this->billingSentence() !== null)->visibleJs("\$get('full_schedule') !== 'off'"),
                            Flex::make([
                                Text::make('Full backups aren\'t ready yet.')->color('warning'),
                                Actions::make([$this->link('scheduleFullSetup', 'See what\'s needed', static::getUrl(['tab' => 'backups']) . '#setup')]),
                            ])->verticallyAlignCenter()->visible(fn () => $this->initialized() && $this->overviewError === null && $this->blockers('full-quiesced') !== []),
                        ]),
                        Group::make()->columns(1)->extraAttributes(['style' => 'align-content: start; align-self: start; min-width: 0'])->schema([
                            Text::make('Database backups')->weight(FontWeight::SemiBold)->columnSpanFull(),
                            Select::make('database_schedule')->label($label('database_schedule'))->options(Settings::SELECTS['database_schedule'])->required()->selectablePlaceholder(false),
                            Grid::make(['default' => 2])->schema([
                                Select::make('database_every_hours')->label($label('database_every_hours'))->options(Settings::SELECTS['database_every_hours'])->required()->selectablePlaceholder(false)
                                    ->rules(['in:' . implode(',', Settings::EVERY_HOURS)]),
                                TextInput::make('database_minute')->label($label('database_minute'))->integer()->required()->minValue(0)->maxValue(59),
                            ])->visibleJs("\$get('database_schedule') === 'hourly'"),
                            // Computed in the browser, so changing these fields needs no round trip.
                            Text::make(self::HOURLY_SENTENCE_JS)->js()->visibleJs("\$get('database_schedule') === 'hourly'"),
                            $time('database_time')->visibleJs("['daily', 'weekly'].includes(\$get('database_schedule'))"),
                            $days('database_weekdays', 'database_schedule'),
                        ]),
                    ]),
                    Select::make('schedule_timezone')->label($label('schedule_timezone'))->options($zones)->searchable()->required()->rule('timezone')
                        ->helperText('Schedules run in this zone. UTC has no daylight-saving gaps.'),
                ])),

                Sheet::section('This server')->id('storage')->schema(Sheet::contentRows([
                    Toggle::make('keep_local')->label($label('keep_local'))
                        ->helperText('When off, each backup is deleted here once its S3 copy is verified.')
                        ->accepted(fn (Get $get) => !$get('upload_s3'))
                        ->validationMessages(['accepted' => 'Keep backups on this server, upload them to S3, or both.']),
                    $path('local_path', fn () => Messages::backupFolderHelp($this->defaultBackupFolder())),
                    Grid::make(['default' => 1, 'md' => 2])->schema([
                        $gib('local_byte_budget', 'New backups stop at this size.', true),
                        $gib('minimum_free_bytes', 'Backups stop if free disk space would drop below this.', false),
                    ]),
                    Toggle::make('automatic_retention')->label($label('automatic_retention'))
                        ->helperText(JsContent::make(self::CLEANUP_SENTENCE_JS)),
                    Grid::make(['default' => 1, 'md' => 2])->schema([
                        $integer('retention_keep_full'),
                        $integer('retention_keep_database'),
                    ]),
                ])),

                Sheet::section('S3')->id('s3')->schema(Sheet::contentRows([
                    Toggle::make('upload_s3')->label($label('upload_s3')),
                    Group::make([
                        Group::make()->columns(['default' => 1, 'md' => 2])->schema([
                            Text::make('Bucket')->weight(FontWeight::SemiBold)->columnSpanFull(),
                            TextInput::make('s3_endpoint')->label($label('s3_endpoint'))
                                ->helperText('Leave empty for AWS. For other providers, enter their S3 API URL, for example https://s3.example.com.')
                                ->rules(['nullable', 'regex:/^https:\/\/[^\s\/?#@]+(?:\/[^\s?#]*)?$/D'])->validationMessages(['regex' => 'Enter the provider\'s https:// API URL, without a username or query.']),
                            TextInput::make('s3_region')->label($label('s3_region')),
                            TextInput::make('s3_bucket')->label($label('s3_bucket'))
                                ->belowContent([$this->awsSetupAction(), $this->link('bucketGuide', 'How to set up a backup bucket',
                                    'https://github.com/autonomiceng/paymenter-backups/blob/main/docs/STORAGE.md')
                                    ->icon('ri-external-link-line')->iconPosition(IconPosition::After)
                                    ->openUrlInNewTab()->extraAttributes(['rel' => 'noopener noreferrer'])])
                                ->required(fn (Get $get) => (bool) $get('upload_s3'))->validationMessages(['required' => 'Enter the bucket name.']),
                            TextInput::make('s3_prefix')->label($label('s3_prefix'))->required()
                                ->helperText(fn () => 'Backups go to FOLDER/' . ($this->overview()['installation_uuid'] ?? 'INSTALLATION-ID') . '/. Changing it doesn\'t move existing backups.')
                                ->rules(['string', 'regex:' . Settings::S3_PREFIX])
                                ->validationMessages(['regex' => 'The folder can\'t contain "//", ".", ".." or "\\".']),
                            Toggle::make('s3_path_style')->label($label('s3_path_style'))->helperText('Turn on for MinIO and some other S3-compatible providers.')->inline(false),
                        ]),
                        Group::make()->columns(1)->schema([
                            Text::make('Access keys')->weight(FontWeight::SemiBold)->columnSpanFull(),
                            Text::make('Stored encrypted on this server. Never shown again.'),
                            EmbeddedSchema::make('s3KeysForm'),
                        ]),
                        Group::make()->id('encryption')->columns(1)->schema([
                            Text::make('Encryption')->weight(FontWeight::SemiBold)->columnSpanFull(),
                            Toggle::make('s3_encryption')->label($label('s3_encryption'))
                                ->helperText(Messages::S3_ENCRYPTION_HELP),
                            EmbeddedSchema::make('encryptionForm')
                                ->visible(fn () => $this->keyState() === 'none')->visibleJs("\$get('s3_encryption')"),
                            Group::make([
                                Text::make(fn () => $this->recoveryKeySentence()),
                                Actions::make(fn () => [$this->showRecoveryKeyAction(), $this->rotateRecoveryKeyAction(), $this->discardRecoveryKeyAction()]),
                            ])->dense()->visible(fn () => $this->keyState() !== 'none')->visibleJs("\$get('s3_encryption')"),
                            Checkbox::make('plaintext_offsite_acknowledged')->label($label('plaintext_offsite_acknowledged'))
                                ->helperText('They contain customer data, .env and APP_KEY. Give these keys access to this bucket only.')
                                ->accepted(fn (Get $get) => (bool) $get('upload_s3') && !$get('s3_encryption'))
                                ->validationMessages(['accepted' => 'Confirm this, or turn encryption on.'])
                                ->visibleJs("! \$get('s3_encryption')"),
                        ]),
                        Group::make()->columns(['default' => 1, 'md' => 2])->schema([
                            Text::make('Keep in S3')->weight(FontWeight::SemiBold)->columnSpanFull(),
                            Grid::make(1)->schema($s3Policy('full')),
                            Grid::make(1)->schema($s3Policy('database')),
                        ]),
                    ])->visibleJs("\$get('upload_s3')"),
                ])),

                Sheet::section('Before backups run')->id('before-backups-run')->schema(Sheet::contentRows([
                    Checkbox::make('full_host_assumptions_acknowledged')->label($label('full_host_assumptions_acknowledged'))
                        ->helperText('Other programs can still write during a full backup and make it unusable.'),
                    Checkbox::make('no_concurrent_ddl_acknowledged')->label($label('no_concurrent_ddl_acknowledged'))
                        ->helperText('Changing the database structure can make the backup unusable.'),
                ])),

                Sheet::section('Advanced')->id('advanced')
                    ->collapsible()->collapsed()->schema(Sheet::contentRows([
                        Group::make()->columns(['default' => 1, 'md' => 2])->schema([
                            Text::make('Binary paths')->weight(FontWeight::SemiBold)->columnSpanFull(),
                            Text::make(Messages::DETECT_PROGRAMS)->columnSpanFull(),
                            $tool('python'), $tool('php'), $tool('dump'),
                            $tool('mysql'), $tool('tar'), $tool('gzip'), $tool('gpg'),
                        ]),
                        Group::make()->columns(['default' => 1, 'md' => 2])->schema([
                            Text::make('Time limits')->weight(FontWeight::SemiBold)->columnSpanFull(),
                            $integer('capture_timeout', 'seconds', 'Limits the database export, extension checks and file copy while cron jobs are paused.'),
                            $integer('lock_timeout', 'seconds', 'If a Paymenter cron job is running, wait this long before trying again next minute.'),
                            $integer('billing_margin_seconds', 'seconds', 'Extra time kept clear before and after Paymenter\'s daily billing run.'),
                            $integer('request_max_age', 'seconds', 'Tasks that haven\'t started after this long are dropped.'),
                            $integer('s3_timeout', 'seconds', 'Per request.'),
                            $integer('s3_retries', 'attempts', 'Total attempts per request, including the first.'),
                        ]),
                        Group::make()->columns(1)->schema([
                            Text::make('Lock files')->weight(FontWeight::SemiBold)->columnSpanFull(),
                            $lineList('job_lock_paths', 'Leave empty to use the lock files your cron jobs use. One full path per line.'),
                        ]),
                        Group::make()->columns(1)->visible(fn () => $this->initialized())->schema([
                            Text::make('Folders')->weight(FontWeight::SemiBold)->columnSpanFull(),
                            TextEntry::make('data_folder')->label($label('private_root'))->state(fn () => $this->savedPaths()['private_root'] ?: $dataFolder)
                                ->helperText(Messages::DATA_FOLDER_LOCKED),
                            $lineList('extra_docroots', 'Document roots of other sites on this account, one per line. Backups are never stored inside them.')
                                ->visible(fn () => $this->initialized() && !in_array('extra_docroots', $this->malformedKeys, true)),
                        ]),
                    ])),
            ], [
                Sheet::section('Full backup diagnostics')->id('full-backup-checks')->schema(fn () => $this->detectedChecks()),
            ], end: [
                // Save ends the sheet, so on a phone it comes before the diagnostics.
                // While something waits for it, it says so and stays in view on this long form.
                Actions::make([
                    Action::make('saveSettings')->label(fn () => $this->initialized() ? 'Save' : 'Save and finish setup')->submit('saveSettings')->keyBindings(['mod+s']),
                    Html::make(new HtmlString('<span class="fi-sc-text" role="status" x-cloak x-show="' . e(self::UNSAVED_JS) . '">Unsaved changes</span>')),
                ])->sticky()->extraAttributes([
                    // Filament pins it whenever it scrolls out of view.
                    'x-init' => 'enableSticky = () => (isSticky = (' . self::UNSAVED_JS . ') && $el.getBoundingClientRect().top > 0)',
                    'x-effect' => 'isSticky = (' . self::UNSAVED_JS . ') && $el.getBoundingClientRect().top > window.innerHeight',
                ]),
            ])])->livewireSubmitHandler('saveSettings'),
        ])->statePath('settings');
    }

    /** The backup folder in use while the setting is empty. */
    private function defaultBackupFolder(): ?string
    {
        $folder = $this->storage()['default_local_path'] ?? null;
        return $folder && $this->initialized() && $this->formValues()['local_path'] === '' ? $folder : null;
    }

    /** The program in use while its path is empty, or why it can't be used. A typed path already shows in the field. */
    private function detectedTool(string $tool): ?string
    {
        if ($this->formValues()[$tool] !== '') { return null; }
        $checked = $this->checks()['tools'][$tool] ?? null;
        if (!is_array($checked)) { return null; }
        $program = is_string($checked['resolved'] ?? null) ? $checked['resolved'] : '';
        return ($checked['ok'] ?? false) === true ? Messages::inUse($program) : Codes::toolProblem($tool, $checked['code'] ?? null, $program);
    }

    /** Detected jobs and stores, each with its fix. */
    private function detectedChecks(): array { return [Sheet::steps($this->detectedRows())]; }

    private function detectedRows(): array
    {
        $verdict = $this->schedulerVerdict();
        $jobs = $this->checks()['jobs'] ?? null;
        $rows = [];
        $row = static fn (string $tone, string $label, string $value, string $detail, array $lines = []) => [
            'label' => $label, 'color' => $tone, 'value' => $value, 'detail' => $detail, 'content' => $lines,
        ];
        // A scheduler that needs a fix shows Setup's own item, rendered as Setup renders it, whatever the scan found.
        $repair = $verdict['state'] === State::Ok ? null : $row('warning', 'Cron job', $verdict['state']->label(), $verdict['fix'] ? '' : $verdict['reason'],
            $verdict['fix'] ? [$this->setupItem($verdict['fix'], 'diagnostics', false)] : []);
        if (!is_array($jobs)) {
            $rows[] = $row('gray', 'Cron jobs', 'Not checked', 'Cron jobs haven\'t been checked yet. The check runs from Paymenter\'s cron job.');
            if ($repair) { $rows[] = $repair; }
        } else {
            $user = $jobs['crontab_user'] ?? 'the site user';
            $state = $jobs['state'] ?? 'unknown';
            if ($state === 'failed') {
                $rows[] = $row('warning', 'Cron jobs', 'Failed', 'Couldn\'t read the crontab or systemd units for ' . $user . '.');
            } elseif ($state === 'stale') {
                $rows[] = $row('gray', 'Cron jobs', 'Stale', 'Cron jobs were last checked ' . $this->ago($jobs['checked_at'] ?? null) . '. The check refreshes while Paymenter\'s cron job runs.');
            } elseif ($state !== 'ok') {
                $rows[] = $row('gray', 'Cron jobs', 'Not checked', 'Cron jobs haven\'t been checked yet. The check runs from Paymenter\'s cron job.');
            }
            if ($repair) { $rows[] = $repair; }
            foreach ($jobs['items'] ?? [] as $job) {
                // Setup's item names the scheduler line it found ("Now:"), so the row prints no second copy.
                if (!is_array($job) || ($repair && ($job['kind'] ?? null) === 'scheduler')) { continue; }
                $kind = ($job['kind'] ?? null) === 'queue-worker' ? 'Queue worker' : 'Cron job';
                $source = ($job['source'] ?? null) === 'systemd' ? ' (systemd ' . ($job['label'] ?? 'unit') . ')' : '';
                // The line found now, in the same frame as the line to use. It wraps instead of scrolling so all of it shows,
                // and keeps whitespace in its own span so the template's indentation stays out. Not copyable: it is the line to replace.
                $command = filled($job['command'] ?? null) ? [Text::make(new \Illuminate\Support\HtmlString('<span style="min-width: 0; overflow-wrap: anywhere; white-space: pre-wrap; font-family: var(--mono-font-family, ui-monospace, monospace)">' . e((string) $job['command']) . '</span>'))->fontFamily(FontFamily::Mono)
                    ->extraAttributes(['data-backups-found' => true, 'tabindex' => '0', 'class' => 'fi-input-wrp w-full px-4 py-2', 'style' => 'display: block; min-width: 0; width: 100%; max-width: 100%'])] : [];
                $fix = $kind === 'Queue worker' ? $this->queueLine() : $this->schedulerLine();
                $systemd = ($job['source'] ?? null) === 'systemd' && filled($job['label'] ?? null);
                $found = match ($job['coordination'] ?? null) {
                    'coordinated' => $row('success', $kind . $source, 'OK', 'Uses lock file ' . ($job['lock'] ?? '') . '.', $command),
                    'continuous' => $row('warning', $kind . $source, 'Needs setup', 'Runs all the time, so full backups can\'t pause it.', [...$command,
                        ...($systemd ? [Text::make('Stop and disable it:'), $this->command('systemctl disable --now ' . $job['label'])] : []),
                        Text::make('Run queue jobs from cron instead:'), $this->command($this->queueLine())]),
                    'unsupported' => $row('warning', $kind . $source, 'Needs setup', 'Backups can\'t read this line.', [...$command, Text::make('Replace it with:'), $this->command($fix)]),
                    default => $row('warning', $kind . $source, 'Needs setup', 'Has no lock file.', [...$command, Text::make('Replace it with:'), $this->command($fix)]),
                };
                if (($job['kind'] ?? null) === 'scheduler') {
                    $found = $row('success', $kind . $source, 'OK', filled($job['lock'] ?? null) ? 'Uses lock file ' . $job['lock'] . '.' : 'Has no lock file.', $command);
                }
                $rows[] = $found;
            }
        }
        foreach ($this->checks()['stores'] ?? [] as $store) {
            if (!is_array($store) || ($store['kind'] ?? null) === 'maintenance') { continue; }
            $name = Messages::STORES[$store['kind'] ?? ''] ?? 'Storage';
            $driver = (string) ($store['driver'] ?? 'not detected');
            $rows[] = match ($store['supported'] ?? null) {
                true => $row('success', $name, 'OK', $driver),
                false => $row('warning', $name, 'Needs setup', $driver . '. Full backups need local storage. Change it in .env:',
                    filled($store['env'] ?? null) && filled($store['suggest'] ?? null) ? [$this->command($store['env'] . '=' . $store['suggest'])] : []),
                default => $row('gray', $name, 'Unknown', $driver . '. Backups can\'t tell whether this keeps data outside Paymenter.'),
            };
        }
        return $rows;
    }
}
