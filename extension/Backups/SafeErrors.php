<?php
namespace Paymenter\Extensions\Others\Backups;

/** Only these fixed codes may cross the corresponding process boundary. */
final class SafeErrors
{
    private const SHARED = [
        'application-unavailable', 'archive-key-change-busy', 'billing-settings-unreadable',
        'config-coordination-required', 'credentials-invalid', 'credentials-unreadable',
        'database-connection-failed', 'database-connection-invalid', 'database-driver-unsupported',
        'database-pdo-driver-unavailable', 'database-prefix-unsupported', 'database-tls-unsupported',
        'document-roots-invalid', 'extension-uninstalled', 'framework-store-context-invalid',
        'installation-mismatch', 'installation-missing', 'native-secret-row-refused', 'private-file-invalid',
        'private-pipe-required', 'private-root-invalid', 'private-root-unavailable', 'unsupported-database',
    ];

    public const BRIDGE = [
        ...self::SHARED,
        'archive-key-already-exists', 'archive-key-audit-failed', 'archive-key-invalid', 'archive-key-limit',
        'archive-key-mismatch', 'archive-key-pending-exists', 'archive-key-required', 'bridge-command-invalid',
        'bridge-unavailable', 'credentials-file-ambiguous', 'private-write-failed',
    ];

    public const WRITER = [
        ...self::SHARED,
        'actor-login-failed', 'actor-not-authorized', 'busy', 'command-not-registered', 'config-changed',
        'config-save-incomplete', 'config-write-failed', 'config-write-outcome-unknown',
        'writer-exited-without-output', 'writer-failed', 'writer-output-invalid', 'writer-process-failed',
        'writer-timeout',
    ];
}
