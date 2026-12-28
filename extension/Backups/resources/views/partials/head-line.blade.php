{{-- Spans only: Filament puts this line in a paragraph. --}}
<span class="domains-head-line" data-piece="head-line"><span class="domains-head-state" data-backups-tone="{{ $tone }}"><x-filament::badge :color="$color" tag="span">{{ $label }}</x-filament::badge></span>
@if (filled($sentence)) <span class="domains-head-step">{{ $sentence }}</span>@endif
@if ($link) <x-filament::link :href="$link[1]" size="sm">{{ $link[0] }}</x-filament::link>@endif</span>
