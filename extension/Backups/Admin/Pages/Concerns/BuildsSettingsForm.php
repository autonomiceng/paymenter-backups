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
use Filament\Schemas\Components\Component;
use Filament\Schemas\Components\Form;
use Filament\Schemas\Components\FusedGroup;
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
        $days = static fn (string $key, string $schedule) => CheckboxList::make($key)->label($label($key))->options(array_map('strval', Messages::WEEKDAYS))->columns(['default' => 2, 'sm' => 4])
            ->required(fn (Get $get) => $get($schedule) === 'weekly')
            ->rules(['array'])->nestedRecursiveRules(['in:0,1,2,3,4,5,6'])
            ->validationMessages(['required' => 'Choose at least one day.'])
            ->visibleJs("\$get('{$schedule}') === 'weekly'");
        $tool = fn (string $key) => $path($key)->id('program-' . $key)->belowContent(fn () => $this->toolHelp($key));
        $select = static fn (string $key) => Select::make($key)->label($label($key))->hiddenLabel()->options(Settings::SELECTS[$key])->required()->selectablePlaceholder(false);
        // Several inputs that make one setting: one label, one frame, one help line.
        $one = static fn (string $name, array $fields, array $columns) => FusedGroup::make($fields)->label($name)->columns($columns);
        $tip = static fn (string $text) => Sheet::tip('tip' . md5($text), $text);
        $inS3 = "\$get('upload_s3')";
        $s3Policy = fn (string $type, string $name) => $one($name, [
            $select('s3_retention_policy_' . $type),
            $integer('s3_retention_keep_' . $type, 'backups')->hiddenLabel()->visibleJs("\$get('s3_retention_policy_{$type}') === 'count'"),
            $integer('s3_retention_days_' . $type, 'days')->hiddenLabel()->visibleJs("\$get('s3_retention_policy_{$type}') === 'age'"),
        ], ['default' => 2])->visibleJs($inS3);
        $dataFolder = PrivateStore::defaultPath(realpath(base_path()));
        $zones = array_combine(\DateTimeZone::listIdentifiers(), \DateTimeZone::listIdentifiers());
        $webFolders = 'Web folders of other sites on this account, one per line. Backups never go there.';
        // One setting to a row, its label beside it.
        $section = static fn (string $title, string $id, array|\Closure $rows) => Sheet::section($title)->id($id)->inlineLabel()->schema(Sheet::contentRows($rows));
        $subhead = static fn (string $title) => Text::make($title)->weight(FontWeight::SemiBold)->color('neutral');

        return $schema->components([
            Form::make([Sheet::make([
                $section('Public web folders need correction', 'public-folders', [
                    $lineList('extra_docroots', 'One full path per line. Leave empty only if this account has no other public web folders.'),
                    Checkbox::make('confirm_public_directories')->label('I have listed all public web folders for this account.')->inlineLabel(false)
                        ->accepted()->validationMessages(['accepted' => 'Confirm the complete list before saving.']),
                ])->visible(fn () => in_array('extra_docroots', $this->malformedKeys, true))
                    ->description('The saved list is damaged. Enter the complete list, confirm it, and save it by itself first.'),

                $section('Schedule', 'schedule', [
                    $one('Full backups', [$select('full_schedule'), $time('full_time')->hiddenLabel()->visibleJs("\$get('full_schedule') !== 'off'")], ['default' => 2])
                        ->afterLabel($tip(Messages::TYPE_HINTS['full-quiesced']))
                        ->belowContent(fn () => array_filter([
                            $this->billingSentence() ? Text::make($this->billingSentence())->visibleJs("\$get('full_schedule') !== 'off'") : null,
                            $this->initialized() && $this->overviewError === null && $this->blockers('full-quiesced') !== []
                                ? Text::make(new HtmlString('Full backups can\'t run yet. <a class="underline" href="' . e(static::getUrl(['tab' => 'backups'])) . '#setup">See what\'s needed</a>'))->color('warning') : null,
                        ])),
                    $days('full_weekdays', 'full_schedule'),
                    $one('Database backups', [
                        $select('database_schedule'),
                        $select('database_every_hours')->rules(['in:' . implode(',', Settings::EVERY_HOURS)])->visibleJs("\$get('database_schedule') === 'hourly'"),
                        TextInput::make('database_minute')->label($label('database_minute'))->hiddenLabel()->prefix('at minute')->integer()->required()->minValue(0)->maxValue(59)
                            ->visibleJs("\$get('database_schedule') === 'hourly'"),
                        $time('database_time')->hiddenLabel()->visibleJs("['daily', 'weekly'].includes(\$get('database_schedule'))"),
                    ], ['default' => 1, 'sm' => 3])
                        ->afterLabel($tip(Messages::TYPE_HINTS['database-online']))
                        // Computed in the browser, so changing these fields needs no round trip.
                        ->belowContent(Text::make(self::HOURLY_SENTENCE_JS)->js()->visibleJs("\$get('database_schedule') === 'hourly'")),
                    $days('database_weekdays', 'database_schedule'),
                    Select::make('schedule_timezone')->label($label('schedule_timezone'))->options($zones)->searchable()->required()->rule('timezone')
                        ->afterLabel($tip('Schedules run in this zone. UTC has no daylight-saving gaps.')),
                    Group::make([
                        Checkbox::make('full_host_assumptions_acknowledged')->label($label('full_host_assumptions_acknowledged'))->inlineLabel(false),
                        Checkbox::make('no_concurrent_ddl_acknowledged')->label($label('no_concurrent_ddl_acknowledged'))->inlineLabel(false)
                            ->helperText('Backups can\'t check either one. If it isn\'t true, the backup may not restore.'),
                    ])->dense()->id('before-backups-run'),
                ]),

                $section('This server', 'storage', [
                    Toggle::make('keep_local')->label($label('keep_local'))
                        ->afterLabel($tip('When off, each backup is deleted here once its S3 copy is verified.'))
                        ->accepted(fn (Get $get) => !$get('upload_s3'))
                        ->validationMessages(['accepted' => 'Keep backups on this server, upload them to S3, or both.']),
                    $path('local_path', fn () => Messages::backupFolderHelp($this->defaultBackupFolder())),
                    $gib('local_byte_budget', 'New backups stop at this size.', true),
                    $gib('minimum_free_bytes', 'Backups stop if free disk space would drop below this.', false),
                ]),

                $section('S3', 's3', [
                    Toggle::make('upload_s3')->label($label('upload_s3'))
                        ->belowContent(Text::make('Off. If this server is lost, its backups are lost too.')->visibleJs("! \$get('upload_s3')")),
                    TextInput::make('s3_bucket')->label($label('s3_bucket'))->visibleJs($inS3)
                        ->required(fn (Get $get) => (bool) $get('upload_s3'))->validationMessages(['required' => 'Enter the bucket name.']),
                    TextInput::make('s3_region')->label($label('s3_region'))->visibleJs($inS3),
                    TextInput::make('s3_endpoint')->label($label('s3_endpoint'))->visibleJs($inS3)
                        ->helperText('Empty for AWS. Another provider: its S3 address, such as https://s3.example.com.')
                        ->rules(['nullable', 'regex:/^https:\/\/[^\s\/?#@]+(?:\/[^\s?#]*)?$/D'])->validationMessages(['regex' => 'Enter the provider\'s https:// API URL, without a username or query.']),
                    Toggle::make('s3_path_style')->label($label('s3_path_style'))->visibleJs($inS3)->afterLabel($tip('Turn on for MinIO and some other S3-compatible providers.')),
                    TextInput::make('s3_prefix')->label($label('s3_prefix'))->required()->visibleJs($inS3)
                        ->afterLabel(fn () => $tip('Backups go to FOLDER/' . ($this->overview()['installation_uuid'] ?? 'INSTALLATION-ID') . '/. Changing it doesn\'t move existing backups.'))
                        ->rules(['string', 'regex:' . Settings::S3_PREFIX])
                        ->validationMessages(['regex' => 'The folder can\'t contain "//", ".", ".." or "\\".']),
                    EmbeddedSchema::make('s3KeysForm')->visibleJs($inS3),
                    Toggle::make('s3_encryption')->label($label('s3_encryption'))->visibleJs($inS3)->afterLabel($tip(Messages::S3_ENCRYPTION_HELP)),
                    EmbeddedSchema::make('encryptionForm')
                        ->visible(fn () => $this->keyState() === 'none')->visibleJs($inS3 . " && \$get('s3_encryption')"),
                    $this->recoveryKeyRow()
                        ->visible(fn () => $this->keyState() !== 'none')->visibleJs($inS3 . " && \$get('s3_encryption')"),
                    Checkbox::make('plaintext_offsite_acknowledged')->label($label('plaintext_offsite_acknowledged'))->inlineLabel(false)
                        ->helperText('They contain customer data, .env and APP_KEY. Give these keys access to this bucket only.')
                        ->accepted(fn (Get $get) => (bool) $get('upload_s3') && !$get('s3_encryption'))
                        ->validationMessages(['accepted' => 'Confirm this, or turn encryption on.'])
                        ->visibleJs($inS3 . " && ! \$get('s3_encryption')"),
                ])->afterHeader([$this->awsSetupAction(), $this->link('bucketGuide', 'Setup guide', Messages::STORAGE_GUIDE)
                    ->icon('ri-external-link-line')->iconPosition(IconPosition::After)->openUrlInNewTab()]),

                $section('How many to keep', 'keep', [
                    Toggle::make('automatic_retention')->label($label('automatic_retention'))
                        ->helperText(JsContent::make(self::CLEANUP_SENTENCE_JS)),
                    $one('On this server', [$integer('retention_keep_full', 'full')->hiddenLabel(), $integer('retention_keep_database', 'database')->hiddenLabel()], ['default' => 2]),
                    $s3Policy('full', 'Full in S3'),
                    $s3Policy('database', 'Database in S3'),
                ]),

                $section('Folders', 'first-time-setup', [
                    $path('private_root', Messages::dataFolderHelp($dataFolder)),
                    $lineList('extra_docroots', $webFolders)->visible(fn () => !in_array('extra_docroots', $this->malformedKeys, true)),
                ])->visible(fn () => !$this->initialized()),

                $section('Advanced', 'advanced', [
                    $subhead('Time limits'),
                    $integer('capture_timeout', 'seconds')->afterLabel($tip('Limits the database export, extension checks and file copy while cron jobs are paused.')),
                    $integer('lock_timeout', 'seconds', 'If a cron job is running, wait this long before trying again next minute.'),
                    $integer('billing_margin_seconds', 'seconds', 'Extra time kept clear before and after the daily billing run.'),
                    $integer('request_max_age', 'seconds', 'Tasks that haven\'t started after this long are dropped.'),
                    $integer('s3_timeout', 'seconds', 'Per request.'),
                    $integer('s3_retries', 'attempts', 'Per request, including the first.'),
                    Group::make([$subhead('Programs'), Text::make('Leave empty to use the path shown.')])->dense()->id('programs')->extraAttributes(['style' => 'scroll-margin-top: 6rem']),
                    ...array_map($tool, ['python', 'php', 'dump', 'mysql', 'tar', 'gzip', 'gpg']),
                    $subhead('Folders'),
                    TextEntry::make('data_folder')->label($label('private_root'))->state(fn () => $this->dataFolder())
                        ->afterLabel($tip(Messages::DATA_FOLDER_LOCKED))->visible(fn () => $this->initialized()),
                    $lineList('job_lock_paths', 'Leave empty to use the lock files your cron jobs use. One full path per line.')->id('job-lock-paths'),
                    $lineList('extra_docroots', $webFolders)->id('public-folder-paths')->visible(fn () => $this->initialized() && !in_array('extra_docroots', $this->malformedKeys, true)),
                ])->description('Time limits, programs and folders')->collapsible()->collapsed(),
            ]),
                // While something waits for Save, it says so and stays in view on this long form.
                Actions::make([
                    Action::make('saveSettings')->label(fn () => $this->initialized() ? 'Save changes' : 'Save and finish setup')->submit('saveSettings')->keyBindings(['mod+s']),
                    Action::make('cancelSettings')->label('Cancel')->color('gray')->url(fn () => $this->settingsUrl()),
                    Html::make(new HtmlString('<span class="fi-sc-text" role="status" x-cloak x-show="' . e(self::UNSAVED_JS) . '">Unsaved changes</span>')),
                ])->sticky()->extraAttributes([
                    // Filament pins it whenever it scrolls out of view.
                    'x-init' => 'enableSticky = () => (isSticky = (' . self::UNSAVED_JS . ') && $el.getBoundingClientRect().top > 0)',
                    'x-effect' => 'isSticky = (' . self::UNSAVED_JS . ') && $el.getBoundingClientRect().top > window.innerHeight',
                ]),
            ])->livewireSubmitHandler('saveSettings'),
        ])->statePath('settings');
    }

    /** The key in use by name, what it still needs, and its buttons. */
    private function recoveryKeyRow(): Component
    {
        return TextEntry::make('recovery_key')->label('Recovery key')->inlineLabel()
            // A same-tab fragment jump must also clear the fixed navigation bar.
            ->extraEntryWrapperAttributes(['id' => 'recovery-key', 'style' => 'scroll-margin-top: 8rem'])
            ->state(fn () => $this->keyState() === 'active' ? $this->keyInfo()['short'] : 'Not saved yet')
            ->fontFamily(fn () => $this->keyState() === 'active' ? FontFamily::Mono : null)->color(fn () => $this->keyState() === 'active' ? null : 'warning')
            ->belowContent(fn () => [Group::make([Text::make($this->recoveryKeySentence()),
                Actions::make([$this->showRecoveryKeyAction(), $this->rotateRecoveryKeyAction(), $this->discardRecoveryKeyAction()])])->dense()]);
    }

    private function recoveryKeySentence(): string|HtmlString
    {
        $key = $this->keyInfo();
        $pending = $this->pendingKeyShort();
        return match (true) {
            $this->keyState() !== 'active' => 'Uploads to S3 start after you save it outside this server and confirm.',
            $pending !== null => 'New recovery key ' . $pending . ' isn\'t confirmed yet. Uploads use the key above until you save the new one and confirm.',
            default => new HtmlString(($key['created_at'] ?? null ? 'Created ' . e($this->moment($key['created_at'])) . '. ' : '') . 'Without it, backups in S3 can\'t be restored if this server is lost.'),
        };
    }

    /** The backup folder in use while the setting is empty. */
    private function defaultBackupFolder(): ?string
    {
        $folder = $this->storage()['default_local_path'] ?? null;
        return $folder && $this->initialized() && $this->formValues()['local_path'] === '' ? $folder : null;
    }

    /** For an empty path, the program found or why it can't be used. */
    private function toolHelp(string $tool): ?Text
    {
        $checked = $this->checks()['tools'][$tool] ?? null;
        if ($this->formValues()[$tool] !== '' || !is_array($checked)) { return null; }
        $found = is_string($checked['resolved'] ?? null) ? $checked['resolved'] : '';
        return ($checked['ok'] ?? false) === true ? Text::make(Messages::inUse($found))
            : Text::make(Codes::toolProblem($tool, $checked['code'] ?? null, $found))->color('danger');
    }
}
