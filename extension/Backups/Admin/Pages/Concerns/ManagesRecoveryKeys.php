<?php
namespace Paymenter\Extensions\Others\Backups\Admin\Pages\Concerns;

use Filament\Actions\Action;
use Filament\Notifications\Notification;
use Filament\Infolists\Components\TextEntry;
use Filament\Schemas\Components\Callout;
use Filament\Schemas\Components\Text;
use Filament\Support\Enums\FontFamily;
use Filament\Support\Enums\Size;
use Filament\Support\Facades\FilamentView;
use Illuminate\Support\Facades\Auth;
use Paymenter\Extensions\Others\Backups\Messages\Codes;
use Paymenter\Extensions\Others\Backups\Panel\Support\Sheet;
use Paymenter\Extensions\Others\Backups\Runtime;

trait ManagesRecoveryKeys
{
    public function showRecoveryKeyAction(): Action
    {
        return Action::make('showRecoveryKey')->label('Show recovery key')->color('gray')->button()->outlined()->size(Size::Small)
            ->visible(fn () => $this->keyState() !== 'none')
            ->requiresConfirmation()->modalIcon('ri-key-2-line')->modalHeading('Show the recovery key?')
            ->modalDescription('Make sure no one else can see your screen.')
            ->modalSubmitActionLabel('Show key')
            ->action(function () {
                $this->authorizeAction();
                $this->openRecoveryKey();
            });
    }

    /** The key a reveal would show: the one awaiting confirmation, else the active key. */
    private function revealIdentity(): ?string
    {
        try { return Runtime::recoveryKeyFingerprint(); }
        catch (\Throwable) { return null; }
    }

    /** Opens the key's dialog with a one-time, short-lived permission, only after a confirmed Show (or a confirmed rotation). */
    private function openRecoveryKey(): void
    {
        $identity = $this->revealIdentity();
        if ($identity === null) { throw new \RuntimeException('archive-key-unavailable'); }
        session()->put(self::REVEAL_GRANT, ['user' => Auth::id(), 'key' => $identity, 'until' => time() + 30]);
        $this->replaceMountedAction('recoveryKey', ['fingerprint' => $identity]);
    }

    /**
     * Whether this component may render the key now. A grant is consumed once and
     * opens a two-minute window for this component and this key only; a direct
     * mount or ?action= link has no grant and shows nothing.
     */
    private function revealAllowed(): bool
    {
        $identity = $this->revealIdentity();
        if ($identity === null) { return false; }
        if ($this->revealGrantUntil !== null && $this->revealGrantUntil >= time() && is_string($this->revealGrantKey) && hash_equals($this->revealGrantKey, $identity)) {
            return true;
        }
        $grant = session()->pull(self::REVEAL_GRANT);
        if (!is_array($grant) || ($grant['user'] ?? null) !== Auth::id() || (int) ($grant['until'] ?? 0) < time()
            || !is_string($grant['key'] ?? null) || !hash_equals($grant['key'], $identity)) {
            return false;
        }
        $this->revealGrantUntil = time() + 120;
        $this->revealGrantKey = $identity;
        return true;
    }

    /**
     * Opened only from Show recovery key. The key lives in this modal's rendered content, never in Livewire state.
     * "I saved it" confirms the key this dialog opened with, so an old dialog can't confirm a newer key.
     */
    public function recoveryKeyAction(): Action
    {
        return Action::make('recoveryKey')->modalHeading(fn () => $this->pendingKeyShort() !== null ? 'Save your recovery key' : 'Recovery key')->modalWidth('2xl')
            ->mountUsing(function (Action $action) {
                $this->authorizeAction();
                if (!$this->revealAllowed()) {
                    Notification::make()->title('Recovery key not shown')->warning()->body('Confirm Show recovery key first.')->send();
                    $action->halt();
                }
            })
            ->schema(fn () => $this->recoveryKeySchema())
            ->modalSubmitAction(fn (Action $action) => $this->pendingKeyShort() !== null && isset($this->revealKey()['secret']) ? $action : false)
            ->modalSubmitActionLabel('I saved it')->modalCancelActionLabel('Close')
            ->action(function (Action $action, array $arguments) {
                $this->authorizeAction();
                $this->overviewCache = null;
                try {
                    $current = Runtime::recoveryKeyFingerprint() ?? throw new \RuntimeException('archive-key-required');
                    if ($current !== ($arguments['fingerprint'] ?? null)) {
                        Notification::make()->title('Recovery key not confirmed')->danger()->body('A newer key was made. Save that one.')->send();
                        return;
                    }
                    Runtime::encryptionKey('acknowledge', ['fingerprint' => $current]);
                    Notification::make()->title('Recovery key confirmed')->body('Uploads to S3 can start.')->success()->send();
                } catch (\Throwable $error) {
                    Notification::make()->title('Recovery key not confirmed')->danger()->body(Codes::error($error instanceof \RuntimeException ? $error->getMessage() : 'archive-key-unavailable'))->send();
                    $action->halt();
                }
            });
    }

    private function revealKey(): ?array
    {
        if ($this->revealedKey !== null) { return $this->revealedKey; }
        $this->authorizeAction();
        try {
            if (!$this->revealAllowed() || $this->revealGrantKey === null) { throw new \RuntimeException('archive-key-mismatch'); }
            $key = Runtime::revealRecoveryKey($this->revealGrantKey);
            if (!is_string($key['fingerprint'] ?? null) || !hash_equals($this->revealGrantKey, $key['fingerprint'])) {
                throw new \RuntimeException('archive-key-mismatch');
            }
        } catch (\Throwable $error) {
            return $this->revealedKey = ['error' => $error instanceof \RuntimeException ? $error->getMessage() : 'archive-key-unavailable'];
        }
        return $this->revealedKey = ['secret' => (string) ($key['secret'] ?? ''), 'fingerprint' => (string) ($key['fingerprint'] ?? '')];
    }

    private function recoveryKeySchema(): array
    {
        if (!$this->revealAllowed()) {
            return [Text::make('Confirm Show recovery key first.')];
        }
        $key = $this->revealKey();
        if (isset($key['error'])) {
            return [Callout::make('The recovery key can\'t be shown')->danger()->description(Codes::error($key['error']))];
        }
        return [
            Text::make('Without it, backups in S3 can\'t be restored if this server is lost. Keep it outside this server, for example in a password manager.')->color('neutral'),
            $this->command($key['secret'])->size('lg'),
            Sheet::plainRow(Text::make('The file also says where your backups are and how to restore them without this server.'), [$this->downloadRecoveryKeyAction()]),
            Text::make('Keep your login to the S3 provider there too. The S3 keys saved here are lost with the server.')->color('neutral'),
            Sheet::row(TextEntry::make('key_fingerprint')->label('Fingerprint')->state($key['fingerprint'])->fontFamily(FontFamily::Mono)
                ->extraAttributes(['style' => 'overflow-wrap: anywhere'])->belowContent([Text::make('Not secret. It names the key on your backups.')])),
        ];
    }

    public function downloadRecoveryKeyAction(): Action
    {
        return Action::make('downloadRecoveryKey')->label('Download')->icon('ri-download-2-line')->color('gray')->button()->outlined()->size(Size::Small)
            ->visible(fn () => $this->keyState() !== 'none')
            ->action(function () {
                $this->authorizeAction();
                try {
                    // A fresh signed address each time; it expires after a few minutes.
                    $url = Runtime::recoveryKeyUrl();
                    FilamentView::spaUrlExceptions([$url]);
                    $this->redirect($url, navigate: false);
                } catch (\Throwable $error) {
                    Notification::make()->title('Recovery key not downloaded')->danger()->body(Codes::error($error instanceof \RuntimeException ? $error->getMessage() : 'archive-key-unavailable'))->send();
                }
            });
    }

    public function rotateRecoveryKeyAction(): Action
    {
        return Action::make('rotateRecoveryKey')->label('Create new key')->color('gray')->button()->outlined()->size(Size::Small)
            ->visible(fn () => $this->keyState() === 'active' && $this->pendingKeyShort() === null)
            ->requiresConfirmation()->modalHeading('Create a new recovery key?')
            ->modalDescription('Keep every recovery key you\'ve saved: earlier backups still need them. New uploads switch to the new key after you save it and confirm.')
            ->modalSubmitActionLabel('Create key')
            ->action(function () {
                $this->authorizeAction();
                try {
                    Runtime::encryptionKey('generate');
                    $this->overviewCache = null;
                    $this->openRecoveryKey();
                } catch (\Throwable $error) {
                    Notification::make()->title('Recovery key not created')->danger()->body(Codes::error($error instanceof \RuntimeException ? $error->getMessage() : 'archive-key-invalid'))->send();
                }
            });
    }

    public function discardRecoveryKeyAction(): Action
    {
        return Action::make('discardRecoveryKey')->label('Discard this key')->color('danger')->link()
            ->visible(fn () => $this->pendingKeyShort() !== null && !($this->keyState() === 'active' && $this->keyInfo()['acknowledged'] && blank($this->keyInfo()['pending_short'])))
            ->requiresConfirmation()->modalHeading('Discard the unconfirmed recovery key?')
            ->modalDescription(fn () => $this->keyState() === 'active'
                ? 'Uploads keep using recovery key ' . $this->keyInfo()['short'] . '.'
                : 'Uploads to S3 stay paused until a new key is created and confirmed. Save settings to create one.')
            ->modalSubmitActionLabel('Discard key')
            ->action(function () {
                $this->authorizeAction();
                try {
                    Runtime::encryptionKey('discard-pending');
                    $this->overviewCache = null;
                    Notification::make()->title('Recovery key discarded')->success()->send();
                } catch (\Throwable $error) {
                    Notification::make()->title('Recovery key not discarded')->danger()->body(Codes::error($error instanceof \RuntimeException ? $error->getMessage() : 'archive-key-unavailable'))->send();
                }
            });
    }
}
