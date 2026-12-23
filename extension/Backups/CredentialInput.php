<?php
namespace Paymenter\Extensions\Others\Backups;

/** Pure validation/merge inside the bridge's existing credential flock. */
final class CredentialInput
{
    private const KEYS = ['access_key', 'secret_key', 'session_token'];

    /** Replace the saved S3 keys, or remove them with ['clear' => true]. Never trims secret bytes. */
    public static function merge(array $saved, array $s3): array
    {
        $saved = array_diff_key($saved, array_flip(self::KEYS));
        if ($s3 === ['clear' => true]) { return $saved; }
        if (array_diff(array_keys($s3), self::KEYS) || ($s3['access_key'] ?? '') === '' || ($s3['secret_key'] ?? '') === '') { throw new \RuntimeException('credentials-invalid'); }
        foreach ($s3 as $value) { if (!is_string($value) || strlen($value) > 8192) { throw new \RuntimeException('credentials-invalid'); } }
        return array_replace($saved, $s3);
    }
}
