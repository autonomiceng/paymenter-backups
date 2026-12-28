<?php
namespace Paymenter\Extensions\Others\Backups\Admin\Pages\Concerns;

use Carbon\CarbonImmutable;
use Paymenter\Extensions\Others\Backups\Backups as Extension;
use Paymenter\Extensions\Others\Backups\PrivateStore;
use Paymenter\Extensions\Others\Backups\Runtime;
use Paymenter\Extensions\Others\Backups\Settings;

trait LoadsOverview
{
    private function overview(): array
    {
        if ($this->overviewCache !== null) { return $this->overviewCache; }
        $problem = $this->privateRootProblem();
        if ($problem !== null) {
            $this->overviewError = $problem['code'];
        } else {
            try {
                return $this->overviewCache = Runtime::command(['overview'], null, 20);
            } catch (\Throwable $error) {
                $this->overviewError = $error instanceof \RuntimeException ? $error->getMessage() : 'engine-unavailable';
                $this->overviewErrorCause = $error instanceof \Paymenter\Extensions\Others\Backups\EngineCommandException
                    ? Runtime::safeWriterCause($error->cause) : null;
            }
        }
        return $this->overviewCache = ['initialized' => false, 'runs' => [], 'requests' => [], 'scheduler' => ['last_tick_at' => null, 'scheduled_tick_at' => null],
            'configuration' => ['available' => false, 'valid' => false, 'error' => $this->overviewError],
            'maintenance' => false, 'installation_uuid' => null, 'private_root_problem' => $problem];
    }

    /** Use the raw native rows behind this form, never browser input or a defaulted list of web folders. */
    private function savedPaths(): array
    {
        $this->formValues();
        return ['private_root' => $this->storedRows['private_root']['value'] ?? null,
            'extra_docroots' => $this->storedRows['extra_docroots']['value'] ?? null];
    }

    /** The folder with the history and keys, saved or by default. */
    private function dataFolder(): string { return $this->savedPaths()['private_root'] ?: PrivateStore::defaultPath(realpath(base_path())); }

    /** Return a data directory issue the admin can fix before the engine starts. */
    private function privateRootProblem(): ?array
    {
        if ($this->overviewCache !== null) { return $this->overviewCache['private_root_problem'] ?? null; }
        try {
            ['private_root' => $configured, 'extra_docroots' => $rawDocroots] = $this->savedPaths();
            // A damaged list is the engine's refusal to report, not a folder problem.
            $docroots = Settings::documentRoots($rawDocroots);
            $application = realpath(base_path());
            if ($application === false) { return null; }
            $configuredRoot = is_string($configured) && $configured !== '' ? $configured : null;
            $savedRoot = PrivateStore::isSavedRoot($application, $configuredRoot);
            return PrivateStore::problem($application, $configuredRoot, $docroots, $savedRoot);
        } catch (\Throwable $error) {
            return null;
        }
    }

    private function configuration(): array { return $this->overview()['configuration'] ?? []; }

    private function checks(): array { return $this->configuration()['checks'] ?? []; }

    /** True when private state exists, even if the engine cannot report it right now. */
    private function initialized(): bool
    {
        if ($this->overview()['initialized'] ?? false) { return true; }
        try { return @is_file(Runtime::rootFrom($this->savedPaths()) . '/installation.json'); }
        catch (\Throwable $error) {
            // Keep existing or inaccessible data out of first-time setup while
            // owner, mode, and public-directory checks wait for repair.
            try {
                $configured = $this->savedPaths()['private_root'];
                $application = realpath(base_path());
                if ($application === false) { return false; }
                $path = is_string($configured) && $configured !== '' ? $configured : PrivateStore::defaultPath($application);
                return PrivateStore::installedOrRequiresRepair($path);
            } catch (\Throwable $ignored) { return false; }
        }
    }

    private function record(): \App\Models\Extension
    {
        return Settings::recordQuery()->firstOrFail();
    }

    /** Browser-local display, with UTC as the no-JavaScript fallback and on hover. */
    private function moment(?float $timestamp): string|\Illuminate\Support\HtmlString
    {
        if ($timestamp === null) { return '—'; }
        return new \Illuminate\Support\HtmlString(trim(view('backups::partials.moment', [
            'instant' => CarbonImmutable::createFromTimestamp((int) $timestamp, 'UTC'),
        ])->render()));
    }

    private function ago(?float $timestamp): string
    {
        return $timestamp === null ? '' : CarbonImmutable::createFromTimestamp((int) $timestamp)->diffForHumans();
    }

    private function storage(): array
    {
        $configuration = $this->configuration();
        $destination = $configuration['destination'] ?? [];
        return ($configuration['storage'] ?? []) + [
            'keep_local' => true, 'upload_s3' => ($destination['type'] ?? null) === 's3',
            'local_path' => $destination['local_path'] ?? null, 'default_local_path' => null,
            's3_bucket' => $destination['s3_bucket'] ?? null,
        ];
    }

    private function uploadsToS3(): bool { return (bool) ($this->storage()['upload_s3'] ?? false); }

    private function savedS3Keys(): bool { return (bool) ($this->configuration()['saved_keys']['s3'] ?? false); }

    private function encryption(): array { return $this->configuration()['encryption'] ?? []; }

    private function encryptsUploads(): bool { return $this->uploadsToS3() && ($this->encryption()['enabled'] ?? false); }

    private function keyInfo(): array { return ($this->encryption()['key'] ?? []) + ['state' => 'none', 'short' => null, 'acknowledged' => false, 'pending_short' => null, 'source' => null]; }

    private function keyState(): string { return in_array($this->keyInfo()['state'], ['none', 'pending', 'active'], true) ? $this->keyInfo()['state'] : 'none'; }

    /** Short fingerprint of a key that still needs its saved-outside-this-server confirmation. */
    private function pendingKeyShort(): ?string
    {
        $key = $this->keyInfo();
        if (filled($key['pending_short'])) { return $key['pending_short']; }
        return $key['state'] === 'pending' || ($key['state'] === 'active' && !$key['acknowledged']) ? ($key['short'] ?: null) : null;
    }

    /** Encrypted uploads start once the key is confirmed. A new key that isn't confirmed yet doesn't stop them: they use the old one. */
    private function uploadsWaitForKey(): bool { return $this->encryptsUploads() && $this->keyState() !== 'none' && !$this->keyInfo()['acknowledged']; }

    /** The last check-in from Paymenter's scheduled event; a manual tick never counts as the cron job running. */
    private function lastScheduledTick(): ?float { return $this->overview()['scheduler']['scheduled_tick_at'] ?? null; }

    private function schedulerFresh(): bool
    {
        $last = $this->lastScheduledTick();
        return $last !== null && time() - $last < self::SCHEDULER_STALE_SECONDS;
    }

    /** Active requests for a backup, from the engine's whitelist. */
    private function tasksFor(string $runId): array
    {
        return array_values(array_filter($this->overview()['requests'], static fn ($request) => $request['run_id'] === $runId));
    }

    private function hasActiveWork(): bool
    {
        foreach ($this->overview()['requests'] as $request) {
            if (in_array($request['status'], self::ACTIVE, true)) { return true; }
        }
        foreach ($this->overview()['runs'] as $run) {
            if ($run['status'] === 'running') { return true; }
        }
        return false;
    }

    /**
     * What the page watches next. 'task' while one is queued or running. Between tasks, the start time of the next
     * scheduled backup, kept for three minutes past it because the cron job queues it within the minute. Null with nothing to wait for.
     */
    private function nextToFollow(): ?string
    {
        $this->overview();
        if ($this->overviewError !== null) {
            // A failed read says nothing about the task or the scheduled start, so time ends the watch, not the failure.
            if ($this->following !== 'task' && !(is_numeric($this->following) && (int) $this->following <= time())) { return $this->following; }
            $this->failingSince ??= time();
            return time() - $this->failingSince < self::FAILING_SECONDS ? $this->following : 'stopped';
        }
        $this->failingSince = null;
        if ($this->hasActiveWork()) { return 'task'; }
        $due = is_numeric($this->following) ? (int) $this->following : null;
        $started = $due !== null && array_filter($this->overview()['runs'], static fn ($run) => (float) $run['created_at'] >= $due) !== [];
        if ($due !== null && $due <= time() && time() - $due < 180 && !$started) { return (string) $due; }
        $next = array_filter(array_map(fn ($mode) => ($this->scheduleFor($mode)['frequency'] ?? 'off') === 'off' ? null : $this->scheduleFor($mode)['next_at'] ?? null, array_keys(self::KINDS)));
        return $next ? (string) (int) min($next) : null;
    }

    /** Starts the updates again after they stopped. */
    public function checkAgain(): void
    {
        $this->authorizeAction();
        if ($this->following === 'stopped') { [$this->following, $this->failingSince] = ['task', null]; }
    }

    private function activeRequest(string $action, ?string $runId = null): ?array
    {
        foreach ($this->overview()['requests'] as $request) {
            if ($request['action'] === $action && $request['run_id'] === $runId && in_array($request['status'], self::ACTIVE, true)) { return $request; }
        }
        return null;
    }

    private function run(?string $runId): ?array
    {
        if ($runId === null) { return null; }
        foreach ($this->overview()['runs'] as $run) { if ($run['run_id'] === $runId) { return $run; } }
        return null;
    }
}
