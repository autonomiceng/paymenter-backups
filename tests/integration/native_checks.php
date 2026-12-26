<?php
/** Runs only in the disposable pinned fixture created by native_integration.py. */
try {
$base = $argv[1];
require $base . '/vendor/autoload.php';
require __DIR__ . '/notifications.php';
$mode = $argv[2];
if ($mode === 'sheet-rows') {
    require __DIR__ . '/sheet_rows.php';
    echo json_encode(['sheet_rows' => true]) . "\n";
    exit(0);
}
$app = require $base . '/bootstrap/app.php';
$app->make(Illuminate\Contracts\Console\Kernel::class)->bootstrap();
function check($test, $message) { if (!$test) { throw new RuntimeException($message); } }
if ($mode === 'upload') {
    $extensions = App\Models\Extension::where('extension', 'Backups')->where('type', 'other');
    $existing = $extensions->first();
    if ($existing) { $before = $existing->settings()->orderBy('id')->get()->toJson(); }
    $service = new App\Services\Extensions\UploadExtensionService;
    check($service->handle($argv[3]) === 'other', 'native uploader failed');
    if ($existing) {
        $record = $extensions->sole();
        check($record->is($existing) && $record->enabled === $existing->enabled
            && $record->settings()->orderBy('id')->get()->toJson() === $before, 'upgrade changed the installation or settings');
    } else {
        // Upload runs the hook before the row exists. Only the native Install action creates it.
        check(!$extensions->exists(), 'upload installed the extension before confirmation');
        Filament\Facades\Filament::setCurrentPanel(Filament\Facades\Filament::getPanel('admin'));
        auth()->login(App\Models\User::whereIn('email', ['fixture@example.invalid', 'ui-admin@example.invalid'])->sole());
        Illuminate\Support\Facades\Cache::put('paymenter_marketplace_extensions', [], 60);
        $page = Livewire\Livewire::test(App\Admin\Pages\Extension::class)->set('activeTab', 'installable');
        $row = $page->instance()->getTableRecords()->firstWhere('name', 'Backups');
        $page->call('mountAction', 'install', [], ['table' => true, 'recordKey' => $page->instance()->getTableRecordKey($row)])
            ->call('callMountedAction');
        $record = $extensions->sole();
        check(($page->effects['redirect'] ?? null) === App\Admin\Resources\ExtensionResource::getUrl('edit', ['record' => $record]),
            'install did not open the new extension');
        check(!$record->enabled, 'install enabled the extension before configuration');
        $expected = array_keys(Paymenter\Extensions\Others\Backups\Settings::DEFAULTS);
        sort($expected);
        check($record->settings()->pluck('key')->sort()->values()->all() === $expected, 'install did not seed exactly the native settings');
        $settings = $record->settings()->pluck('value', 'key');
        check($settings['full_schedule'] === 'off' && $settings['database_schedule'] === 'off', 'install started a schedule');
        $record->update(['enabled' => true]);
    }
    echo json_encode(['uploaded' => true, 'upgraded' => (bool) $existing, 'version' => $record->meta->version]) . "\n";
} elseif ($mode === 'seed') {
    foreach (['cronjob_time' => '23:59', 'timezone' => 'UTC', 'app_url' => $argv[3]] as $key => $value) {
        App\Models\Setting::whereNull('settingable_type')->updateOrCreate(['key' => $key], ['value' => $value, 'type' => 'string', 'encrypted' => false]);
    }
    App\Providers\SettingsProvider::flushCache();
    $role = App\Models\Role::firstOrCreate(['name' => 'integration-admin'], ['permissions' => ['*']]);
    $user = App\Models\User::withoutEvents(fn () => App\Models\User::create(['first_name' => 'Fixture', 'last_name' => 'User', 'email' => 'fixture@example.invalid', 'password' => 'fixture-password', 'role_id' => $role->id, 'tfa_secret' => 'TFA-RESTORE-CANARY']));
    echo json_encode(['id' => $user->id]) . "\n";
} elseif ($mode === 'env-db-save') {
    check(config('database.default') === 'mariadb', 'environment-only default driver was not loaded');
    $diagnostic = Paymenter\Extensions\Others\Backups\Runtime::errorDetails(
        '{"error":"config-write-outcome-unknown","detail":{"writer_cause":"password=fixture-secret"}}');
    check($diagnostic['cause'] === 'unrecognized', 'native Save diagnostic accepted an unsafe cause');
    $db = (new Illuminate\Database\ConfigurationUrlParser)->parseConfiguration(config('database.connections.mariadb'));
    check(($db['driver'] ?? null) === 'mariadb' && ($db['database'] ?? null) === 'paymenter_fixture'
        && ($db['host'] ?? null) === '127.0.0.1' && (int) ($db['port'] ?? 0) > 0
        && empty($db['unix_socket']) && ($db['prefix'] ?? '') === '', 'environment-only MariaDB connection shape differs');
    $runtime = Paymenter\Extensions\Others\Backups\Runtime::class;
    check($runtime::command(['init'], null, 30)['initialized'] === true, 'environment-only initialization failed');
    check($runtime::command(['config', 'validate'], null, 30)['valid'] === true, 'environment-only configuration validation failed');
    check($runtime::command(['config', 'check'], ['settings' => new stdClass], 30)['valid'] === true,
        'environment-only config check failed');
    $schedule = $runtime::command(['schedule', 'show']);
    check(array_key_exists('schedules', $schedule),
        'environment-only schedule read did not receive the active database context');
    $options = config('database.connections.mariadb.options', []);
    config(['database.connections.mariadb.options' => [PDO::MYSQL_ATTR_SSL_CA => '/fixture/unused-ca.pem']]);
    $tlsCode = null;
    try {
        $runtime::command(['config', 'check'], ['settings' => new stdClass], 30);
    } catch (RuntimeException $error) {
        $tlsCode = $error->getMessage();
    } finally {
        config(['database.connections.mariadb.options' => $options]);
    }
    check($tlsCode === 'database-tls-unsupported', 'TLS database option was silently dropped or returned an unexpected error');
    $record = App\Models\Extension::where('extension', 'Backups')->where('type', 'other')->firstOrFail();
    $oldDump = $record->settings()->where('key', 'dump')->value('value');
    $root = $runtime::privateRoot();
    $context = Paymenter\Extensions\Others\Backups\DatabaseConnectionContext::capture();
    $readInput = json_encode(['database_connection' => $context, 'payload' => new stdClass], JSON_THROW_ON_ERROR);
    $childEnvironment = [];
    foreach (array_keys(array_merge(getenv(), $_SERVER, $_ENV)) as $name) {
        if (is_string($name)) { $childEnvironment[$name] = false; }
    }
    $childEnvironment = array_replace($childEnvironment, ['PATH' => '/usr/local/bin:/usr/bin:/bin', 'LANG' => 'C.UTF-8', 'LC_ALL' => 'C.UTF-8', 'TZ' => 'UTC']);
    $coldBridge = new Symfony\Component\Process\Process([PHP_BINARY, $base . '/extensions/Others/Backups/bridge.php', 'read', '--app', $base, '--private-root', $root], $base, $childEnvironment);
    $coldBridge->run();
    $coldCode = Paymenter\Extensions\Others\Backups\Runtime::errorCode($coldBridge->getErrorOutput());
    check(!$coldBridge->isSuccessful() && in_array($coldCode, ['database-driver-unsupported', 'unsupported-database', 'database-connection-failed'], true),
        'scrubbed bridge unexpectedly resolved a database absent from .env');
    $bridgeRead = new Symfony\Component\Process\Process([PHP_BINARY, $base . '/extensions/Others/Backups/bridge.php', 'read', '--database-connection-stdin', '--app', $base, '--private-root', $root], $base, $childEnvironment, $readInput);
    $bridgeRead->mustRun();
    $bridgeEnvelope = json_decode($bridgeRead->getOutput(), true, 32, JSON_THROW_ON_ERROR);
    check(($bridgeEnvelope['database']['driver'] ?? null) === 'mariadb'
        && ($bridgeEnvelope['database']['name'] ?? null) === 'paymenter_fixture',
        'active database context did not reach the bridge envelope');
    $oldCredentials = $bridgeEnvelope['credentials'] ?? [];
    $credentials = ['access_key' => 'ENV-ONLY-FIXTURE-ACCESS', 'secret_key' => 'ENV-ONLY-FIXTURE-SECRET'];
    $nativeSave = static function (array $settings, ?array $secrets = null) use ($runtime) {
        try {
            $result = $runtime::saveConfiguration($settings, $secrets);
        } catch (Throwable $error) {
            $cause = $error instanceof Paymenter\Extensions\Others\Backups\EngineCommandException
                ? $error->cause : null;
            $outcome = preg_match('/^[a-z0-9][a-z0-9-]{0,63}$/D', $error->getMessage())
                ? $error->getMessage() : 'save-failed';
            fwrite(STDERR, 'Native Save diagnostic: ' . json_encode([
                'outcome' => $outcome,
                'cause' => $runtime::safeWriterCause($cause) ?? 'unrecognized',
            ], JSON_THROW_ON_ERROR) . "\n");
            throw $error;
        }
        if (($result['updated'] ?? false) !== true) {
            fwrite(STDERR, 'Native Save diagnostic: ' . json_encode([
                'outcome' => $runtime::safeWriterCause($result['error'] ?? null) ?? 'config-write-outcome-unknown',
                'cause' => $runtime::safeWriterCause($result['writer_cause'] ?? null) ?? 'unrecognized',
            ], JSON_THROW_ON_ERROR) . "\n");
        }
        return $result;
    };
    try {
        $saved = $nativeSave(['dump' => '/usr/bin/mysqldump'], $credentials);
        check(($saved['updated'] ?? false) === true && $record->settings()->where('key', 'dump')->value('value') === '/usr/bin/mysqldump',
            'environment-only native writer did not persist settings');
    } finally {
        try {
            if ($oldCredentials) { $runtime::credentials($oldCredentials); }
            else { $runtime::credentials(['clear' => true]); }
        } finally {
            if ($oldDump === null) { $record->settings()->where('key', 'dump')->delete(); }
            else { $nativeSave(['dump' => $oldDump]); }
        }
    }
    echo json_encode(['env_only_mariadb_save' => true]) . "\n";
} elseif ($mode === 'check') {
    $sheetInstalled = $base . '/extensions/Others/Backups';
    require __DIR__ . '/sheet_rows.php';
    // Many Livewire renders of a large page in one process.
    ini_set('memory_limit', '512M');
    $record = App\Models\Extension::where('extension', 'Backups')->firstOrFail();
    check(!$record->settings()->where('encrypted', true)->exists(), 'encrypted native secret row');
    foreach ($record->settings as $setting) { check(!str_contains($setting->value ?? '', 'CREDENTIAL-CANARY'), 'credential in native row'); }
    $root = $record->settings()->where('key', 'private_root')->value('value');
    $process = new Symfony\Component\Process\Process([PHP_BINARY, $base . '/extensions/Others/Backups/bridge.php', 'read', '--app', $base, '--private-root', $root]);
    $process->mustRun();
    $cold = json_decode($process->getOutput(), true, 32, JSON_THROW_ON_ERROR);
    check($cold['framework']['timezone'] === config('app.timezone'), 'cold timezone differs');
    check($cold['framework']['app_url'] === config('app.url'), 'cold URL differs');
    check($cold['database']['name'] === Illuminate\Support\Facades\DB::connection()->getConfig('database'), 'cold DB differs');
    $extension = App\Helpers\ExtensionHelper::getExtension('other', 'Backups', $record->settings);
    foreach ($record->settings as $setting) { check((string) $setting->value === (string) $extension->config($setting->key), 'native config differs'); }
    $admin = App\Models\User::where('email', 'fixture@example.invalid')->firstOrFail();
    Illuminate\Support\Facades\Auth::login($admin);
    Filament\Facades\Filament::setCurrentPanel(Filament\Facades\Filament::getPanel('admin'));
    check(Paymenter\Extensions\Others\Backups\Admin\Pages\Backups::canAccess(), 'admin denied');
    $page = Paymenter\Extensions\Others\Backups\Admin\Pages\Backups::class;
    $nativeRows = fn () => $record->settings()->pluck('value', 'key')->all();
    // Replay the exact schema action context a browser sends from rendered HTML.
    $schemaAction = function ($livewire, string $name) {
        $html = $livewire->html();
        check((bool) preg_match("/mountAction\('" . preg_quote($name, '/') . "', \{\}, JSON\.parse\('([^']*)'\)\)/", $html, $match), 'rendered action missing: ' . $name);
        return json_decode(json_decode('"' . $match[1] . '"'), true, 8, JSON_THROW_ON_ERROR);
    };
    $keyFile = fn () => $root . '/' . ($record->settings()->where('key', 'credentials_file')->value('value') ?? 'credentials.json');
    $digest = fn () => is_file($keyFile()) ? hash_file("sha256", $keyFile()) : null;
    $secretFields = fn ($livewire) => array_filter([...array_values($livewire->get('s3Keys') ?? []), $livewire->get('encryptionInput.passphrase')], fn ($value) => $value !== null && $value !== '');

    $save = function (array $updates, bool $refreshGuard = true) use ($page, $record) {
        $livewire = Livewire\Livewire::test($page);
        $fullSchedule = $updates['settings.full_schedule'] ?? $record->settings()->where('key', 'full_schedule')->value('value') ?? 'off';
        if ($fullSchedule !== 'off' && $refreshGuard) {
            check(Illuminate\Support\Facades\Artisan::call('backups:guard') === 0, 'billing guard refresh failed');
        }
        $livewire->update(calls: [['method' => 'saveSettings', 'params' => []]], updates: $updates);
        return $livewire;
    };
    $notices = function () {
        $items = takeFixtureNotifications();
        return array_map(static fn ($item) => ['status' => $item['status'] ?? null, 'title' => $item['title'] ?? '', 'body' => (string) ($item['body'] ?? '')], $items);
    };
    $repairDisclosed = static fn (string $key) => array_filter($notices(), static fn ($n) =>
        $n['status'] === 'warning' && str_contains($n['body'], Paymenter\Extensions\Others\Backups\Settings::name($key))) !== [];
    $partials = fn ($livewire) => html_entity_decode(implode("\n", $livewire->effects['partials'] ?? []));
    $text = fn ($livewire) => html_entity_decode($livewire->html());
    $bridgeRead = function () use ($process) { $process->mustRun(); return json_decode($process->getOutput(), true, 32, JSON_THROW_ON_ERROR); };
    takeFixtureNotifications();

    // The web request still holds the authorized role, but the cold native
    // writer reloads the actor after a permission change and must report why it refused.
    $admin->load('role');
    $adminRoleId = $admin->role_id;
    $limitedRole = App\Models\Role::create(['name' => 'writer-cause-limited-' . bin2hex(random_bytes(4)), 'permissions' => ['admin.extensions.viewAny']]);
    $writerCauseKeep = (int) $record->settings()->where('key', 'retention_keep_full')->value('value');
    $writerCauseNextKeep = $writerCauseKeep + 1;
    try {
        App\Models\User::whereKey($admin->id)->update(['role_id' => $limitedRole->id]);
        Illuminate\Support\Facades\Auth::login($admin);
        $writerCausePage = $save(['settings.retention_keep_full' => $writerCauseNextKeep]);
        $writerCauseNotices = $notices();
        $writerCauseNotice = array_values(array_filter($writerCauseNotices, static fn ($item) => $item['status'] === 'danger'))[0] ?? null;
        check(is_array($writerCauseNotice) && str_contains($writerCauseNotice['body'], 'Writer cause: actor-not-authorized.'),
            'Save notice did not show the bounded native writer cause');
        check(str_contains($text($writerCausePage), 'Writer cause: actor-not-authorized.'),
            'Overview did not render the native writer cause after Save');
        check((int) $record->settings()->where('key', 'retention_keep_full')->value('value') === $writerCauseKeep,
            'Unauthorized native writer changed settings');

        App\Models\User::whereKey($admin->id)->update(['role_id' => $adminRoleId]);
        $admin->unsetRelation('role');
        Illuminate\Support\Facades\Auth::login($admin);
        $retry = $save(['settings.retention_keep_full' => $writerCauseNextKeep]);
        check((int) $record->settings()->where('key', 'retention_keep_full')->value('value') === $writerCauseNextKeep,
            'Authorized retry did not save');
        $record->settings()->where('key', 'retention_keep_full')->update(['value' => (string) $writerCauseKeep]);
    } finally {
        App\Models\User::whereKey($admin->id)->update(['role_id' => $adminRoleId]);
        $admin->unsetRelation('role');
        Illuminate\Support\Facades\Auth::login($admin);
        $limitedRole->delete();
        $record->settings()->where('key', 'retention_keep_full')->update(['value' => (string) $writerCauseKeep]);
    }

    // A stale authorized web actor must be refused when the native process
    // cannot resolve the actor ID from the database.
    $admin->load('role');
    $missingActor = clone $admin;
    $missingActor->setAttribute($missingActor->getKeyName(), (int) App\Models\User::max('id') + 1);
    Illuminate\Support\Facades\Auth::login($missingActor);
    $missingActorKeep = (int) $record->settings()->where('key', 'retention_keep_full')->value('value');
    $missingActorNextKeep = $missingActorKeep + 1;
    $missingActorRows = $nativeRows();
    try {
        try {
            $missingActorResult = Paymenter\Extensions\Others\Backups\Runtime::saveConfiguration(['retention_keep_full' => $missingActorNextKeep]);
        } catch (Paymenter\Extensions\Others\Backups\EngineCommandException $error) {
            $missingActorResult = ['updated' => false, 'cause' => $error->cause];
        }
        check(($missingActorResult['updated'] ?? true) === false
            && ($missingActorResult['cause'] ?? $missingActorResult['writer_cause'] ?? null) === 'actor-login-failed',
            'Missing native actor did not report the bounded login failure');
        check($nativeRows() === $missingActorRows, 'Missing native actor changed settings rows');
    } finally {
        Illuminate\Support\Facades\Auth::login($admin);
        if ($nativeRows() !== $missingActorRows) {
            $restored = Paymenter\Extensions\Others\Backups\Runtime::saveConfiguration(['retention_keep_full' => $missingActorKeep]);
            check(($restored['updated'] ?? false) === true, 'Admin could not restore the setting the missing actor changed');
        }
    }

    // Fields explain themselves; no field opens a help dialog.
    $fresh = Livewire\Livewire::test($page);
    check(!str_contains($fresh->html(), "mountAction('cronLockHelp'") && !str_contains($fresh->html(), 'Help for '), 'field help dialog returned');
    // The billing window is shown as clock times for a scheduled full backup.
    $fresh->set('settings.full_schedule', 'daily');
    check(str_contains($text($fresh), 'Full backups won\'t start between'), 'billing window not shown as clock times');

    // A malformed saved row falls back visibly and is repaired by Save, with a named warning.
    $originalKeep = $record->settings()->where('key', 'retention_keep_full')->value('value');
    $record->settings()->where('key', 'retention_keep_full')->update(['value' => 'malformed-fixture']);
    $save([]);
    check((int) $record->settings()->where('key', 'retention_keep_full')->value('value') === Paymenter\Extensions\Others\Backups\Settings::DEFAULTS['retention_keep_full'], 'Saving defaults did not repair malformed native row');
    check($repairDisclosed('retention_keep_full'), 'Malformed row repair was not disclosed');
    $record->settings()->where('key', 'retention_keep_full')->update(['value' => $originalKeep]);
    // Hidden malformed JSON still reaches authoritative config validation and repair.
    $hiddenOriginal = $record->settings()->whereIn('key', ['full_weekdays', 'full_schedule'])->pluck('value', 'key')->all();
    $record->settings()->where('key', 'full_schedule')->update(['value' => 'off']);
    $record->settings()->where('key', 'full_weekdays')->update(['value' => 'invalid-json']);
    $process->mustRun();
    $invalidCold = json_decode($process->getOutput(), true);
    check($invalidCold['settings']['full_weekdays'] === 'invalid-json', 'Cold bridge silently changed malformed weekdays');
    $invalidEngine = new Symfony\Component\Process\Process([
        $invalidCold['tools']['python'], '-I', $base . '/extensions/Others/Backups/runtime/cli.py',
        '--app', $base, '--private-root', $root, '--php', PHP_BINARY, 'config', 'validate',
    ]);
    $invalidEngine->run();
    check($invalidEngine->getExitCode() !== 0 && str_contains($invalidEngine->getOutput() . $invalidEngine->getErrorOutput(), 'config-invalid'), 'Malformed weekdays did not refuse ordinary engine validation');
    $hiddenRepair = $save([]);
    check($hiddenRepair->instance()->getErrorBag()->isEmpty() && $record->settings()->where('key', 'full_weekdays')->value('value') === '[6]', 'Saving defaults did not repair hidden malformed weekdays');
    check($repairDisclosed('full_weekdays'), 'Malformed weekday repair was not disclosed');
    foreach ($hiddenOriginal as $key => $value) { $record->settings()->where('key', $key)->update(['value' => $value]); }

    // Engine-matching field rules refuse before any native write.
    $before = $nativeRows();
    check(Illuminate\Support\Facades\Artisan::call('backups:guard') === 0, 'stale-guard fixture setup failed');
    $guardPath = $root . '/billing-guard.json';
    $staleGuard = json_decode(file_get_contents($guardPath), true, 16, JSON_THROW_ON_ERROR);
    $staleGuard['generated_at'] = time() - 1000;
    file_put_contents($guardPath, json_encode($staleGuard, JSON_THROW_ON_ERROR));
    // Model an existing running schedule; unrelated repairs remain saveable before commissioning.
    $record->settings()->where('key', 'full_schedule')->update(['value' => 'daily']);
    $staleSave = $save(['settings.retention_keep_full' => (int) $before['retention_keep_full'] + 1], false);
    check($staleSave->instance()->getErrorBag()->isEmpty() && $record->settings()->where('key', 'full_schedule')->value('value') === 'daily',
        'stale billing guard blocked Settings Save');
    $notices();
    check(Illuminate\Support\Facades\Artisan::call('backups:guard') === 0, 'billing guard restore failed');
    $save(['settings.full_schedule' => $before['full_schedule'], 'settings.retention_keep_full' => (int) $before['retention_keep_full']]);
    check($nativeRows() === $before, 'stale-guard Save test did not restore native rows');
    foreach ([['settings.retention_keep_full', 0, 'settings.retention_keep_full'], ['settings.local_byte_budget', 0, 'settings.local_byte_budget'],
              ['settings.capture_timeout', '1.5', 'settings.capture_timeout'], ['settings.job_lock_paths', 'relative.lock', 'settings.job_lock_paths'],
              ['settings.database_minute', 60, null], ['settings.s3_endpoint', 'http://fixture.invalid', null]] as [$field, $value, $errorKey]) {
        $attempt = $save([$field => $value]);
        if ($errorKey) { check($attempt->instance()->getErrorBag()->has($errorKey), 'invalid setting accepted: ' . $field); }
        check($nativeRows() === $before, 'invalid setting reached native rows: ' . $field);
    }
    $weekly = $save(['settings.full_schedule' => 'weekly', 'settings.full_weekdays' => []]);
    check($weekly->instance()->getErrorBag()->has('settings.full_weekdays') && $nativeRows() === $before, 'weekly schedule without days accepted');
    $neither = $save(['settings.keep_local' => false, 'settings.upload_s3' => false]);
    check($neither->instance()->getErrorBag()->has('settings.keep_local') && $nativeRows() === $before, 'storage with no place accepted');
    // A billing overlap may be configured while Off; activation still needs host readiness.
    $overlap = $save(['settings.full_time' => '23:59']);
    check($overlap->instance()->getErrorBag()->isEmpty() && $nativeRows()['full_schedule'] === 'off'
        && $nativeRows()['full_time'] === '23:59', 'billing overlap blocked Settings Save');
    $save(['settings.full_schedule' => $before['full_schedule'], 'settings.full_time' => $before['full_time']]);
    check($nativeRows() === $before, 'billing-window test did not restore native rows');
    $notices();

    // A valid save writes only changed native rows and never touches credentials.
    config(['audit.console' => true]); // This CLI process stands in for an admin web request.
    $credentialDigest = $digest();
    $save(['settings.full_schedule' => 'daily']);
    check($nativeRows() === $before && array_filter($notices(), static fn ($n) => $n['status'] === 'danger') !== [],
        'uncommissioned schedule activation did not refuse visibly before native publication');
    $changedKeys = ['full_weekdays', 'retention_keep_database', 'job_lock_paths'];
    $livewire = $save(['settings.full_weekdays' => ['6', '0'], 'settings.retention_keep_database' => 4,
        'settings.job_lock_paths' => "/fixture/a.lock\n\n /fixture/b.lock "]);
    check($livewire->instance()->getErrorBag()->isEmpty(), 'valid page settings refused: ' . json_encode($livewire->instance()->getErrorBag()->toArray()));
    $after = $nativeRows();
    check($after['full_schedule'] === 'off' && $after['retention_keep_database'] === '4' && json_decode($after['full_weekdays'], true) === [0, 6]
        && json_decode($after['job_lock_paths'], true) === ['/fixture/a.lock', '/fixture/b.lock'], 'page settings not persisted in engine form: ' . json_encode(array_intersect_key($after, array_flip($changedKeys))));
    check(array_diff_key($after, array_flip($changedKeys)) === array_diff_key($before, array_flip($changedKeys)), 'page save changed unrelated rows');
    // The Checks rail renders each installation check as a step: its name, then its state's tone, or none while pending.
    $installation = new DOMDocument;
    $installation->loadHTML(Livewire\Livewire::test($page)->html(), LIBXML_NOERROR | LIBXML_NOWARNING | LIBXML_NONET);
    $installationXPath = new DOMXPath($installation);
    $installationRows = [];
    $fixtureChecks = Paymenter\Extensions\Others\Backups\Runtime::command(['overview'])['configuration']['installation']['checks'];
    // Match whole class names: domains-panel-step-t must not also match its wrapper, domains-panel-step-tx.
    $piece = static fn (string $name) => 'contains(concat(" ", normalize-space(@class), " "), " ' . $name . ' ")';
    foreach ($installationXPath->query('//*[@id="checks"]//li[' . $piece('domains-panel-step') . ']') as $row) {
        $titles = $installationXPath->query('.//*[' . $piece('domains-panel-step-t') . ']', $row);
        $words = $installationXPath->query('.//*[' . $piece('domains-panel-step-w') . ']', $row);
        check($titles !== false && $titles->length === 1 && $words !== false, 'Installation check has no unique title');
        $installationRows[trim(preg_replace('/\s+/', ' ', $titles->item(0)->textContent))][] = [
            $words->length, $row->getAttribute('data-domains-tone'),
        ];
    }
    foreach (Paymenter\Extensions\Others\Backups\Messages::INSTALLATION_CHECKS as $key => $label) {
        $values = $installationRows[$label] ?? [];
        if ($key === 'scheduler') {
            check(count($values) === 1 && $values[0][0] === 1 && in_array($values[0][1], ['ok', 'warn'], true), 'Cron check has no unique state');
            continue;
        }
        check(isset($fixtureChecks[$key]['state']), 'Installation fixture has no state: ' . $key);
        $expected = match ($fixtureChecks[$key]['state']) { 'ready' => [1, 'ok'], 'pending' => [0, ''], default => [1, 'err'] };
        // A health check that never ran needs setup. A stale one has failed.
        if ($key === 'observer' && $fixtureChecks[$key]['state'] === 'missing' && $fixtureChecks[$key]['code'] === 'observer-not-run') {
            $expected = [1, 'warn'];
        }
        // Healthy local storage and a switched-off S3 destination do not need a check.
        if (($key === 'local_storage' && $fixtureChecks[$key]['state'] === 'ready') || ($key === 'offsite' && $after['upload_s3'] !== '1')) {
            check($values === [], 'Non-applicable installation check shown: ' . $label);
            continue;
        }
        // An enabled S3 destination names its state while setup is unfinished.
        if ($key === 'offsite' && $fixtureChecks[$key]['state'] === 'pending') {
            $expected = [1, 'warn'];
            check(count($values) === 1 && $values[0] === $expected, 'Installation check has no unique expected state: ' . $label);
            continue;
        }
        check(count($values) === 1 && $values[0] === $expected, 'Installation check has no unique expected state: ' . $label);
    }
    check($after['local_byte_budget'] === $before['local_byte_budget'], 'unchanged byte limit rewritten');
    // Space settings are entered in GiB and stored in bytes.
    $save(['settings.local_byte_budget' => '1.5']);
    check($nativeRows()['local_byte_budget'] === (string) (int) (1.5 * 1073741824), 'GiB space limit not stored in bytes');
    $save(['settings.local_byte_budget' => $before['local_byte_budget'] / 1073741824]);
    check($digest() === $credentialDigest, 'settings save touched credentials');
    check(App\Models\Audit::where('auditable_type', (new App\Models\Setting)->getMorphClass())->get()->contains(
        static fn ($audit) => json_decode($audit->new_values['value'] ?? '', true) === [0, 6]
    ), 'page settings bypassed native auditing');
    $save(['settings.job_lock_paths' => '']);
    check($nativeRows()['job_lock_paths'] === '[]', 'line list could not be cleared');
    $notices();

    // S3 keys are saved with settings, write-only, and validated as a complete pair before anything is written.
    $secrets = ['s3Keys.access_key' => 'ACCESS-CREDENTIAL-CANARY', 's3Keys.secret_key' => 'SECRET-CREDENTIAL-CANARY', 's3Keys.session_token' => 'TOKEN-CREDENTIAL-CANARY'];
    $s3Settings = ['settings.upload_s3' => true, 'settings.s3_bucket' => 'fixture-bucket', 'settings.s3_encryption' => false, 'settings.plaintext_offsite_acknowledged' => true];
    $rowsBeforeS3 = $nativeRows();
    $partial = $save([...$s3Settings, 's3Keys.access_key' => 'FAILURE-CREDENTIAL-CANARY', 's3Keys.secret_key' => '']);
    check($partial->instance()->getErrorBag()->has('s3Keys.secret_key'), 'missing secret key accepted');
    check($secretFields($partial) === [] && !str_contains($partial->html(), 'CREDENTIAL-CANARY'), 'validation error returned secret input');
    check($nativeRows() === $rowsBeforeS3 && $digest() === $credentialDigest, 'incomplete key pair wrote settings or credentials');
    $unacknowledged = $save([...$s3Settings, 'settings.plaintext_offsite_acknowledged' => false, ...$secrets]);
    check($unacknowledged->instance()->getErrorBag()->has('settings.plaintext_offsite_acknowledged') && $nativeRows() === $rowsBeforeS3, 'unencrypted uploads accepted without confirmation');
    $livewire = $save([...$s3Settings, ...$secrets]);
    check($livewire->instance()->getErrorBag()->isEmpty() && $nativeRows()['upload_s3'] === '1' && $nativeRows()['s3_encryption'] === '0', 'S3 settings not saved');
    check($secretFields($livewire) === [] && !str_contains($livewire->html(), 'CREDENTIAL-CANARY'), 'S3 key save kept input');
    $bound = $bridgeRead();
    check($bound['credentials'] === ['access_key' => 'ACCESS-CREDENTIAL-CANARY', 'secret_key' => 'SECRET-CREDENTIAL-CANARY', 'session_token' => 'TOKEN-CREDENTIAL-CANARY'], 'S3 keys not stored');
    check(!str_contains(file_get_contents($keyFile()), 'CREDENTIAL-CANARY'), 'private credentials not encrypted');
    check(array_values(array_filter(scandir($root), static fn ($name) => preg_match('/^credentials(-[0-9a-f]{32})?\.json$/', $name))) === [basename($keyFile())],
        'Save left a key file no row names');
    $credentialDigest = $digest();
    // Saved keys are not required again, and a settings-only save leaves them untouched.
    $livewire = $save(['settings.s3_region' => 'eu-west-1']);
    check($livewire->instance()->getErrorBag()->isEmpty() && $digest() === $credentialDigest, 'settings-only save required or rewrote saved keys');
    $livewire->update(calls: [['method' => '$refresh', 'params' => []]], updates: $secrets);
    check($secretFields($livewire) === [] && !str_contains($livewire->html(), 'CREDENTIAL-CANARY'), 'unrelated response returned S3 input');
    $notices();

    // An unreadable store refuses replacement keys and stays as it is.
    $encryptedBackup = json_decode(file_get_contents($keyFile()), true);
    Paymenter\Extensions\Others\Backups\PrivateStore::atomic($keyFile(), array_replace($encryptedBackup, ['payload' => 'unreadable-fixture-ciphertext']));
    $unreadable = $digest();
    $beforeRefusal = $nativeRows();
    $notices();
    $refused = $save([...$secrets, 'settings.retention_keep_full' => ((int) $beforeRefusal['retention_keep_full']) + 1]);
    check($digest() === $unreadable && $secretFields($refused) === [], 'unreadable store overwritten or input kept');
    check($refused->instance()->getErrorBag()->isEmpty(), 'unreadable-store scenario stopped at form validation');
    $refusalNotices = $notices();
    check(array_filter($refusalNotices, static fn ($n) => $n['status'] === 'danger' && $n['title'] === 'Settings not saved'
        && $n['body'] === Paymenter\Extensions\Others\Backups\Messages\Codes::error('credentials-unreadable')) !== [],
        'unreadable store did not report its complete cause-free Save refusal');
    check(array_filter($refusalNotices, static fn ($n) => $n['status'] === 'success') === [], 'unreadable-store refusal reported success');
    check($nativeRows() === $beforeRefusal, 'unreadable-store refusal changed native settings');
    Paymenter\Extensions\Others\Backups\PrivateStore::atomic($keyFile(), $encryptedBackup);
    $removal = Livewire\Livewire::test($page);
    $removal->call('mountAction', 'removeS3Keys', [], $schemaAction($removal, 'removeS3Keys'))->call('callMountedAction');
    $removed = $bridgeRead();
    check($removed['credentials'] === [], 'S3 key removal left keys');

    // Encrypted uploads: Save creates a recovery key, shows it only inside its dialog, and confirmation activates it.
    $encrypted = $save([...$s3Settings, 'settings.s3_encryption' => true, 'settings.plaintext_offsite_acknowledged' => false, ...$secrets]);
    check($encrypted->instance()->getErrorBag()->isEmpty() && $nativeRows()['s3_encryption'] === '1' && $nativeRows()['plaintext_offsite_acknowledged'] === '0', 'encrypted S3 settings not saved');
    // The key renders only after the confirmed Show step: a direct mount or ?action= link reveals nothing.
    $direct = Livewire\Livewire::test($page);
    $direct->call('mountAction', 'recoveryKey');
    check(!preg_match('/\b[0-9a-f]{64}\b/', $partials($direct)) && ($direct->get('mountedActions') ?? []) === [], 'recovery key revealed without the Show confirmation');
    $notices();
    // The dialog opens from the browser after the saved page renders.
    check(str_contains(json_encode($encrypted->effects['xjs'] ?? []), 'showRecoveryKey'), 'new recovery key was not offered right after saving');
    $encrypted->call('mountAction', 'showRecoveryKey')->call('callMountedAction');
    $shown = $partials($encrypted);
    check((bool) preg_match('/\b[0-9a-f]{64}\b/', $shown), 'recovery key dialog did not show the key');
    preg_match('/\b[0-9a-f]{64}\b/', $shown, $match);
    $snapshot = json_encode($encrypted->snapshot);
    check(!str_contains($snapshot, $match[0]) || str_contains($snapshot, '"recoveryFingerprint":"' . $match[0] . '"'), 'recovery key reached Livewire state');
    $key = Paymenter\Extensions\Others\Backups\Runtime::command(['overview'])['configuration']['encryption']['key'] ?? [];
    check(($key['state'] ?? null) === 'pending' || filled($key['pending_short'] ?? null), 'generated key is not pending confirmation');
    $confirm = Livewire\Livewire::test($page);
    $confirm->call('mountAction', 'acknowledgeRecoveryKey', [], $schemaAction($confirm, 'acknowledgeRecoveryKey'));
    $confirm->call('callMountedAction');
    check($confirm->instance()->getErrorBag()->has('mountedActions.0.data.saved'), 'recovery key confirmed without the checkbox');
    $confirm->set('mountedActions.0.data.saved', true)->call('callMountedAction');
    $key = Paymenter\Extensions\Others\Backups\Runtime::command(['overview'])['configuration']['encryption']['key'] ?? [];
    check(($key['state'] ?? null) === 'active' && ($key['acknowledged'] ?? false) === true, 'recovery key confirmation did not activate the key');
    $save(['settings.upload_s3' => false]);
    check($nativeRows()['upload_s3'] === '0', 'uploads could not be turned off');
    $credentialDigest = $digest();
    $notices();

    // Ordinary Save must not turn a malformed privacy guard into an empty list.
    $oldDocroots = $record->settings()->where('key', 'extra_docroots')->value('value');
    $record->settings()->where('key', 'extra_docroots')->update(['value' => 'invalid-json']);
    $guardRows = $nativeRows();
    $guardPage = $save([]);
    check($nativeRows() === $guardRows && ($guardPage->instance()->getErrorBag()->has('settings.confirm_public_directories')
        || $guardPage->instance()->getErrorBag()->has('settings.extra_docroots')), 'Page silently defaulted malformed document-root guard');
    check(str_contains($text($guardPage), 'Public web folders need correction'), 'Malformed guard repair not offered in Backups settings');
    $process->run();
    check($process->getExitCode() !== 0 && str_contains($process->getErrorOutput(), 'document-roots-invalid'), 'Malformed document-root guard did not return its safe code');
    $invalidRepair = $save(['settings.extra_docroots' => 'relative', 'settings.confirm_public_directories' => true]);
    check(!$invalidRepair->instance()->getErrorBag()->isEmpty() && $nativeRows() === $guardRows && $digest() === $credentialDigest, 'Invalid privacy repair changed state');
    $guardEditor = $save(['settings.extra_docroots' => implode("\n", json_decode($oldDocroots, true)), 'settings.confirm_public_directories' => true]);
    check($guardEditor->instance()->getErrorBag()->isEmpty() && $record->settings()->where('key', 'extra_docroots')->value('value') === $oldDocroots, 'Explicit confirmed privacy repair failed');
    check($digest() === $credentialDigest, 'Privacy repair changed credentials');

    // The real upstream lifecycle page cannot edit configuration, even with forged state.
    $native = Livewire\Livewire::test(App\Admin\Resources\ExtensionResource\Pages\EditExtension::class, ['record' => $record->getRouteKey()]);
    check(!str_contains($native->html(), 'CREDENTIAL-CANARY'), 'native editor secret leak');
    foreach ($native->instance()->form->getFlatFields() as $field) {
        check(!str_starts_with($field->getName(), 'settings.') || $field->getName() === 'settings.backup_settings', 'native duplicate settings returned');
    }
    // The native card only links to the Backups page; it is not a setting and Save never stores it.
    $pointer = (new Paymenter\Extensions\Others\Backups\Backups)->getConfig();
    check(count($pointer) === 1 && $pointer[0]['name'] === 'backup_settings' && $pointer[0]['type'] === 'placeholder', 'Native settings card is not a single pointer');
    $settingsUrl = Paymenter\Extensions\Others\Backups\Admin\Pages\Backups::getUrl(['tab' => 'settings']);
    check(str_contains($native->html(), 'href="' . e($settingsUrl) . '"'), 'Native settings card does not link to the Settings tab');
    $lifecycleRows = Paymenter\Extensions\Others\Backups\SettingsWriter::snapshot($record);
    $privateHashes = static function () use ($root): array {
        $hashes = [];
        foreach (new RecursiveIteratorIterator(new RecursiveDirectoryIterator($root, FilesystemIterator::SKIP_DOTS)) as $file) {
            if ($file->isFile()) { $hashes[$file->getPathname()] = hash_file('sha256', $file->getPathname()); }
        }
        ksort($hashes); return $hashes;
    };
    $lifecyclePrivate = $privateHashes();
    $native->call('save');
    check($native->instance()->getErrorBag()->isEmpty(), 'native edit save has errors: ' . json_encode($native->instance()->getErrorBag()->toArray()));
    check($digest() === $credentialDigest, 'native editor changed credentials');
    check(Paymenter\Extensions\Others\Backups\SettingsWriter::snapshot($record) === $lifecycleRows && !$record->settings()->where('key', 'backup_settings')->exists(), 'Native Save stored the settings card');
    foreach (['data.settings.retention_keep_full' => '0', 'data.settings.full_weekdays' => '[7]', 'data.settings.database_every_hours' => '5', 'data.settings.extra_docroots' => '["relative"]', 'data.settings.private_root' => $base . '/public', 'data.settings.s3_secret_key' => 'FORGED-SECRET', 'data.settings.backup_settings' => 'FORGED-POINTER'] as $field => $value) {
        $invalid = Livewire\Livewire::test(App\Admin\Resources\ExtensionResource\Pages\EditExtension::class, ['record' => $record->getRouteKey()]);
        $invalid->update(calls: [['method' => 'save', 'params' => []]], updates: [$field => $value]);
        check(Paymenter\Extensions\Others\Backups\SettingsWriter::snapshot($record) === $lifecycleRows
            && $privateHashes() === $lifecyclePrivate && $digest() === $credentialDigest, 'Native lifecycle Save mutated settings/private state: ' . $field);
    }
    foreach ([false, true] as $enabled) {
        Livewire\Livewire::test(App\Admin\Resources\ExtensionResource\Pages\EditExtension::class, ['record' => $record->getRouteKey()])
            ->set('data.enabled', $enabled)->call('save');
        check((bool) $record->fresh()->enabled === $enabled && Paymenter\Extensions\Others\Backups\SettingsWriter::snapshot($record) === $lifecycleRows
            && $privateHashes() === $lifecyclePrivate, 'Native lifecycle toggle changed configuration/private state');
    }
    $additionalDocroot = dirname($base) . '/additional-site-public';
    if (!is_dir($additionalDocroot)) { mkdir($additionalDocroot, 0700); }
    $native = $save(['settings.extra_docroots' => $additionalDocroot]);
    check($native->instance()->getErrorBag()->isEmpty(), 'Backups docroot edit invalid');
    $policy = json_decode(file_get_contents($root . '/policy.json'), true);
    check(in_array(realpath($additionalDocroot), $policy['extra_docroots'], true), 'Backups GUI docroot did not refresh offline policy');
    check($digest() === $credentialDigest, 'docroot edit changed credentials');

    // Standalone CLI can correct an unusable stored pin while explicitly bound
    // to the existing canonical private directory. It cannot select a new one.
    $canonicalIdentity = file_get_contents($root . '/installation.json');
    $rootAlias = $root . '-alias';
    check(!file_exists($rootAlias) && !is_link($rootAlias) && symlink($root, $rootAlias), 'Private-root alias fixture not isolated');
    $cliCommand = [
        $record->settings()->where('key', 'python')->value('value') ?: '/usr/bin/python3', '-I',
        $base . '/extensions/Others/Backups/runtime/cli.py', '--app', $base, '--private-root', $root,
        '--php', PHP_BINARY];
    $cli = new Symfony\Component\Process\Process([...$cliCommand, 'config', 'set'], $base);
    $cli->setTimeout(40);
    try {
        foreach ([$rootAlias, dirname($root) . '/../' . basename(dirname($root)) . '/' . basename($root), '../' . basename(dirname($root)) . '/' . basename($root)] as $invalidRoot) {
            $record->settings()->where('key', 'private_root')->update(['value' => $invalidRoot]);
            try {
                Paymenter\Extensions\Others\Backups\Runtime::privateRoot();
                throw new LogicException('Unusable stored private root became a web authority');
            } catch (RuntimeException $error) { check($error->getMessage() === 'private-root-invalid', 'Unusable root failure was not explicit'); }
            $identified = new Symfony\Component\Process\Process([...$cliCommand, 'status'], $base);
            $identified->setTimeout(10); $identified->run();
            check($identified->isSuccessful() && ($status = json_decode($identified->getOutput(), true))['initialized'] === true
                && $status['installation_uuid'] === json_decode($canonicalIdentity, true)['installation_uuid'],
                'Standalone status did not identify the known existing UUID before correction');
            $beforeRepair = Paymenter\Extensions\Others\Backups\SettingsWriter::snapshot($record);
            $cli->setInput(json_encode(['settings' => ['private_root' => $root . '-different']], JSON_THROW_ON_ERROR)); $cli->run();
            check(!$cli->isSuccessful() && str_contains($cli->getErrorOutput(), 'private-root-move-refused')
                && Paymenter\Extensions\Others\Backups\SettingsWriter::snapshot($record) === $beforeRepair,
                'Explicit CLI root repair allowed a move or changed native rows on refusal');
            $cli->setInput(json_encode(['settings' => ['private_root' => $root]], JSON_THROW_ON_ERROR)); $cli->run();
            check($cli->isSuccessful() && ($result = json_decode($cli->getOutput(), true))['updated'] === true
                && $record->settings()->where('key', 'private_root')->value('value') === $root,
                'Explicit canonical CLI could not repair unusable saved root: ' . $cli->getErrorOutput());
            check(file_get_contents($root . '/installation.json') === $canonicalIdentity && $digest() === $credentialDigest
                && !file_exists($root . '-different'), 'Canonical CLI repair changed identity/credentials or created a new root');
        }
    } finally { unlink($rootAlias); }

    // Installed Filament rendering is needed to verify the diagnostic is visible immediately.
    $coordinationPath = $root . '/job-coordination.json';
    $coordinationBefore = is_file($coordinationPath) ? file_get_contents($coordinationPath) : null;
    try {
        file_put_contents($coordinationPath, json_encode(['state' => 'unverified', 'checked_at' => time(), 'error' => 'job-uncoordinated'], JSON_THROW_ON_ERROR));
        chmod($coordinationPath, 0600);
        $waiting = Livewire\Livewire::test($page);
        check(str_contains($text($waiting), Paymenter\Extensions\Others\Backups\Messages::JOB_COORDINATION_UNVERIFIED)
            && str_contains($text($waiting), Paymenter\Extensions\Others\Backups\Messages\Codes::error('job-uncoordinated')),
            'Unverified database job locks did not show the specific repair immediately');
    } finally {
        if ($coordinationBefore === null) { unlink($coordinationPath); }
        else { file_put_contents($coordinationPath, $coordinationBefore); chmod($coordinationPath, 0600); }
    }

    $configuredPython = $record->settings()->where('key', 'python')->value('value');
    try {
        $record->settings()->where('key', 'python')->update(['value' => 'python3']);
        try {
            Paymenter\Extensions\Others\Backups\Runtime::command(['status']);
            throw new RuntimeException('relative Python command accepted');
        } catch (RuntimeException $error) { check($error->getMessage() === 'python-binary-invalid', 'relative Python refusal not explicit'); }
        $broken = Livewire\Livewire::test($page);
        check(str_contains($text($broken), 'Backups can\'t start') && str_contains($text($broken), Paymenter\Extensions\Others\Backups\Messages\Codes::error('python-binary-invalid'))
            && str_contains($text($broken), 'paymenter_backups overview --offline') && !str_contains($broken->html(), 'CREDENTIAL-CANARY'), 'engine failure not explained');
    } finally {
        $record->settings()->where('key', 'python')->update(['value' => $configuredPython]);
    }

    // Create backup dialog: readiness and automatic cleanup have separate warnings.
    $dialogState = function () use ($page) {
        $dialog = Livewire\Livewire::test($page);
        $dialog->call('mountAction', 'createBackup');
        $instance = $dialog->instance();
        $schema = (new ReflectionMethod($instance, 'getMountedActionSchema'))->invoke($instance);
        $state = ['submit' => (bool) $instance->getMountedAction()->getModalSubmitAction(), 'text' => '', 'callouts' => [], 'disabled' => []];
        foreach ($schema->getFlatComponents() as $component) {
            if ($component instanceof Filament\Schemas\Components\Callout && $component->isVisible()) {
                $state['callouts'][] = [$component->getStatus(), array_map(static fn ($action) => $action->getName(), $component->getFooterActions())];
                $state['text'] .= $component->getHeading() . ' ' . $component->getDescription();
            } elseif ($component instanceof Filament\Forms\Components\Select) {
                foreach ($component->getOptions() as $value => $label) { if ($component->isOptionDisabled($value, $label)) { $state['disabled'][] = $value; } }
                $state['selected'] = $component->getState();
            }
        }
        return $state;
    };
    $ddl = $record->settings()->where('key', 'no_concurrent_ddl_acknowledged')->value('value');
    try {
        $record->settings()->where('key', 'no_concurrent_ddl_acknowledged')->update(['value' => '0']);
        $blocked = $dialogState();
        check(!$blocked['submit'] && $blocked['callouts'] === [['warning', ['createBackupSetup']]] && str_contains($blocked['text'], 'Confirm updates don\'t run during backups')
            && substr_count($blocked['text'], 'Confirm updates don\'t run during backups') === 1 && !preg_match('/\b\d+ items?\b/', $blocked['text']),
            'blocked dialog offers submit, counts items or repeats them: ' . $blocked['text']);
        $record->settings()->where('key', 'no_concurrent_ddl_acknowledged')->update(['value' => '1']);
        $partial = $dialogState();
        check($partial['submit'] && $partial['disabled'] === ['full-quiesced'] && $partial['selected'] === 'database-online'
            && $partial['callouts'] === [['warning', ['createBackupSetup']], ['warning', ['createBackupLimits']]]
            && str_contains($partial['text'], 'Full backups aren\'t ready') && !preg_match('/\b\d+ items?\b/', $partial['text']),
            'partially blocked dialog not guided: ' . json_encode($partial));
    } finally {
        $record->settings()->where('key', 'no_concurrent_ddl_acknowledged')->update(['value' => $ddl]);
    }

    // Requests: queued durably with actor and mode; FPM never captures.
    $beforeRequests = glob($root . '/requests/*.json');
    $queue = Livewire\Livewire::test($page);
    $queue->update(calls: [['method' => 'mountAction', 'params' => ['createBackup']]], updates: $secrets);
    $queue->update(calls: [['method' => 'callMountedAction', 'params' => []]], updates: ['mountedActions.0.data.mode' => 'database-online', ...$secrets]);
    check($secretFields($queue) === [], 'request returned secret input');
    $queue->call('mountAction', 'testStorage', [], $schemaAction($queue, 'testStorage'));
    // With nothing to delete, cleanup stays visible but disabled, so the header does not jump.
    check($queue->instance()->applyRetentionAction()->isDisabled(), 'cleanup offered with nothing to delete');
    $spooled = array_map(fn ($path) => json_decode(file_get_contents($path), true), array_values(array_diff(glob($root . '/requests/*.json'), $beforeRequests)));
    check(count($spooled) === 2, 'admin requests not durable: ' . count($spooled));
    $actions = array_count_values(array_column($spooled, 'action'));
    check(($actions['run'] ?? 0) === 1 && ($actions['destination-test'] ?? 0) === 1, 'unexpected request actions');
    foreach ($spooled as $request) {
        check($request['status'] === 'pending' && $request['arguments']['actor'] === $admin->id, 'FPM launched heavy work or lost actor');
        if ($request['action'] === 'run') { check($request['arguments']['mode'] === 'database-online', 'per-backup mode lost'); }
    }
    $queuedView = Livewire\Livewire::test($page);
    $queuedText = $text($queuedView);
    check(str_contains($queuedText, 'Queued') && str_contains($queuedText, 'Waits for the cron job.'), 'queued backup or scheduler wait line not shown');
    check(preg_match('/<a\\b[^>]*href="([^"]+)"[^>]*>See Checks<\\/a>/', $queuedView->html(), $schedulerLink)
        && str_contains($schedulerLink[1], 'tab=backups') && str_contains($schedulerLink[1], '#checks'),
        'queued backup does not link its scheduler wait line to Checks');
    // Phones keep history rows as rows; the table scrolls inside its card.
    check(str_contains($queue->html(), 'backups-history') && !str_contains($queue->html(), 'fi-ta-table-stacked-on-mobile'), 'mobile history stacks instead of scrolling');
    // Without a recent cron check-in the page never promises a start time.
    foreach (['within a minute', 'under a minute'] as $promise) { check(!str_contains($queue->html(), $promise), 'unsupported backup-start timing promise: ' . $promise); }
    check(str_contains($queuedText, 'paymenter_backups() {') && str_contains($queuedText, '/usr/bin/flock -n'), 'settings or help guidance missing');
    // Never a count of setup items.
    check(!preg_match('/need \d+ (items|changes)/', $queuedText), 'setup counts items instead of naming them');
    check(!file_exists($base . '/storage/framework/down') && !glob($root . '/runs/*/journal.json'), 'FPM started capture');
    foreach ($spooled as $request) {
        Paymenter\Extensions\Others\Backups\Runtime::command(['requests', 'cancel', $request['request_id']]);
    }
    foreach (new RecursiveIteratorIterator(new RecursiveDirectoryIterator($base . '/storage', FilesystemIterator::SKIP_DOTS)) as $file) {
        if (!$file->isFile()) { continue; }
        $bytes = file_get_contents($file->getPathname());
        check(!str_contains($bytes, 'SECRET-CREDENTIAL-CANARY'), 'credential persisted in native storage');
    }
    check(config('app.debug') === false, 'native credential fixture debug must be disabled');
    $limited = App\Models\Role::create(['name' => 'no-backups-permission', 'permissions' => ['admin.extensions.viewAny']]);
    $admin->role_id = $limited->id; $admin->save(); $admin->unsetRelation('role');
    check(!Paymenter\Extensions\Others\Backups\Admin\Pages\Backups::canAccess(), 'missing permission admitted');
    $denied = new Paymenter\Extensions\Others\Backups\Admin\Pages\Backups;
    foreach (['mount', 'saveSettings'] as $action) {
        try { $denied->$action(); throw new RuntimeException('missing permission action admitted: ' . $action); }
        catch (Symfony\Component\HttpKernel\Exception\HttpException $error) { check($error->getStatusCode() === 403, 'unexpected permission status'); }
    }
    try { (new Paymenter\Extensions\Others\Backups\Http\DownloadController)('fixture-run'); throw new RuntimeException('download admitted without permission'); }
    catch (Symfony\Component\HttpKernel\Exception\HttpException $error) { check($error->getStatusCode() === 403, 'unexpected download permission status'); }
    foreach (['download', 'recovery-key'] as $routeName) {
        $route = app('router')->getRoutes()->getByName('filament.admin.pages.backups.' . $routeName);
        check($route !== null && in_array(Filament\Http\Middleware\Authenticate::class, $route->gatherMiddleware(), true), $routeName . ' route outside panel authentication');
    }
    $admin->role_id = App\Models\Role::where('name', 'integration-admin')->value('id'); $admin->save();
    echo json_encode(['native_settings' => true, 'cold_matches' => true, 'page_settings_validated_before_persist' => true, 'engine_refusal_mapped' => true,
        'livewire_secrets_clear' => true, 'one_save_with_secrets' => true, 'recovery_key_flow' => true, 'permission_denied' => true, 'fpm_actions_spooled' => true, 'gui_docroot_policy' => true,
        'relative_python_refused' => true, 'create_dialog_guided' => true, 'native_lifecycle_preserved' => true,
        'canonical_cli_repairs_unusable_saved_private_root' => true,
        'download_route_authenticated' => true, 'sheet_rows' => 'installed']) . "\n";
} elseif ($mode === 'ui-history') {
    $admin = App\Models\User::where('email', 'fixture@example.invalid')->firstOrFail();
    Illuminate\Support\Facades\Auth::login($admin);
    Filament\Facades\Filament::setCurrentPanel(Filament\Facades\Filament::getPanel('admin'));
    $page = Paymenter\Extensions\Others\Backups\Admin\Pages\Backups::class;
    $livewire = Livewire\Livewire::test($page);
    $html = $livewire->html();
    $action = $argv[3];
    if ($action === 'render') {
        foreach (array_slice($argv, 4) as $expected) { check(str_contains($html, $expected), 'history missing: ' . $expected); }
        foreach (['archive_path', 'manifest_path', '.tar.gz"', 'owned_markers', 'IDENTIFIED'] as $forbidden) { check(!str_contains($html, $forbidden), 'history exposes ' . $forbidden); }
        echo json_encode(['history_rendered' => true]) . "\n";
    } elseif (in_array($action, ['verifyFirst', 'verify', 'delete'], true)) {
        $before = count(glob(Paymenter\Extensions\Others\Backups\Runtime::privateRoot() . '/requests/*.json'));
        // Actions without a confirmation run on mount; confirmed ones wait for submit.
        $livewire->call('mountAction', $action, [], ['table' => true, 'recordKey' => $argv[4]]);
        if ($livewire->get('mountedActions') !== []) { $livewire->call('callMountedAction'); }
        check(count(glob(Paymenter\Extensions\Others\Backups\Runtime::privateRoot() . '/requests/*.json')) === $before + 1, 'table action did not queue: ' . $action);
        echo json_encode(['queued' => $action]) . "\n";
    } elseif ($action === 'retention') {
        // Offered only when verified local backups exceed the number to keep; queues on confirmation.
        check((bool) preg_match("/mountAction\('applyRetention', \{\}, JSON\.parse\('([^']*)'\)\)/", $html, $match), 'retention not offered: ' . $argv[4]);
        $root = Paymenter\Extensions\Others\Backups\Runtime::privateRoot();
        $before = glob($root . '/requests/*.json');
        $livewire->call('mountAction', 'applyRetention', [], json_decode(json_decode('"' . $match[1] . '"'), true, 8, JSON_THROW_ON_ERROR));
        check(glob($root . '/requests/*.json') === $before, 'retention queued before confirmation');
        $livewire->call('callMountedAction');
        $added = array_values(array_diff(glob($root . '/requests/*.json'), $before));
        check(count($added) === 1 && json_decode(file_get_contents($added[0]), true)['action'] === 'retention', 'retention not queued');
        Paymenter\Extensions\Others\Backups\Runtime::command(['requests', 'cancel', json_decode(file_get_contents($added[0]), true)['request_id']]);
        echo json_encode(['retention_offered' => true]) . "\n";
    } elseif ($action === 'delete-refused') {
        $livewire->call('mountAction', 'delete', [], ['table' => true, 'recordKey' => $argv[4]]);
        $mounted = $livewire->instance()->getMountedAction();
        // Filament 5 returns only the modal partial; its key can carry a nesting suffix.
        $modal = implode("\n", $livewire->effects['partials'] ?? []) ?: $livewire->html();
        check(str_contains(html_entity_decode($modal), $argv[5]), 'delete refusal not explained in preview');
        check(!$mounted->getModalSubmitAction(), 'refused delete still offers submit');
        echo json_encode(['delete_refused' => true]) . "\n";
    } elseif ($action === 'download') {
        $response = (new Paymenter\Extensions\Others\Backups\Http\DownloadController)($argv[4]);
        if (!$response instanceof Symfony\Component\HttpFoundation\StreamedResponse) {
            check($response->getStatusCode() === 302, 'refused download did not redirect');
            echo json_encode(['download' => 'refused', 'notice' => takeFixtureNotifications()[0]['body'] ?? null]) . "\n";
        } else {
            $output = fopen($argv[5], 'xb');
            ob_start(static function ($buffer) use ($output) { fwrite($output, $buffer); return ''; }, 65536);
            $response->sendContent();
            ob_end_clean();
            fclose($output);
            echo json_encode(['download' => 'streamed', 'length' => (int) $response->headers->get('Content-Length'), 'disposition' => $response->headers->get('Content-Disposition'), 'cache' => $response->headers->get('Cache-Control')]) . "\n";
        }
    }
} elseif ($mode === 'open-basedir') {
    check(ini_get('open_basedir') !== '', 'restricted policy missing');
    $record = App\Models\Extension::where('extension', 'Backups')->firstOrFail();
    $configuredPython = $record->settings()->where('key', 'python')->value('value');
    $configuredPhp = $record->settings()->where('key', 'php')->value('value');
    $statBlocked = false;
    try { is_file($configuredPython); }
    catch (ErrorException $error) { $statBlocked = str_contains($error->getMessage(), 'open_basedir'); }
    check($statBlocked, 'fixture policy does not reproduce executable stat denial');
    $status = Paymenter\Extensions\Others\Backups\Runtime::command(['status']);
    check($status['initialized'] === true, 'restricted runtime status unavailable');
    $admin = App\Models\User::where('email', 'fixture@example.invalid')->firstOrFail();
    Illuminate\Support\Facades\Auth::login($admin);
    Filament\Facades\Filament::setCurrentPanel(Filament\Facades\Filament::getPanel('admin'));
    $page = Livewire\Livewire::test(Paymenter\Extensions\Others\Backups\Admin\Pages\Backups::class);
    check(!str_contains($page->html(), 'To see details, run these as the site user') && str_contains($page->html(), 'Search backup ID'), 'restricted native admin status unavailable');
    try {
        // A PHP alias to the same executable remains valid under the restrictive policy.
        $record->settings()->where('key', 'php')->update(['value' => $argv[3]]);
        check(Paymenter\Extensions\Others\Backups\Runtime::command(['status'])['initialized'] === true, 'canonical PHP alias refused');
        foreach ([['php', '/usr/bin/env', 'php-binary-mismatch'], ['php', '/nonexistent/php', 'php-binary-mismatch'],
                  ['python', 'python3', 'python-binary-invalid'], ['python', '/nonexistent/python', 'python-binary-invalid'],
                  ['python', $argv[4], 'python-binary-invalid'], ['python', dirname($base), 'python-binary-invalid'],
                  ['python', '/usr/bin/true', 'python-binary-invalid']] as [$key, $value, $expected]) {
            $record->settings()->where('key', 'php')->update(['value' => $configuredPhp]);
            $record->settings()->where('key', 'python')->update(['value' => $configuredPython]);
            $record->settings()->where('key', $key)->update(['value' => $value]);
            try { Paymenter\Extensions\Others\Backups\Runtime::command(['status']); throw new RuntimeException('invalid executable accepted'); }
            catch (RuntimeException $error) { check($error->getMessage() === $expected, 'executable refusal changed: '.$error->getMessage()); }
        }
    } finally {
        $record->settings()->where('key', 'php')->update(['value' => $configuredPhp]);
        $record->settings()->where('key', 'python')->update(['value' => $configuredPython]);
    }
    echo json_encode(['open_basedir_status' => true, 'open_basedir_native_admin' => true,
        'canonical_php_alias' => true, 'invalid_executables_refused' => true]) . "\n";
} elseif ($mode === 'billing') {
    App\Models\Setting::whereNull('settingable_type')->where('key', 'cronjob_time')->update(['value' => $argv[3]]);
    App\Providers\SettingsProvider::flushCache();
    echo json_encode(['billing_changed' => true]) . "\n";
} elseif ($mode === 'restore-prepare') {
    App\Models\Setting::whereNull('settingable_type')->where('key', 'app_url')->update(['value' => $argv[3]]);
    $record = App\Models\Extension::where('extension', 'Backups')->firstOrFail();
    $record->update(['enabled' => false]);
    $record->settings()->where('key', 'private_root')->update(['value' => $argv[4]]);
    $record->settings()->where('key', 'enabled')->update(['value' => '0']);
    $record->settings()->whereIn('key', ['full_schedule', 'database_schedule'])->update(['value' => 'off']);
    App\Providers\SettingsProvider::flushCache();
    echo json_encode(['restored_host_isolated' => true]) . "\n";
} elseif ($mode === 'restore') {
    $user = App\Models\User::where('email', 'fixture@example.invalid')->firstOrFail();
    check($user->tfa_secret === 'TFA-RESTORE-CANARY', 'APP_KEY decrypt failed');
    $key = openssl_pkey_get_private(file_get_contents($base . '/storage/oauth-private.key'));
    check($key !== false, 'Passport private key failed');
    check(openssl_pkey_get_public(file_get_contents($base . '/storage/oauth-public.key')) !== false, 'Passport public key failed');
    echo json_encode(['app_key_decrypted' => true, 'passport_keys_loaded' => true]) . "\n";
}

} catch (Throwable $error) { fwrite(STDERR, get_class($error) . ": " . $error->getMessage() . "\n" . $error->getTraceAsString() . "\n"); exit(1); }
