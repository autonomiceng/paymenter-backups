<?php
namespace Paymenter\Extensions\Others\Backups\Admin\Pages\Concerns;

use Paymenter\Extensions\Others\Backups\Messages;
use Paymenter\Extensions\Others\Backups\Panel\Presentation\State;

trait BuildsReadiness
{
    /** Engine readiness for a run mode. Falls back to admission codes from engines without readiness. */
    private function readiness(string $mode): array
    {
        $configuration = $this->configuration();
        $readiness = $configuration['readiness'][$mode] ?? $configuration['readiness'][self::KINDS[$mode]] ?? null;
        if (is_array($readiness) && isset($readiness['items']) && is_array($readiness['items'])) {
            return ['state' => (string) ($readiness['state'] ?? 'needs-setup'), 'items' => array_values(array_filter($readiness['items'], static fn ($item) => is_array($item) && is_string($item['code'] ?? null)))];
        }
        $codes = $configuration['admission'][$mode] ?? [];
        $items = array_map(static fn ($code) => ['code' => (string) $code, 'field' => null, 'detail' => []], $codes);
        $blocking = array_filter($codes, static fn ($code) => !in_array($code, self::TRANSIENT, true));
        if (($configuration['valid'] ?? false) && $this->uploadsToS3() && !$this->savedS3Keys()) {
            $items[] = ['code' => 's3-credentials-required', 'field' => null, 'detail' => []];
            $blocking[] = 's3-credentials-required';
        }
        $state = $blocking ? (in_array('recovery-required', $codes, true) ? 'needs-recovery' : 'needs-setup') : ($codes ? 'waiting' : 'ready');
        return ['state' => $state, 'items' => $items];
    }

    /** Display data for setup items. Never contains secrets. */
    private function readinessContext(): array
    {
        $jobs = [];
        foreach ($this->checks()['jobs']['items'] ?? [] as $job) {
            if (is_array($job) && is_string($job['id'] ?? null)) { $jobs[$job['id']] = $job + ['command' => null, 'label' => null, 'kind' => null, 'source' => null]; }
        }
        return [
            'suggestions' => ['scheduler' => $this->schedulerLine(), 'queue' => $this->queueLine()],
            'crontab_user' => $this->checks()['jobs']['crontab_user'] ?? null,
            'jobs' => $jobs,
            'tools' => $this->checks()['tools'] ?? [],
            'unsupported_stores' => array_values(array_filter($this->checks()['stores'] ?? [], static fn ($store) => is_array($store) && ($store['supported'] ?? null) === false && ($store['kind'] ?? null) !== 'maintenance')),
            'env_path' => base_path('.env'),
            'last_tick' => $this->lastScheduledTick() ? $this->ago($this->lastScheduledTick()) : null,
            'cron_fresh' => $this->schedulerFresh(),
        ];
    }

    /**
     * Setup items grouped by what they block: 'all' for both types, then each
     * mode. Each blocker is named once, with its fix. Nothing is counted.
     */
    private function setupGroups(): array
    {
        $overview = $this->overview();
        if ($this->setupCache !== null && $this->setupCacheFor === $overview) { return $this->setupCache; }
        $this->setupCacheFor = $overview;
        return $this->setupCache = $this->buildSetupGroups();
    }

    private function buildSetupGroups(): array
    {
        $groups = ['all' => [], 'database-online' => [], 'full-quiesced' => []];
        $configuration = $this->configuration();
        $privateRootProblem = $this->privateRootProblem();
        if ($privateRootProblem !== null) {
            $problem = Messages::readinessItem($privateRootProblem['code'], [], ['private_root_problem' => Messages::privateRootProblem($privateRootProblem)]);
            $groups['all'][] = $problem + ['code' => $privateRootProblem['code'], 'id' => 'private-root-problem', 'page' => true, 'advisory' => false];
            return $groups;
        }
        if ($this->overviewError !== null) { return $groups; }
        $context = $this->readinessContext();
        $render = static function (array $item) use ($context): array {
            $rendered = Messages::readinessItem($item['code'], is_array($item['detail'] ?? null) ? $item['detail'] : [], $context + ['field' => $item['field'] ?? null]);
            // The one place that decides an item is about Paymenter's cron job: its own codes, a finding on the
            // scheduler's line (such as its lock file) or a fix that is the scheduler line. The Cron job check reads it.
            $job = $item['detail']['job'] ?? null;
            $scheduler = in_array($item['code'], self::CRON_CODES, true) || (is_string($job) && ($context['jobs'][$job]['kind'] ?? null) === 'scheduler')
                || in_array($context['suggestions']['scheduler'], array_column($rendered['fixes'], 'code'), true);
            return $rendered + ['scheduler' => $scheduler, 'code' => $item['code'], 'id' => $item['code'] . ':' . md5(json_encode($item['detail'] ?? [])), 'page' => $item['page'] ?? false, 'advisory' => $item['advisory'] ?? false];
        };
        if (!$this->initialized()) {
            $groups['all'][] = $render(['code' => 'installation-not-initialized', 'page' => true]);
        } elseif (($configuration['available'] ?? false) && !($configuration['valid'] ?? false)) {
            $groups['all'][] = $render(['code' => $configuration['error'] ?: 'config-invalid',
                'field' => $configuration['error_field'] ?? Messages::field((string) $configuration['error']), 'page' => true]);
        }
        $byMode = [];
        // Nothing runs without Paymenter's cron job: its items become one item, first, and
        // checks that only the cron job can refresh stay quiet until it runs.
        $cronFresh = $this->schedulerFresh();
        $cronCodes = [];
        $engineStorageTest = false;
        foreach (array_keys(self::KINDS) as $mode) {
            foreach ($this->readiness($mode)['items'] as $item) {
                if (($item['code'] ?? null) === 'installation-not-initialized' && !$this->initialized()) { continue; }
                if (in_array($item['code'], self::CRON_CODES, true)) { $cronCodes[$item['code']] = true; continue; }
                // Ordinary admission waits belong in Checks, not the setup checklist.
                if (in_array($item['code'], self::TRANSIENT, true)) { continue; }
                if (!$cronFresh && in_array($item['code'], self::CRON_QUIET, true)) { continue; }
                $engineStorageTest = $engineStorageTest || $item['code'] === 'storage-untested';
                $rendered = $render($item);
                $byMode[$mode][$rendered['id']] = $rendered;
            }
        }
        $shared = array_intersect_key($byMode['database-online'] ?? [], $byMode['full-quiesced'] ?? []);
        foreach ($shared as $id => $rendered) { $groups['all'][$id] = $rendered; }
        foreach ($byMode as $mode => $items) {
            foreach ($items as $id => $rendered) { if (!isset($shared[$id])) { $groups[$mode][$id] = $rendered; } }
        }
        // Saving the recovery key affects uploads of both types.
        if ($this->pendingKeyShort() !== null && !$this->hasItem($groups, 'archive-key-save-required')) {
            $groups['all'][] = $render(['code' => 'archive-key-save-required', 'advisory' => true]);
        }
        foreach (['database-online', 'full-quiesced'] as $mode) {
            foreach ($groups[$mode] as $id => $rendered) {
                if ($rendered['code'] === 'archive-key-save-required') { $groups['all'][$id] = $rendered; unset($groups[$mode][$id]); }
            }
        }
        // A local test is optional. S3 needs a verified destination before scheduling.
        if (!$engineStorageTest && $this->initialized() && ($configuration['valid'] ?? false) && $this->uploadsToS3() && ($configuration['installation']['storage_test']['state'] ?? null) !== 'passed') {
            $groups['all'][] = $render(['code' => 'storage-untested', 'advisory' => true]);
        }
        if ($this->initialized() && $this->overviewError === null && (!$cronFresh || $cronCodes)) {
            array_unshift($groups['all'], $render(['code' => isset($cronCodes['scheduler-missing']) || !$cronCodes ? 'scheduler-missing' : 'billing-guard-stale', 'advisory' => !isset($cronCodes['scheduler-missing'])]));
        }
        // Blockers first, then waiting and advisory items.
        foreach ($groups as $group => $items) {
            uasort($items, static fn ($a, $b) => ($a['tone'] === 'info') <=> ($b['tone'] === 'info'));
            $groups[$group] = $items;
        }
        // Items with the same title and fixes are shown once. A fix line (such as the cron line) is shown once per
        // group, under its first item.
        foreach ($groups as $group => $items) {
            $seen = [];
            $kept = [];
            foreach ($items as $id => $item) {
                $key = $item['title'] . "\0" . json_encode(array_column($item['fixes'], 'code'));
                if (isset($kept[$key])) {
                    $groups[$group][$kept[$key]]['scheduler'] = ($groups[$group][$kept[$key]]['scheduler'] ?? false) || ($item['scheduler'] ?? false);
                    unset($groups[$group][$id]);
                    continue;
                }
                $kept[$key] = $id;
                $groups[$group][$id]['fixes'] = array_values(array_filter($item['fixes'], static function ($fix) use (&$seen) {
                    if (isset($seen[$fix['code']])) { return false; }
                    return $seen[$fix['code']] = true;
                }));
            }
        }
        return array_map('array_values', $groups);
    }

    /** Paymenter's cron job as one verdict, from its last tick and the first Setup item about it (its fix). The Cron job check
     * and its Full backup diagnostics row both show it, so they agree with Setup and each other. */
    private function schedulerVerdict(): array
    {
        $last = $this->lastScheduledTick();
        $fix = null;
        foreach ($this->setupGroups() as $items) {
            foreach ($items as $item) { if ($fix === null && ($item['scheduler'] ?? false)) { $fix = $item; } }
        }
        return ['at' => $last === null ? null : (int) $last, 'fix' => $fix] + match (true) {
            $last === null => ['state' => State::NotRunning, 'reason' => 'It hasn\'t run yet. Setup shows the fix.'],
            !$this->schedulerFresh() => ['state' => State::NotRunning, 'reason' => 'It stopped running. Setup shows the fix.'],
            $fix !== null => ['state' => State::NeedsReview, 'reason' => rtrim($fix['title'], '.') . '. Setup shows the fix.'],
            default => ['state' => State::Ok, 'reason' => null],
        };
    }

    private function hasItem(array $groups, string $code): bool
    {
        foreach ($groups as $items) { foreach ($items as $item) { if ($item['code'] === $code) { return true; } } }
        return false;
    }

    /**
     * Capture admission is authoritative. Delivery setup remains visible while
     * local capture can start; the page adds its own initialization preconditions.
     */
    private function blockers(string $mode): array
    {
        $configuration = $this->configuration();
        if ($this->overviewError !== null || !($configuration['available'] ?? false)) {
            $problem = $this->privateRootProblem();
            return [Messages::readinessItem($problem['code'] ?? ($configuration['error'] ?? 'engine-unavailable'), [],
                $problem ? ['private_root_problem' => Messages::privateRootProblem($problem)] : [])];
        }
        $groups = $this->setupGroups();
        $items = [...$groups['all'], ...$groups[$mode]];
        $page = array_values(array_filter($items, static fn ($item) => $item['page'] ?? false));
        if ($page) { return $page; }
        if (array_key_exists($mode, $configuration['admission'] ?? [])) {
            $admission = $configuration['admission'][$mode];
            if (!is_array($admission) || !array_is_list($admission) || array_filter($admission, static fn ($code) => !is_string($code))) {
                return [Messages::readinessItem('config-invalid', []) + ['code' => 'config-invalid']];
            }
            $admission = array_values(array_filter($admission, static fn ($code) => !in_array($code, self::TRANSIENT, true)));
            if (!$admission) { return []; }
            $blocking = array_values(array_filter($items, static fn ($item) => in_array($item['code'], $admission, true)));
            return $blocking ?: array_map(static fn ($code) => Messages::readinessItem($code, []) + ['code' => $code], $admission);
        }
        if (!in_array($this->readiness($mode)['state'], ['needs-setup', 'needs-recovery'], true)) { return []; }
        $blocking = array_values(array_filter($items, static fn ($item) => !($item['advisory'] ?? false) && !in_array($item['code'], self::ADVISORY, true)));
        return $blocking ?: [Messages::readinessItem('config-invalid', []) + ['code' => 'config-invalid']];
    }

    private function nothingCanStart(): bool
    {
        return $this->blockers('full-quiesced') !== [] && $this->blockers('database-online') !== [];
    }

    private function setupOpen(): bool
    {
        if ($this->overviewError !== null) { return $this->privateRootProblem() !== null; }
        foreach ($this->setupGroups() as $items) { if ($items) { return true; } }
        return false;
    }

    /**
     * A backup type's display state, and why it waits: the engine's first
     * wait item, worded once for Checks and Create backup.
     */
    private function typeState(string $mode): array
    {
        $readiness = $this->readiness($mode);
        $wait = array_values(array_filter($readiness['items'], static fn ($item) => in_array($item['code'], self::TRANSIENT, true)))[0]['code'] ?? null;
        $state = match (true) {
            $this->blockers($mode) === [] => $readiness['state'] === 'waiting' ? 'waiting' : 'ready',
            $readiness['state'] === 'needs-recovery' && $this->initialized() => 'needs-recovery',
            default => 'needs-setup',
        };
        return ['state' => $state, 'wait' => $wait === null ? null : Messages::error($wait)];
    }
}
