{{-- MIT, Copyright (c) 2026 Autonomic Engineering. The one line under a page title (Panel\Head): the record's state with its mark, facts, then one link. A history record has the stock badge and a sentence instead. Spans only, since Filament puts it in a paragraph. --}}
<span class="{{ $badge === null ? 'domains-panel-head-line' : 'domains-head-line' }}" data-piece="head-line">@if ($badge !== null)<span class="domains-head-state" data-backups-tone="{{ $badge['tone']?->value }}"><x-filament::badge :color="$badge['color']" size="lg">{{ $badge['label'] }}</x-filament::badge></span>@if ($badge['sentence'] !== '') <span class="domains-head-step">{{ $badge['sentence'] }}</span>@endif
@elseif ($word !== null)<span class="domains-panel-st" data-domains-tone="{{ $tone->value }}" data-domains-record="{{ $record }}">{{ $word }}</span>@endif
@foreach ($facts as $item) <span class="domains-panel-head-fact">{{ $item['label'] }} @include('backups::panel.fact', ['fact' => $item['fact']])</span>@endforeach
@if ($link)
    <a class="domains-panel-link" href="{{ $link['url'] }}"
        @if (str_ends_with($link['url'], '#schedule')) x-cloak x-show="backupsTab !== 'settings'" @endif
    >{{ $link['label'] }}</a>
@endif</span>
