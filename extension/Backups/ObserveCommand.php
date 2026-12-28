<?php
namespace Paymenter\Extensions\Others\Backups;

use Illuminate\Console\Command;
use Illuminate\Support\Facades\Mail;

/** Host cron invokes this directly, outside scheduler locks and queue workers. */
final class ObserveCommand extends Command
{
    /** Seconds before a health check that can't read the state counts as a problem: longer than a settings save, shorter than two checks. */
    public const OBSERVER_GRACE = 240;

    protected $signature = 'backups:observe';
    protected $description = 'Check backup incidents and send staff mail without using the queue';

    /**
     * The ledger the last check of this installation saved, and whether every incident in it could be read. One that
     * can't be is left out. Throws when there is no ledger, or when it can't be one.
     * @return array{array, bool}
     */
    public static function ledger(string $path, string $installation): array
    {
        $ledger = PrivateStore::read($path);
        if (($ledger['schema_version'] ?? null) !== 1 || ($ledger['installation_uuid'] ?? null) !== $installation
            || !is_int($ledger['checked_at'] ?? null) || !is_array($ledger['active'] ?? null)) {
            throw new \RuntimeException('private-file-invalid');
        }
        $saved = $ledger['active'];
        $ledger['active'] = array_filter($saved, static function ($incident, $key) {
            if (!is_array($incident) || !is_string($incident['id'] ?? null) || !is_string($incident['reason'] ?? null)
                || !is_int($incident['opened_at'] ?? null) || !is_int($incident['sent_at'] ?? 0)) { return false; }
            try { return (bool) Messages::incidentMail((string) $key, $incident['reason']); }
            catch (\RuntimeException) { return false; } // A problem it doesn't know.
        }, ARRAY_FILTER_USE_BOTH);
        return [$ledger, count($saved) === count($ledger['active'])];
    }

    public function handle(): int
    {
        $lock = null;
        try {
            $root = Runtime::privateRoot();
            $identity = PrivateStore::read($root . '/installation.json');
            $lockPath = $root . '/observer.lock';
            if (is_link($lockPath)) { throw new \RuntimeException('private-file-invalid'); }
            if (file_exists($lockPath)) {
                $info = lstat($lockPath);
                if (($info['mode'] & 0170000) !== 0100000 || ($info['mode'] & 077) !== 0
                    || $info['uid'] !== posix_geteuid() || $info['nlink'] !== 1) {
                    throw new \RuntimeException('private-file-invalid');
                }
            }
            $lock = fopen($lockPath, file_exists($lockPath) ? 'r+b' : 'x+b');
            if (!$lock) { throw new \RuntimeException('private-file-invalid'); }
            chmod($lockPath, 0600);
            if (!flock($lock, LOCK_EX | LOCK_NB)) { return self::SUCCESS; }
            $path = $root . '/incidents.json';
            // A ledger that can't be read, as a restore can leave it, must not silence the checks. The save below
            // replaces it, and an incident that was lost and is still open is mailed once more. A link or folder of that
            // name stops the save until someone removes it.
            try { [$ledger, $whole] = self::ledger($path, $identity['installation_uuid']); }
            catch (\Throwable) {
                $ledger = ['schema_version' => 1, 'installation_uuid' => $identity['installation_uuid'], 'active' => []];
                $whole = !file_exists($path) && !is_link($path); // Before the first check there is nothing to lose.
            }
            try {
                $result = Runtime::command(['observe'], null, 30);
                if (($result['installation_uuid'] ?? null) !== $identity['installation_uuid'] || !is_array($result['checks'] ?? null)) {
                    throw new \RuntimeException('observer-result-invalid');
                }
                $checks = $result['checks'];
                $whole = true; // This answer has every open problem, also one the ledger lost.
            } catch (\Throwable $error) {
                // A short settings save or temporary bridge problem gets another
                // host check before mail. Preserve other incidents while blind.
                $checks = [['key' => 'observer', 'reason' => 'observer-unavailable']];
                foreach ($ledger['active'] as $key => $incident) {
                    if ($key !== 'observer') { $checks[] = ['key' => $key, 'reason' => $incident['reason']]; }
                }
            }
            $active = [];
            foreach ($checks as $check) {
                $key = $check['key'];
                if ($check['reason'] === null) { continue; }
                Messages::incidentMail($key, $check['reason']);
                $incident = $ledger['active'][$key] ?? [
                    'id' => hash('sha256', $identity['installation_uuid'] . ':' . $key . ':' . bin2hex(random_bytes(16))),
                    'opened_at' => time(), 'sent_at' => null,
                ];
                // One mail for an incident, but its reason is the latest one: an overdue backup can fail next.
                $active[$key] = ['reason' => $check['reason']] + $incident;
            }
            // An incident was lost and nothing could find it again, so staff hear of it without the wait.
            if (!$whole) { $active['observer']['opened_at'] = min($active['observer']['opened_at'], time() - self::OBSERVER_GRACE); }
            $ledger['active'] = $active;
            $ledger['checked_at'] = time();
            // Persist the incident key before attempting transport. A transport
            // failure remains pending for the next invocation, never forgotten.
            PrivateStore::atomic($path, $ledger);
            foreach ($active as $key => $incident) {
                if (($incident['sent_at'] ?? null) !== null || ($key === 'observer' && time() - $incident['opened_at'] < self::OBSERVER_GRACE)) { continue; }
                $email = config('settings.system_email_address');
                if (config('settings.mail_disable') || !is_string($email) || !filter_var($email, FILTER_VALIDATE_EMAIL)) {
                    throw new \RuntimeException('staff-mail-not-configured');
                }
                $message = Messages::incidentMail($key, $incident['reason']);
                $body = $message['body'] . "\n\nOpen Backups: " . url('/admin/backups') . "\nReference: " . substr($incident['id'], 0, 12);
                // Native system notifications queue mail. Synchronous transport
                // is essential here: the failed worker may be that very queue.
                $sent = Mail::raw($body, function ($mail) use ($email, $message) {
                    $mail->to($email)->subject($message['subject']);
                });
                if ($sent === null) { throw new \RuntimeException('staff-mail-not-configured'); }
                $ledger['active'][$key]['sent_at'] = time();
                PrivateStore::atomic($path, $ledger);
            }
            $this->line('Backup incident check complete.');
            return self::SUCCESS;
        } catch (\Throwable $error) {
            // Neither transport errors nor engine stderr belong in public logs.
            $this->error('Backup incident check failed. Check private storage access and Paymenter system mail settings, then run backups:observe again.');
            return self::FAILURE;
        } finally {
            if (is_resource($lock)) { fclose($lock); }
        }
    }
}
