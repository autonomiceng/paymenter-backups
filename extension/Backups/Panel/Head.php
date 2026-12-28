<?php
namespace Paymenter\Extensions\Others\Backups\Panel;

use Illuminate\Contracts\Support\Htmlable;
use Illuminate\Support\HtmlString;

/** The line under a page's or a dialog's title: one badge, then a sentence or a link. */
final class Head
{
    /** @param ?array{string, string} $link Label and address. */
    public static function line(string $label, string $color, string|Htmlable|null $sentence = null, ?array $link = null): Htmlable
    {
        return new HtmlString(view('backups::partials.head-line', ['label' => $label, 'color' => $color, 'tone' => Support\Sheet::tone($color), 'sentence' => $sentence, 'link' => $link])->render());
    }
}
