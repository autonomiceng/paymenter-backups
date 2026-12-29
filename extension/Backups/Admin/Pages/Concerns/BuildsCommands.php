<?php
namespace Paymenter\Extensions\Others\Backups\Admin\Pages\Concerns;

use Filament\Actions\Action;
use Filament\Schemas\Components\Text;
use Filament\Schemas\Components\UnorderedList;
use Filament\Support\Enums\FontFamily;
use Filament\Support\Enums\Size;
use Illuminate\Support\HtmlString;
use Illuminate\Support\Js;
use Paymenter\Extensions\Others\Backups\Messages;
use Paymenter\Extensions\Others\Backups\Panel\Support\Sheet;
use Paymenter\Extensions\Others\Backups\Runtime;
use Paymenter\Extensions\Others\Backups\Settings;

trait BuildsCommands
{
    private static function shell(string $word): string
    {
        return preg_match('~^[A-Za-z0-9_@%+=:,./-]+$~D', $word) ? $word : escapeshellarg($word);
    }

    /** Cron parses percent before the shell, even inside quoted arguments. */
    private static function cronShell(string $word): string
    {
        return implode('\\%', array_map([self::class, 'shell'], explode('%', $word)));
    }

    private function safePrivateRoot(): ?string
    {
        try { return Runtime::rootFrom($this->savedPaths()); } catch (\Throwable $error) { return null; }
    }

    private function binary(string $tool, string $fallback): string
    {
        $checked = $this->checks()['tools'][$tool] ?? [];
        $configured = $this->formValues()[$tool] ?? '';
        return $configured ?: (is_string($checked['resolved'] ?? null) ? $checked['resolved'] : $fallback);
    }

    /** Cron line for Paymenter's scheduler, from the engine. The fallback mirrors its format. */
    private function schedulerLine(): string
    {
        $line = $this->checks()['jobs']['suggestions']['scheduler'] ?? null;
        if (is_string($line) && $line !== '') { return $line; }
        $script = Runtime::guardedSchedulerPath();
        if (base_path() === '/app' && $script !== '') {
            foreach ($this->checks()['jobs']['items'] ?? [] as $job) {
                $command = $job['command'] ?? null;
                $lock = $job['lock'] ?? null;
                if (($job['kind'] ?? null) === 'scheduler' && ($job['coordination'] ?? null) === 'coordinated'
                    && is_string($lock) && $lock !== ''
                    && is_string($command) && $command === '/usr/bin/flock -n ' . self::shell($lock) . ' /usr/local/bin/php ' . self::shell($script)) {
                    return '* * * * * /usr/bin/flock -n ' . self::cronShell($lock) . ' /usr/local/bin/php ' . self::cronShell($script) . ' >/dev/null 2>&1';
                }
            }
        }
        $root = $this->safePrivateRoot() ?? '/path/to/paymenter-backups-private';
        return '* * * * * /usr/bin/flock -n ' . self::cronShell($root . '/scheduler.lock') . ' ' . self::cronShell($this->binary('php', PHP_BINDIR . '/php')) . ' ' . self::cronShell(base_path('artisan')) . ' schedule:run >/dev/null 2>&1';
    }

    private function queueLine(): string
    {
        $line = $this->checks()['jobs']['suggestions']['queue'] ?? null;
        if (is_string($line) && $line !== '') { return $line; }
        $root = $this->safePrivateRoot() ?? '/path/to/paymenter-backups-private';
        return '* * * * * /usr/bin/flock -n ' . self::cronShell($root . '/queue.lock') . ' ' . self::cronShell($this->binary('php', PHP_BINDIR . '/php')) . ' ' . self::cronShell(base_path('artisan')) . ' queue:work --stop-when-empty --max-time=50 >/dev/null 2>&1';
    }

    /** Paymenter's daily billing time and the window full backups keep clear, as clock times the engine works out. */
    private function billingWindow(): ?array
    {
        $billing = $this->checks()['billing'] ?? null;
        foreach (['time', 'window_before', 'window_after'] as $key) {
            if (!is_string($billing[$key] ?? null) || !preg_match(Settings::TIME, $billing[$key])) { return null; }
        }
        $zone = is_string($billing['timezone'] ?? null) && $billing['timezone'] !== '' ? $billing['timezone'] : 'UTC';
        return ['time' => $billing['time'], 'timezone' => $zone, 'start' => $billing['window_before'], 'end' => $billing['window_after']];
    }

    private function billingSentence(): ?string
    {
        $window = $this->billingWindow();
        return $window ? 'Daily billing runs at ' . $window['time'] . ' ' . $window['timezone'] . '. Full backups won\'t start between ' . $window['start'] . ' and ' . $window['end'] . '.' : null;
    }

    private static function copyJs(string $text, string $failure = Messages::COPY_FAILED): string
    {
        $value = Js::from($text);
        $message = Js::from($failure);
        return <<<JS
            (async () => {
                const tooltip = { theme: \$store.theme, placement: 'bottom-end', offset: [0, 3] };
                try {
                    await navigator.clipboard.writeText({$value});
                } catch {
                    \$tooltip({$message}, { ...tooltip, timeout: 5000 });
                    return;
                }
                \$tooltip('Copied', { ...tooltip, timeout: 2000 });
            })()
            JS;
    }

    private function copyAction(string $name, string $label, string $text, string $failure = Messages::COPY_FAILED): Action
    {
        return Action::make($name)->label($label)->icon('ri-file-copy-line')->button()->outlined()->size(Size::Small)->color('gray')
            ->visible(request()->isSecure())->alpineClickHandler(self::copyJs($text, $failure));
    }

    /** Keep meaningful whitespace inside its own span, separate from the Copy label. */
    private function command(string|\Closure $command): Text
    {
        $plain = static fn () => $command instanceof \Closure ? (string) $command() : $command;
        $secure = request()->isSecure();
        $copy = '<span class="backups-copy" aria-hidden="true" style="flex: none; margin-left: auto; padding-left: 1rem; font-family: var(--font-sans, inherit); font-weight: 600; color: var(--primary-600); user-select: none">Copy</span>';
        return Text::make(static fn () => new HtmlString('<span style="min-width: 0; overflow-wrap: anywhere; white-space: pre-wrap">' . e($plain()) . '</span>' . ($secure ? $copy : '')))
            ->fontFamily(FontFamily::Mono)
            ->tooltip($secure ? 'Copy' : null)
            ->extraAttributes([
                'data-backups-command' => true, 'tabindex' => '0',
                'class' => 'fi-input-wrp w-full px-4 py-2 backups-code',
                'style' => 'display: flex; gap: 1rem; min-width: 0; width: 100%; overflow-wrap: normal; max-width: 100%',
            ])
            ->extraAttributes(static fn () => $secure ? [
                'role' => 'button', 'class' => 'fi-copyable',
                'x-on:click' => e(self::copyJs($plain())),
                'x-on:keydown.enter.prevent' => '$el.click()',
                'x-on:keydown.space.prevent' => '$el.click()',
            ] : [], merge: true);
    }

    /** The script docs/STORAGE.md also holds, for this installation. */
    public function awsSetupAction(): Action
    {
        return Action::make('awsSetup')->label('Set up in AWS')->button()->outlined()->size(Size::Small)->color('gray')
            ->modalHeading('Set up in AWS')->modalWidth('3xl')
            ->schema(function () {
                $id = $this->overview()['installation_uuid'] ?? null;
                if (!is_string($id) || !preg_match('/\A[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\z/', $id)) {
                    return [Text::make(Messages::awsSetupBlocked($this->initialized()))];
                }
                $script = str_replace("\nID=INSTALLATION_ID\n", "\nID={$id}\n", file_get_contents(dirname(__DIR__, 3) . '/resources/aws-setup.sh'));
                $step = static fn (string $text) => Text::make(new HtmlString($text))->color('neutral');
                $copy = request()->isSecure() ? 'Copy' : 'Select and copy';
                return [
                    Sheet::plainRow($step('1. ' . $copy . ' the script to create a private bucket and an IAM user with access to it.'), [
                        $this->copyAction('copyAwsSetup', 'Copy', $script)]),
                    // Eight lines show and the rest scrolls. One click selects all of it, which is how to copy over HTTP.
                    Text::make(new HtmlString('<span style="white-space: pre">' . e($script) . '</span>'))->fontFamily(FontFamily::Mono)
                        ->extraAttributes(['data-backups-script' => true, 'tabindex' => '0', 'role' => 'region', 'aria-label' => 'Script', 'class' => 'fi-input-wrp backups-code',
                            'style' => 'display: block; box-sizing: border-box; width: 100%; max-height: calc(8lh + .75rem); padding: .75rem 1rem; overflow: auto; user-select: all']),
                    $step('2. Open <a class="underline" href="https://console.aws.amazon.com/cloudshell/home" target="_blank" rel="noopener noreferrer">AWS CloudShell</a> in the region you want to use. Paste the script and press Enter.'),
                    $step('3. Close this dialog and turn on Upload to S3. Enter the bucket name, region, access key ID and secret access key, then save. Use your saved keys if the script reports an existing key.'),
                ];
            })
            ->modalSubmitAction(false)->modalCancelActionLabel('Close');
    }

    /** A bulleted list. Items are blocks so each bullet sits on the first line of a wrapped item. */
    private function bullets(array $lines): UnorderedList
    {
        return UnorderedList::make(array_map(static fn ($line) => Text::make($line)->extraAttributes(['style' => 'display: block']), $lines))->columns(1);
    }

    private function settingsUrl(string $anchor = 'settings'): string
    {
        return static::getUrl(['tab' => 'settings']) . ($anchor !== 'settings' ? '#' . $anchor : '');
    }

    private function button(string $name, string $label, string $url): Action
    {
        return Action::make($name)->label($label)->url($url)->button()->outlined()->size(Size::Small)->color('gray');
    }

    /** The restore guide as a link inside a sentence. */
    private function guideLink(string $label = 'Restore guide', string $part = ''): string
    {
        return '<a class="underline" href="' . Messages::RESTORE_GUIDE . $part . '" target="_blank" rel="noopener noreferrer">' . e($label) . '</a>';
    }

    /** Where backups on this server are, even when the engine can't say. */
    private function backupFolder(): string
    {
        $folder = $this->storage()['local_path'] ?? $this->storage()['default_local_path'] ?? null;
        if (filled($folder)) { return $folder; }
        $saved = $this->formValues()['local_path'] ?? '';
        if ($saved !== '') { return $saved; }
        return ($this->safePrivateRoot() ?? '/path/to/paymenter-backups-private') . '/backups';
    }

    private function link(string $name, string $label, string $url): Action
    {
        return Action::make($name)->label($label)->url($url)->link()->size(Size::Small)->color('primary');
    }
}
