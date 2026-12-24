<?php
// MIT, Copyright (c) 2026 Autonomic Engineering.
declare(strict_types=1);
namespace Paymenter\Extensions\Others\Backups\Panel\Presentation;
/** The dictionary entry every State and Plain case carries: the nearest existing words, why none of them fits, and when
 * that was decided, so a new word arrives with its reason. */
#[\Attribute(\Attribute::TARGET_CLASS_CONSTANT)]
final class Entry
{
    /** @param list<State|Plain> $nearest */
    public function __construct(public readonly array $nearest, public readonly string $why, public readonly string $decided) {}
}
