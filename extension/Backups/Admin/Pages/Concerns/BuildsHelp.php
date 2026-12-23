<?php
namespace Paymenter\Extensions\Others\Backups\Admin\Pages\Concerns;

trait BuildsHelp
{
    private function recoveryKeySentence(): string|\Illuminate\Support\HtmlString
    {
        $key = $this->keyInfo();
        $pending = $this->pendingKeyShort();
        if ($this->keyState() === 'active' && $pending === null) {
            return new \Illuminate\Support\HtmlString('Recovery key ' . e($key['short']) . ($key['created_at'] ?? null ? ', created ' . $this->moment($key['created_at']) : '') . '.');
        }
        if ($this->keyState() === 'active') {
            return 'New recovery key ' . $pending . ' isn\'t confirmed yet. Uploads use key ' . $key['short'] . ' until you save the new key and confirm.';
        }
        return 'Recovery key ' . ($pending ?? '') . ' isn\'t confirmed yet. Uploads to S3 start after you save it outside this server and confirm.';
    }
}
