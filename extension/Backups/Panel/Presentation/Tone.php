<?php
// MIT, Copyright (c) 2026 Autonomic Engineering.
declare(strict_types=1);
namespace Paymenter\Extensions\Others\Backups\Panel\Presentation;
/** The five status tones. A page never picks one: a State gives it for its reader, and the mark comes from the tone
 * (a skin draws it from data-domains-tone). The set is closed: a new state takes one of these
 * five, and no page or state adds a tone or mark. */
enum Tone: string
{
    /** Solid green, check: done or healthy. */
    case Ok = 'ok';
    /** Hollow grey, minus: stopped on purpose, or nothing to do. */
    case Off = 'off';
    /** Hollow cyan, node: we or the registrar are working on it. */
    case Progress = 'prog';
    /** Solid amber, "!": this reader must do something. */
    case Attention = 'warn';
    /** Solid red, x: it broke. */
    case Failed = 'err';
    /** The tone behind a Filament color, for words that come with their color. */
    public static function forColor(string $color): ?self
    { return match ($color) { 'success' => self::Ok, 'gray' => self::Off, 'info' => self::Progress, 'warning' => self::Attention, 'danger' => self::Failed, default => null }; }
}
