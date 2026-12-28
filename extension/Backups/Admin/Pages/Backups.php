<?php
namespace Paymenter\Extensions\Others\Backups\Admin\Pages;

use Filament\Actions\Action;
use Filament\Notifications\Notification;
use Filament\Pages\Page;
use Filament\Pages\PageConfiguration;
use Filament\Panel;
use Filament\Support\Facades\FilamentView;
use Filament\Support\Enums\Width;
use Filament\Tables\Concerns\InteractsWithTable;
use Filament\Tables\Contracts\HasTable;
use Illuminate\Support\Facades\Auth;
use Illuminate\Support\Facades\Route;
use Illuminate\Validation\ValidationException;
use Livewire\Attributes\Locked;
use Livewire\Attributes\Url;
use Paymenter\Extensions\Others\Backups\Http\DownloadController;
use Paymenter\Extensions\Others\Backups\Http\RecoveryKeyController;
use Paymenter\Extensions\Others\Backups\Messages;
use Paymenter\Extensions\Others\Backups\Settings;

class Backups extends Page implements HasTable
{
    use InteractsWithTable, Concerns\BuildsHistoryTable {
        Concerns\BuildsHistoryTable::table insteadof InteractsWithTable;
    }
    use Concerns\LoadsOverview;
    use Concerns\BuildsReadiness;
    use Concerns\BuildsPageContent;
    use Concerns\BuildsRestoreSteps;
    use Concerns\BuildsHelp;
    use Concerns\BuildsCommands;
    use Concerns\BuildsSettingsForm;
    use Concerns\ValidatesSettingsInput;
    use Concerns\SavesSettings;
    use Concerns\ManagesCredentials;
    use Concerns\ManagesRecoveryKeys;
    use Concerns\QueuesBackupActions;

    protected static string|\BackedEnum|null $navigationIcon = 'ri-save-line';
    protected static string|\BackedEnum|null $activeNavigationIcon = 'ri-save-fill';
    protected static string|\UnitEnum|null $navigationGroup = 'System';
    protected static ?string $title = 'Backups';
    protected Width|string|null $maxContentWidth = Width::SixExtraLarge;
    /** Native page that renders action modals before the tabs, not inside the Backups tab with the history table. */
    protected string $view = 'backups::page';

    /** Space settings are entered in GiB and stored in bytes. */
    private const GIB_FIELDS = ['local_byte_budget', 'minimum_free_bytes'];
    private const LINE_LISTS = ['job_lock_paths', 'extra_docroots'];
    private const WEEKDAY_FIELDS = ['full_weekdays', 'database_weekdays'];
    /** Paths the engine needs before it can check anything else. */
    private const BOOTSTRAP = ['private_root', 'extra_docroots', 'python', 'php'];
    private const ENVIRONMENT_ERRORS = ['python-binary-invalid', 'php-binary-mismatch', 'private-root-invalid', 'private-root-unavailable', 'document-roots-invalid', 'engine-unavailable', 'installation-mismatch', 'owner-mismatch', 'private-state-permissions'];
    /** Admission results that only delay a queued backup. */
    private const TRANSIENT = ['billing-window-protected', 'billing-guard-stale', 'job-lock-busy', 'busy'];
    private const SCHEDULER_STALE_SECONDS = 300;
    /** Engine run modes, in the order the page shows them. */
    private const KINDS = ['database-online' => 'database', 'full-quiesced' => 'full'];
    private const ACTIVE = ['pending', 'deferred', 'launching', 'running'];
    /** How long the page keeps asking while every read fails. */
    private const FAILING_SECONDS = 600;
    /** "Runs at 00:15, 06:15, …" for the hourly database schedule, evaluated in the browser. */
    private const HOURLY_SENTENCE_JS = <<<'JS'
        (() => {
            const every = [1, 2, 3, 4, 6, 8, 12].includes(parseInt($get('database_every_hours'))) ? parseInt($get('database_every_hours')) : 1;
            const minute = Math.min(59, Math.max(0, parseInt($get('database_minute')) || 0));
            const pad = (value) => String(value).padStart(2, '0');
            if (every === 1) { return 'Runs every hour at :' + pad(minute) + '.'; }
            const slots = [];
            for (let hour = 0; hour < 24; hour += every) { slots.push(pad(hour) + ':' + pad(minute)); }
            return 'Runs at ' + (slots.length <= 4 ? slots.slice(0, -1).join(', ') + ' and ' + slots[slots.length - 1] : slots.slice(0, 3).join(', ') + ' and so on') + '.';
        })()
        JS;
    /** Whether a secret field on any tab holds text. A response clears it. */
    public const TYPED_SECRET_JS = '[...Object.values($wire.s3Keys ?? {}), $wire.encryptionInput?.passphrase].some(Boolean)';
    /** Whether the form holds anything Save has not stored. A number typed again is text in the browser. */
    private const UNSAVED_JS = <<<'JS'
        (() => {
            const plain = (state) => JSON.stringify(state, (key, value) => Array.isArray(value) ? [...value].sort() : typeof value === 'number' ? String(value) : value ?? '');
            return plain($wire.settings) !== plain($wire.savedSettings);
        })()
        JS . ' || ' . self::TYPED_SECRET_JS;
    /** What automatic cleanup deletes with the storage switches as they stand in the form. */
    private const CLEANUP_SENTENCE_JS = <<<'JS'
        $get('automatic_retention') ? 'Each run deletes backups beyond ' + ($get('upload_s3') && ! $get('keep_local') ? 'the S3 limits' : 'these limits') + ', starting with the first run. The newest of each type always stays.' : 'Off. Backups beyond these limits stay until you run cleanup.'
        JS;
    /** Codes about Paymenter's cron job itself, shown as one item. */
    private const CRON_CODES = ['scheduler-missing', 'billing-guard-stale'];
    /** Checks that only a running cron job refreshes. */
    private const CRON_QUIET = ['job-discovery-unknown', 'job-discovery-stale', 'discovery-stale'];

    /** Nonsecret settings form state. */
    public ?array $settings = [];
    /** Write-only. Reset on every response. */
    public ?array $s3Keys = [];
    /** The key choice persists; the passphrase is write-only and reset on every response. */
    public ?array $encryptionInput = ['source' => 'generate', 'passphrase' => null];
    public bool $showDeleted = false;
    /** A link can open the history on the backups it is about. */
    #[Url(as: 'search')]
    public $tableSearch = '';
    /** Server-set window in which this component may render the key it was granted, after the confirmed Show step. */
    #[Locked]
    public ?int $revealGrantUntil = null;
    #[Locked]
    public ?string $revealGrantKey = null;
    /** Nonsecret: which typed secret groups a response cleared before they were saved. */
    #[Locked]
    public array $secretsCleared = [];
    /** The settings as last loaded or saved, so the browser can tell when the form holds something newer. */
    #[Locked]
    public array $savedSettings = [];
    /** What the page updates itself for: a task, or the start time of the next scheduled backup. 'stopped' once reads failed for too long. */
    #[Locked]
    public ?string $following = null;
    /** When the reads behind those updates began to fail. */
    #[Locked]
    public ?int $failingSince = null;

    private ?array $overviewCache = null;
    /** Setup items for the current overview, recomputed when the overview is read again. */
    private ?array $setupCache = null;
    private ?array $setupCacheFor = null;
    /** Current native rows in form shape; the server-side baseline for change detection. */
    private ?array $storedForm = null;
    private array $malformedKeys = [];
    private ?array $storedRows = null;
    #[Locked]
    public ?string $publicDirectoriesRepairPin = null;
    private ?string $overviewError = null;
    private ?string $overviewErrorCause = null;
    private array $deletePreviews = [];
    /** Revealed key for this request only; never a public property. */
    private ?array $revealedKey = null;
    private bool $collectingErrors = false;
    /** Secret groups this request actually saved; the others were cleared unsaved. */
    private array $secretsSaved = [];
    private const REVEAL_GRANT = 'backups.recovery_key_reveal';

    public static function canAccess(): bool
    {
        return Auth::user()?->hasPermission('admin.extensions.update') ?? false;
    }

    private function authorizeAction(): void { abort_unless(static::canAccess(), 403); }

    /** Download and recovery-key routes live in the panel's authenticated route group. */
    public static function routes(Panel $panel, ?PageConfiguration $configuration = null): void
    {
        parent::routes($panel, $configuration);
        Route::get(static::getRoutePath($panel) . '/download/{run}', DownloadController::class)
            ->middleware(static::getRouteMiddleware($panel))
            ->withoutMiddleware(static::getWithoutRouteMiddleware($panel))
            ->where('run', '[A-Za-z0-9_-]{1,100}')
            ->name(static::getRelativeRouteName($panel) . '.download');
        // Appends /recovery-key and .recovery-key; the route also requires a signed, five-minute link.
        RecoveryKeyController::register($panel, static::getRoutePath($panel), static::getRelativeRouteName($panel),
            static::getRouteMiddleware($panel), static::getWithoutRouteMiddleware($panel));
    }

    /** Excluded from SPA navigation, which would load the attachment as a page instead of saving it. Action evaluates the URL before rendering the anchor. */
    public static function downloadUrl(string $runId): string
    {
        $url = route(static::getRouteName() . '.download', ['run' => $runId]);
        FilamentView::spaUrlExceptions([$url]);
        return $url;
    }

    public function mount(): void
    {
        $this->authorizeAction();
        $this->fillSettings();
        $this->s3KeysForm->fill();
        $this->encryptionForm->fill(['source' => 'generate']);
    }

    /** Runs before the view renders, so the note appears in the same response that clears the fields. */
    public function rendering(): void
    {
        $this->noteClearedSecrets();
        $this->following = $this->nextToFollow();
    }

    /** Secrets never travel back to the browser, including after validation errors. */
    public function dehydrate(): void
    {
        $this->noteClearedSecrets();
        // Empty text, as the browser holds it: with null, a late reply looks like a change and wipes a key typed meanwhile.
        $this->s3Keys = ['access_key' => '', 'secret_key' => '', 'session_token' => ''];
        $this->encryptionInput = ['source' => in_array($this->encryptionInput['source'] ?? null, ['generate', 'passphrase'], true) ? $this->encryptionInput['source'] : 'generate', 'passphrase' => ''];
        $this->revealedKey = null;
    }

    /**
     * Typed secrets that this response clears without saving get an inline note,
     * so Save never silently keeps the old values the administrator meant to replace.
     */
    private function noteClearedSecrets(): void
    {
        $typed = [
            's3' => array_filter($this->s3Keys ?? [], 'filled') !== [],
            'passphrase' => filled($this->encryptionInput['passphrase'] ?? null),
        ];
        foreach ($typed as $group => $present) {
            if (isset($this->secretsSaved[$group])) { unset($this->secretsCleared[$group]); }
            elseif ($present) { $this->secretsCleared[$group] = true; }
        }
    }

    protected function onValidationError(ValidationException $exception): void
    {
        parent::onValidationError($exception);
        // Dialog fields show their own errors; only the settings form needs a notice.
        $settings = (bool) array_filter(array_keys($exception->errors()), static fn ($key) => (bool) preg_match('/^(settings|s3Keys|encryptionInput)\./', $key));
        if ($settings && !$this->collectingErrors) {
            Notification::make()->title('Settings not saved')->body('Fix the highlighted fields.')->danger()->send();
        }
    }

    /** A shell function defined once, so each Help command stays one short line. */
    private function terminalFunction(): string
    {
        return 'paymenter_backups() { ' . $this->terminalCommand() . ' "$@"; }';
    }

    private function terminalCommand(string ...$arguments): string
    {
        $words = [$this->binary('python', '/usr/bin/python3'), '-I', dirname(__DIR__, 2) . '/runtime/cli.py', '--app', base_path(), '--private-root', $this->safePrivateRoot() ?? '/path/to/private', '--php', $this->binary('php', PHP_BINDIR . '/php'), ...$arguments];
        return implode(' ', array_map([self::class, 'shell'], $words));
    }
}
