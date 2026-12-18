<?php
namespace Paymenter\Extensions\Others\Backups\Admin\Support;

use Filament\Actions\Action;
use Filament\Infolists\Components\TextEntry;
use Filament\Schemas\Components\{Actions, Component, Flex, Group, Html, Section};
use Filament\Support\Enums\Size;
use Illuminate\Contracts\Support\Htmlable;
use Illuminate\Support\HtmlString;

/** Plain Filament schemas using the shared skin's existing sheet selectors.
 * The historical domains-* CSS names do not require the Domains extension. */
final class Sheet
{
    public static function make(array $sections): Group
    {
        return Group::make($sections)->extraAttributes(['class' => 'domains-sheet']);
    }

    public static function section(string|\Closure $title): Section
    {
        return Section::make($title)->extraAttributes(['class' => 'domains-sec']);
    }

    /** A labelled row. $inline false puts the label above, for narrow places such as the rail. */
    public static function row(TextEntry $entry, array $actions = [], bool $inline = true): Flex
    {
        $children = [$entry->inlineLabel($inline)->grow()];
        if ($actions) { $children[] = Actions::make($actions)->grow(false); }
        $row = Flex::make($children)->from('md')->extraAttributes(['class' => 'domains-row']);
        return $actions ? $row : $row->hiddenWhenAllChildComponentsHidden();
    }

    /** A question mark after the label. Hover, keyboard focus or a tap shows the text; screen readers read it as the button name. */
    public static function hint(TextEntry $entry, string $text): TextEntry
    {
        if ($text === '') { return $entry; }
        return $entry->hintAction(Action::make($entry->getName() . 'Hint')->label($text)->icon('ri-question-line')->iconButton()
            ->color('gray')->size(Size::Small)->tooltip($text)->alpineClickHandler('$el.focus()')->extraAttributes(['class' => 'backups-hint']));
    }

    public static function rows(array $entries, array $actions = []): array
    {
        return array_map(static fn (TextEntry $entry) => self::row($entry, $actions[$entry->getName()] ?? []), $entries);
    }

    /** Native form fields and prose keep their own semantics inside padded sheet rows. */
    public static function contentRows(array|\Closure $components): \Closure
    {
        return static fn () => array_map(static fn (Component $component) => Flex::make([$component->grow()])
            ->hiddenWhenAllChildComponentsHidden()->visibleJs($component->getVisibleJs())->hiddenJs($component->getHiddenJs())
            ->from('md')->extraAttributes(['class' => 'domains-row']), $components instanceof \Closure ? $components() : $components);
    }

    /** The sheet with a rail beside it; the rail drops below the sheet on narrow screens. $end, such as Save, follows the sheet. */
    public static function split(array $sheet, array $rail, array $end = []): Group
    {
        return Group::make([
            Group::make([Group::make($sheet)->extraAttributes(['class' => 'domains-sheet']), ...$end])->columnSpan(['default' => 1, 'xl' => 2]),
            Group::make($rail)->columnSpan(1)->extraAttributes(['class' => 'domains-rail']),
        ])->columns(['default' => 1, 'xl' => 3])->columnSpanFull()->extraAttributes(['class' => 'domains-split']);
    }

    /** A state word with its mark. Plain Filament shows the same word as a badge. */
    public static function state(TextEntry $entry, ?string $color): TextEntry
    {
        return $entry->badge()->color($color)->extraEntryWrapperAttributes(['data-backups-tone' => StatusTone::forColor($color)]);
    }

    /** The status line under a title: mark, state word, then one sentence. */
    public static function headLine(string $color, string $label, string|Htmlable|null $step = null): HtmlString
    {
        $badge = view('filament::components.badge', ['color' => $color, 'size' => 'lg', 'slot' => new HtmlString(e($label))])->render();
        $step = $step instanceof Htmlable ? $step->toHtml() : e((string) $step);
        return new HtmlString('<span class="domains-head-line"><span class="domains-head-state" data-backups-tone="' . e(StatusTone::forColor($color) ?? '') . '">'
            . $badge . '</span>' . ($step !== '' ? ' <span class="domains-head-step">' . $step . '</span>' : '') . '</span>');
    }

    /**
     * Marked checks, each {label, color, value?, detail?, content?}: a list to screen readers, plain lines without a skin.
     * Each check stacks its line and any commands 8px apart, 12px from the next check. backups-check marks this
     * Backups-only layout; the shared domains-trace-item gives the mark and tone.
     */
    public static function steps(array $steps): Group
    {
        return Group::make(array_map(static fn (array $step) => Flex::make([
            Html::make(new HtmlString(view('backups::partials.step', $step)->render())),
            ...($step['content'] ?? []),
        ])->extraAttributes(['class' => 'domains-trace-item backups-check', 'role' => 'listitem', 'data-backups-tone' => StatusTone::forColor($step['color']) ?? 'off',
            'style' => 'flex-direction: column; align-items: stretch; gap: 8px; min-width: 0']), $steps))
            ->dense()->extraAttributes(['class' => 'backups-checks', 'role' => 'list']);
    }
}
