<?php
namespace Paymenter\Extensions\Others\Backups;

/** Plain facts another extension may read. It reads what backups:observe last saved: no engine run, archive or S3 call. */
final class Reads
{
    /** The health check runs every five minutes. After this long without one its last answer says nothing about now. */
    private const CHECK_GRACE = 30 * 60;

    /**
     * What staff must do now, a row while it lasts: `backup-failed` or `backup-overdue` for a `kind` of copy (`full`,
     * `database`) at a `place` (`local`, `offsite`), `scheduler-stopped`, `observer-unavailable`, or `observer-stopped`
     * once the health check itself no longer runs. `key` names the problem. Empty before the first health check.
     * A store that can't be read, or a data folder that is gone, is `observer-unavailable` too, with no `since`. Show it only to staff.
     * @return list<array{code: string, key: string, kind: ?string, place: ?string, since: ?int, url: string}>
     */
    public static function needsStaff(): array
    {
        $row = static function (string $code, string $key, ?int $since): array {
            [$kind, $place] = str_contains($key, ':') ? explode(':', $key) : [null, null];
            return ['code' => $code, 'key' => $key, 'kind' => $kind, 'place' => $place, 'since' => $since, 'url' => url('/admin/backups')];
        };
        try {
            $root = Runtime::privateRoot();
            $path = $root . '/incidents.json';
            if (!file_exists($path) && !is_link($path)) {
                // No check yet, or a volume that wasn't mounted: the health check then has no folder to keep its answer in.
                return PrivateStore::hasInstallationMarker($root) || !Settings::backupsAllowed() ? [] : [$row('observer-unavailable', 'observer', null)];
            }
            [$ledger, $whole] = ObserveCommand::ledger($path, PrivateStore::read($root . '/installation.json')['installation_uuid']);
        } catch (\Throwable) {
            return [$row('observer-unavailable', 'observer', null)];
        }
        $checked = $ledger['checked_at'];
        if (time() - $checked > self::CHECK_GRACE) { return [$row('observer-stopped', 'observer', $checked)]; }
        $rows = $whole ? [] : [$row('observer-unavailable', 'observer', null)];
        foreach ($ledger['active'] as $key => $incident) {
            // One failed health check can be a settings save; its mail waits for the second one too.
            if ($key === 'observer' && (!$whole || time() - $incident['opened_at'] < ObserveCommand::OBSERVER_GRACE)) { continue; }
            $rows[] = $row($incident['reason'], $key, $incident['opened_at']);
        }
        return $rows;
    }
}
