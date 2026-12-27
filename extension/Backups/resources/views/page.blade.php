<x-filament-panels::page x-data="{ backupsTab: null }">
    {{-- Rendered once per page. Otherwise the history table renders it inside the Backups tab. Out of the page's flow,
         so its empty box adds no gap above the tabs. --}}
    <div style="position: absolute"><x-filament-actions::modals /></div>
    @if ($this->following === 'stopped')
        <p x-show="backupsTab === 'backups'" role="status">This page stopped updating. <x-filament::link tag="button" wire:click="checkAgain">Check again</x-filament::link></p>
    @elseif ($this->following !== null)
        {{-- Livewire polls only while this dot shows: during a task, and from the next scheduled start. It hides on the other
             tabs, while a typed secret waits to be saved, because a request would clear it, and behind a dialog, which a
             request would draw again. --}}
        <div wire:key="follow-{{ $this->following }}" wire:poll.5s.visible aria-hidden="true"
            x-data="{
                due: false,
                timer: null,
                init() {
                    const at = Date.now() + {{ $this->following === 'task' ? 0 : max(0, (int) $this->following - time()) * 1000 }}
                    const check = () => (this.due = Date.now() >= at)
                    check()
                    this.timer = setInterval(check, 1000)
                },
                destroy() { clearInterval(this.timer) },
            }"
            x-show="due && backupsTab === 'backups' && ! $wire.mountedActions?.length && ! {{ $this::TYPED_SECRET_JS }}"
            style="position: fixed; top: 0; left: 0; width: 1px; height: 1px; pointer-events: none"></div>
    @endif
    {{ $this->content }}
</x-filament-panels::page>
