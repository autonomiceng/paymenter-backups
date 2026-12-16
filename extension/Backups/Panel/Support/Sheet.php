<?php
// MIT, Copyright (c) 2026 Autonomic Engineering.
declare(strict_types=1);
namespace Paymenter\Extensions\Others\Backups\Panel\Support;
use Filament\Actions\Action;
use Filament\Schemas\Components\{Component,Group,Section};
use Illuminate\Contracts\Support\Htmlable;
/** The detail page layout: a sheet of sections with a rail beside it.
 * It emits plain Filament plus domains-* class names, and data-piece on each piece's root so a walk can crop it. A skin draws the sheet from those; without one it stays stacked Filament sections. */
final class Sheet
{
    /** @param list<Component> $sheet @param list<Component> $rail The rail drops under the sheet on narrow screens. */
    public static function split(array $sheet,array $rail,?string $key=null): Group
    {
        return Group::make([
            Group::make($sheet)->key($key)->columnSpan(['default'=>1,'xl'=>2])->extraAttributes(['class'=>'domains-sheet','data-piece'=>'sheet']),
            Group::make($rail)->columnSpan(1)->extraAttributes(['class'=>'domains-rail','data-piece'=>'rail']),
        ])->columns(['default'=>1,'xl'=>3])->columnSpanFull()->extraAttributes(['class'=>'domains-split','data-piece'=>'split']);
    }
    /** @param list<Component> $rows @param list<Action|Component> $after Beside the title. */
    public static function section(string $title,array $rows,string|Htmlable|null $note=null,?string $key=null,array $after=[]): Section
    {
        $section=Section::make($title)->schema($rows)->description($note)->extraAttributes(['class'=>'domains-sec','data-piece'=>'section']);
        if($key!==null){$section->key($key);}
        return $after?$section->afterHeader($after):$section;
    }
}
