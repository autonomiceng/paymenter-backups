<?php
// MIT, Copyright (c) 2026 Autonomic Engineering.
declare(strict_types=1);
namespace Paymenter\Extensions\Others\Backups\Panel\Support;
use Filament\Actions\Action;
use Filament\Infolists\Components\TextEntry;
use Filament\Schemas\Components\{Actions,Component,Flex,Group,Html,Section};
use Filament\Support\Enums\Size;
use Illuminate\Contracts\Support\Htmlable;
use Illuminate\Support\HtmlString;
use Paymenter\Extensions\Others\Backups\Panel\Presentation\Tone;
/** The one sheet: sections of rows, with an optional rail beside them.
 * It emits plain Filament plus domains-* class names, and data-piece on each piece's root so a walk can crop it. A skin draws the sheet from those; without one it stays stacked Filament sections. */
final class Sheet
{
    /** @param list<Component> $sections */
    public static function make(array $sections): Group
    { return Group::make($sections)->extraAttributes(['class'=>'domains-sheet','data-piece'=>'sheet']); }
    /** @param list<Component> $sheet @param list<Component> $rail The rail drops under the sheet on narrow screens. @param list<Component> $end Follows the sheet and stays above a dropped rail, such as Save. */
    public static function split(array $sheet,array $rail,?string $key=null,array $end=[]): Group
    {
        $main=self::make($sheet)->key($key);
        return Group::make([
            ($end?Group::make([$main,...$end]):$main)->columnSpan(['default'=>1,'xl'=>2]),
            Group::make($rail)->columnSpan(1)->extraAttributes(['class'=>'domains-rail','data-piece'=>'rail']),
        ])->columns(['default'=>1,'xl'=>3])->columnSpanFull()->extraAttributes(['class'=>'domains-split','data-piece'=>'split']);
    }
    /** @param list<Component> $rows Or set them later with schema(). @param list<Action|Component> $after Beside the title. */
    public static function section(string|\Closure $title,array $rows=[],string|Htmlable|null $note=null,?string $key=null,array $after=[]): Section
    {
        $section=Section::make($title)->schema($rows)->description($note)->extraAttributes(['class'=>'domains-sec','data-piece'=>'section']);
        if($key!==null){$section->key($key);}
        return $after?$section->afterHeader($after):$section;
    }
    /** A labelled native entry with its actions. $inline false puts the label above, for narrow places such as the rail. */
    public static function row(TextEntry $entry,array $actions=[],bool $inline=true): Flex
    {
        $row=self::flex([$entry->inlineLabel($inline)->grow(),...($actions?[Actions::make($actions)->grow(false)]:[])]);
        return $actions?$row:$row->hiddenWhenAllChildComponentsHidden();
    }
    /** @param list<TextEntry> $entries @param array<string,list<Action>> $actions By entry name. */
    public static function rows(array $entries,array $actions=[]): array
    { return array_map(static fn(TextEntry $entry)=>self::row($entry,$actions[$entry->getName()]??[]),$entries); }
    /** Form fields and prose, one row each. A row hides with its field, including a field the browser shows and hides. */
    public static function contentRows(array|\Closure $components): \Closure
    {
        return static fn()=>array_map(static fn(Component $component)=>self::flex([$component->grow()])->hiddenWhenAllChildComponentsHidden()
            ->visibleJs($component->getVisibleJs())->hiddenJs($component->getHiddenJs()),$components instanceof \Closure?$components():$components);
    }
    private static function flex(array $children): Flex
    { return Flex::make($children)->from('md')->extraAttributes(['class'=>'domains-row']); }
    /** A question mark after a native entry's label. Hover, keyboard focus or a tap shows the text; screen readers read it as the button name. */
    public static function hint(TextEntry $entry,string $text): TextEntry
    {
        if($text===''){return $entry;}
        return $entry->hintAction(Action::make($entry->getName().'Hint')->label($text)->icon('ri-question-line')->iconButton()
            ->color('gray')->size(Size::Small)->tooltip($text)->alpineClickHandler('$el.focus()')->extraAttributes(['class'=>'backups-hint']));
    }
    /** Marked checks, each {label, color, value?, detail?, content?}: a list to screen readers, plain lines without a skin.
     * Unlike a Trace, a check can hold commands. It stacks its line and any commands 8px apart, 12px from the next check. */
    public static function steps(array $steps): Group
    {
        return Group::make(array_map(static fn(array $step)=>Flex::make([Html::make(new HtmlString(view('backups::partials.step',$step)->render())),...($step['content']??[])])
            ->extraAttributes(['class'=>'domains-trace-item backups-check','role'=>'listitem','data-backups-tone'=>(Tone::forColor($step['color'])??Tone::Off)->value,
                'style'=>'flex-direction: column; align-items: stretch; gap: 8px; min-width: 0']),$steps))->dense()->extraAttributes(['class'=>'backups-checks','role'=>'list']);
    }
}
