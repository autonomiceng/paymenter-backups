<?php
namespace Paymenter\Extensions\Others\Backups;

use Illuminate\Console\Scheduling\Schedule;

/** ServiceProvider supplies native lazy command and schedule hooks. */
final class NativeProvider extends \Illuminate\Support\ServiceProvider
{
    public function boot(): void
    {
        $this->commands([ConfigSetCommand::class, GuardCommand::class, ObserveCommand::class, ReadinessCommand::class]);
        $this->callAfterResolving(Schedule::class, function (Schedule $schedule) {
            $schedule->call(function () use ($schedule) {
                try {
                    try { BillingGuard::refresh($schedule); }
                    catch (\Throwable $guardError) {
                        // Capture fails closed; offline recovery still runs. Only our own codes reach the log.
                        $code = preg_match('/^[a-z][a-z-]*$/', $guardError->getMessage()) ? $guardError->getMessage() : 'billing-guard-unavailable';
                        try { \Illuminate\Support\Facades\Log::warning('Backups billing time unavailable', ['code' => $code]); }
                        catch (\Throwable) { /* Best effort: the tick still runs. */ }
                    }
                    Runtime::command(['tick', '--execute', '--scheduled'], null, 30);
                } catch (\Throwable $error) {
                    // Never let backup configuration/recovery prevent native scheduler events.
                    $cause = $error instanceof EngineCommandException ? array_filter(['error' => $error->getMessage(), 'record' => $error->record]) : [];
                    \Illuminate\Support\Facades\Log::warning('Backups tick unavailable', ['code' => 'backup-tick-unavailable'] + $cause);
                }
            })->name('paymenter-backups-tick')->everyMinute()->evenInMaintenanceMode();
        });
    }

}
