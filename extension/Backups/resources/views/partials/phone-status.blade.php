{{-- A history row's status and note under its date, for phones. --}}
<span @if ($tone) data-backups-tone="{{ $tone }}" @endif><x-filament::badge :color="$record['status_color']" size="sm">{{ $record['status_label'] }}</x-filament::badge></span>
@if ($record['detail'])<span style="display: block; margin-top: .25rem">{{ $record['detail'] }}</span>@endif
