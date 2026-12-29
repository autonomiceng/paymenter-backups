<?php
namespace Paymenter\Extensions\Others\Backups\Admin\Pages\Concerns;

use Paymenter\Extensions\Others\Backups\Messages\Codes;
use Paymenter\Extensions\Others\Backups\Messages\Readiness;

trait BuildsReadiness
{
    /** Engine readiness for a run mode. */
    private function readiness(string $mode): array
    {
        $readiness = $this->configuration()['readiness'][$mode] ?? null;
        if (!is_array($readiness) || !is_array($readiness['items'] ?? null)) { return ['state' => 'needs-setup', 'items' => []]; }
        return ['state' => (string) ($readiness['state'] ?? 'needs-setup'), 'items' => array_values(array_filter($readiness['items'], static fn ($item) => is_array($item) && is_string($item['code'] ?? null)))];
    }

    /** Display data for setup items. Never contains secrets. */
    private function readinessContext(): array
    {
        $jobs = [];
        foreach ($this->checks()['jobs']['items'] ?? [] as $job) {
            if (is_array($job) && is_string($job['id'] ?? null)) { $jobs[$job['id']] = $job + ['command' => null, 'label' => null, 'kind' => null, 'source' => null]; }
        }
        $rootProblem = $this->privateRootProblem();
        return [
            'private_root_problem' => $rootProblem ? Codes::privateRootProblem($rootProblem) : null,
            'crontab_user' => $this->checks()['jobs']['crontab_user'] ?? null,
            'jobs' => $jobs,
            'tools' => $this->checks()['tools'] ?? [],
            'unsupported_stores' => array_values(array_filter($this->checks()['stores'] ?? [], static fn ($store) => is_array($store) && ($store['supported'] ?? null) === false && ($store['kind'] ?? null) !== 'maintenance')),
            'env_path' => base_path('.env'),
            'public_folders' => in_array('extra_docroots', $this->malformedKeys, true) ? 'public-folders' : ($this->initialized() ? 'public-folder-paths' : 'first-time-setup'),
            'data_folder' => $this->dataFolder(),
            'set_aside' => fn (string $record) => $this->terminalCommand('set-aside', $record),
            'last_tick' => $this->lastScheduledTick() ? $this->ago($this->lastScheduledTick()) : null,
            'cron_fresh' => $this->schedulerFresh(),
            'key_short' => $this->keyInfo()['short'],
            'uploads_wait_for_key' => $this->uploadsWaitForKey(),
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
            $problem = Readiness::readinessItem($privateRootProblem['code'], [], $this->readinessContext());
            // After setup the folder is plain text, so the fix is on the server and there is nothing to open.
            if ($this->initialized()) { $problem['action'] = null; }
            $groups['all'][] = $problem + ['code' => $privateRootProblem['code'], 'id' => 'private-root-problem', 'page' => true, 'advisory' => false];
            return $groups;
        }
        if ($this->overviewError !== null) { return $groups; }
        $context = $this->readinessContext();
        $render = static function (array $item) use ($context): array {
            $rendered = Readiness::readinessItem($item['code'], is_array($item['detail'] ?? null) ? $item['detail'] : [], $context + ['field' => $item['field'] ?? null]);
            $job = $item['detail']['job'] ?? null;
            $scheduler = in_array($item['code'], self::CRON_CODES, true)
                || (is_string($job) && ($context['jobs'][$job]['kind'] ?? null) === 'scheduler');
            return $rendered + ['scheduler' => $scheduler, 'code' => $item['code'], 'id' => $item['code'] . ':' . md5(json_encode($item['detail'] ?? [])), 'page' => $item['page'] ?? false, 'advisory' => $item['advisory'] ?? false];
        };
        if (!($configuration['available'] ?? false)) {
            $groups['all'][] = $render(['code' => $configuration['error'] ?? 'engine-unavailable', 'page' => true]);
        } elseif (!$this->initialized()) {
            $groups['all'][] = $render(['code' => 'installation-not-initialized', 'page' => true]);
        } elseif (!($configuration['valid'] ?? false)) {
            $groups['all'][] = $render(['code' => $configuration['error'] ?: 'config-invalid',
                'field' => $configuration['error_field'] ?? Codes::field((string) $configuration['error']), 'page' => true]);
        }
        $byMode = [];
        // Nothing runs without Paymenter's cron job: its items become one item, first, and
        // checks that only the cron job can refresh stay quiet until it runs.
        $cronFresh = $this->schedulerFresh();
        $cronCodes = [];
        foreach (array_keys(self::KINDS) as $mode) {
            foreach ($this->readiness($mode)['items'] as $item) {
                if (($item['code'] ?? null) === 'installation-not-initialized' && !$this->initialized()) { continue; }
                if (in_array($item['code'], self::CRON_CODES, true)) { $cronCodes[$item['code']] = true; continue; }
                // Ordinary admission waits belong in Checks, not the setup checklist.
                if (in_array($item['code'], self::TRANSIENT, true)) { continue; }
                if (!$cronFresh && in_array($item['code'], self::CRON_QUIET, true)) { continue; }
                $rendered = $render($item);
                $byMode[$mode][$rendered['id']] = $rendered;
            }
        }
        $shared = array_intersect_key($byMode['database-online'] ?? [], $byMode['full-quiesced'] ?? []);
        foreach ($shared as $id => $rendered) { $groups['all'][$id] = $rendered; }
        foreach ($byMode as $mode => $items) {
            foreach ($items as $id => $rendered) { if (!isset($shared[$id])) { $groups[$mode][$id] = $rendered; } }
        }
        // One record that can't be read stops every task, and readiness names only the first backup record.
        foreach ($this->overview()['unreadable'] ?? [] as $record) {
            $rendered = $render(['code' => $record['code'], 'detail' => ['record' => $record['family'] . '/' . $record['id']], 'page' => true]);
            $groups['all'][$rendered['id']] = $rendered;
        }
        // Saving the recovery key affects uploads of both types.
        if ($this->encryptsUploads() && $this->pendingKeyShort() !== null && !$this->hasItem($groups, 'archive-key-save-required')) {
            $groups['all'][] = $render(['code' => 'archive-key-save-required', 'advisory' => true]);
        }
        foreach (['database-online', 'full-quiesced'] as $mode) {
            foreach ($groups[$mode] as $id => $rendered) {
                if ($rendered['code'] === 'archive-key-save-required') { $groups['all'][$id] = $rendered; unset($groups[$mode][$id]); }
            }
        }
        // A local test is optional. S3 needs a verified destination before scheduling.
        if ($this->initialized() && ($configuration['valid'] ?? false) && $this->uploadsToS3() && !$this->storageTestWaiting() && !in_array($this->storageTestState(), ['passed', 'failed'], true)) {
            $groups['all'][] = $render(['code' => 'storage-untested', 'detail' => ['stale' => $this->storageTestState() === 'stale'], 'advisory' => true]);
        }
        if ($this->initialized() && $this->overviewError === null && (!$cronFresh || $cronCodes)) {
            array_unshift($groups['all'], $render(['code' => isset($cronCodes['scheduler-missing']) || !$cronCodes ? 'scheduler-missing' : 'billing-guard-stale', 'advisory' => !isset($cronCodes['scheduler-missing'])]));
        }
        // Blockers first, then waiting and advisory items.
        foreach ($groups as $group => $items) {
            uasort($items, static fn ($a, $b) => ($a['tone'] === 'info') <=> ($b['tone'] === 'info'));
            $groups[$group] = $items;
        }
        // Keep distinct causes. Share commands within a group and actions across the page.
        $actions = $this->storageAlerts();
        $lastProgram = null;
        foreach ($groups as $group => $items) {
            $seen = [];
            $kept = [];
            foreach ($items as $id => $item) {
                $key = $item['title'] . "\0" . $item['text'] . "\0" . json_encode(array_column($item['fixes'], 'code'));
                if (isset($kept[$key])) {
                    $groups[$group][$kept[$key]]['scheduler'] = ($groups[$group][$kept[$key]]['scheduler'] ?? false) || ($item['scheduler'] ?? false);
                    unset($groups[$group][$id]);
                    continue;
                }
                $kept[$key] = $id;
                if ($action = $item['action']) {
                    $target = $action['target'] ?? $action['kind'];
                    if ($target === 'programs') {
                        // On phones the button follows the row. Show all the paths to fix before leaving the page.
                        if ($lastProgram !== null) {
                            [$previousGroup, $previousId] = $lastProgram;
                            $groups[$previousGroup][$previousId]['action'] = null;
                        }
                        $lastProgram = [$group, $id];
                    } elseif (isset($actions[$target])) {
                        $groups[$group][$id]['action'] = null;
                    }
                    $actions[$target] = true;
                }
                $groups[$group][$id]['fixes'] = array_values(array_filter($item['fixes'], static function ($fix) use (&$seen) {
                    if (isset($seen[$fix['code']])) { return false; }
                    return $seen[$fix['code']] = true;
                }));
            }
        }
        return array_map('array_values', $groups);
    }

    /** Paymenter's cron job as one word and color, from its last run and what Needs attention says about it. */
    private function schedulerState(): array
    {
        if (!$this->schedulerFresh()) { return ['Not running', 'warning']; }
        foreach ($this->setupGroups() as $items) {
            foreach ($items as $item) { if ($item['scheduler'] ?? false) { return ['Needs a change', 'warning']; } }
        }
        return ['OK', 'success'];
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
            return [Readiness::readinessItem($this->overviewError ?? $configuration['error'] ?? 'engine-unavailable', [], $this->readinessContext())];
        }
        $groups = $this->setupGroups();
        $items = [...$groups['all'], ...$groups[$mode]];
        $page = array_values(array_filter($items, static fn ($item) => $item['page'] ?? false));
        if ($page) { return $page; }
        $admission = $configuration['admission'][$mode] ?? null;
        if (!is_array($admission) || !array_is_list($admission) || array_filter($admission, static fn ($code) => !is_string($code))) {
            return [Readiness::readinessItem('config-invalid', [], $this->readinessContext()) + ['code' => 'config-invalid']];
        }
        $admission = array_values(array_filter($admission, static fn ($code) => !in_array($code, self::TRANSIENT, true)));
        if (!$admission) { return []; }
        $blocking = array_values(array_filter($items, static fn ($item) => in_array($item['code'], $admission, true)));
        return $blocking ?: array_map(fn ($code) => Readiness::readinessItem($code, [], $this->readinessContext()) + ['code' => $code], $admission);
    }

    private function nothingCanStart(): bool
    {
        return $this->blockers('full-quiesced') !== [] && $this->blockers('database-online') !== [];
    }
}
