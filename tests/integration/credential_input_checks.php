<?php
require __DIR__ . '/../../extension/Backups/CredentialInput.php';
use Paymenter\Extensions\Others\Backups\CredentialInput;
$checks = 0;
$assert = static function ($condition) use (&$checks): void {
    if (!$condition) { throw new RuntimeException('assertion-failed'); }
    $checks++;
};
$saved = ['access_key' => 'old', 'secret_key' => 'old', 'session_token' => 'old-token', 'archive_encryption' => ['fixture' => 'preserved']];
$s3 = ['access_key' => 'new', 'secret_key' => ' secret with spaces '];
$merged = CredentialInput::merge($saved, $s3);
$assert($merged['secret_key'] === $s3['secret_key']);
$assert(!isset($merged['session_token']) && $merged['archive_encryption'] === $saved['archive_encryption']);
$assert(CredentialInput::merge($saved, ['clear' => true]) === ['archive_encryption' => $saved['archive_encryption']]);
foreach ([['session_token' => 'only'], [...$s3, 'clear' => true], [...$s3, 'secret_key' => str_repeat('x', 8193)]] as $input) {
    try { CredentialInput::merge($saved, $input); throw new RuntimeException('should-refuse'); }
    catch (RuntimeException $error) { $assert($error->getMessage() === 'credentials-invalid'); }
}
echo json_encode(['checks' => $checks]) . "\n";
