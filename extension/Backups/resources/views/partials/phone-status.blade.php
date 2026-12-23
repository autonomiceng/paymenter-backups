{{-- A history row's status and note under its date, for phones. --}}
<span @if ($record['status_tone']) data-backups-tone="{{ $record['status_tone'] }}" @endif><x-filament::badge :color="$record['status_color']" size="sm" :href="$record['status_url'] ?? null" :tag="isset($record['status_url']) ? 'a' : 'span'">{{ $record['status_label'] }}</x-filament::badge></span>
@if ($record['detail'])<span style="display: block; margin-top: .25rem">{{ $record['detail'] }}</span>@endif
