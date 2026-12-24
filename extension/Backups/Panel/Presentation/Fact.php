<?php
// MIT, Copyright (c) 2026 Autonomic Engineering.
declare(strict_types=1);
namespace Paymenter\Extensions\Others\Backups\Panel\Presentation;
/** Data a page shows as a value: a date, a list of names or a host name. No constructor takes free text, so a status
 * word can't arrive as a fact. A constructor that reads data returns null when there is nothing to show; the page then
 * shows a state instead of printing a blank. */
final class Fact
{
    /** $kind says how the value reads: text and host are names (host in mono), date is a time. */
    private function __construct(public readonly string $kind, public readonly string $text, public readonly ?string $datetime = null, public readonly ?string $title = null, public readonly bool $instant = false)
    { assert(!self::isWord($text), 'A fact never reads as a state or plain word: '.$text); }

    /** Host lists keep host metadata. At most three names, then a count: "Enom TEST, NameSilo and 4 more". Callers order them, most used first. @param list<string> $names */
    public static function names(array $names): ?self
    {
        $names = array_values(array_filter(array_map(static fn (string $name): string => trim(preg_replace('/\s+/u', ' ', $name)), $names), static fn (string $name): bool => $name !== ''));
        if ($names === []) { return null; }
        $kind = count(array_filter($names, static fn (string $name): bool => self::host($name) !== null)) === count($names) ? 'host' : 'text';
        return new self($kind, implode(', ', array_slice($names, 0, 3)).(count($names) > 3 ? ' and '.(count($names) - 3).' more' : ''));
    }
    /** A domain or nameserver name, in mono. Null for anything that isn't a host name. */
    public static function host(?string $name): ?self
    {
        $name = strtolower(rtrim(trim((string) $name), '.'));
        return strlen($name) <= 253 && preg_match('/^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9-]{2,63}$/D', $name) === 1 ? new self('host', $name) : null;
    }
    /** A moment. Staff read date and time in their browser's zone (the moment partial), with UTC on hover and the site's
     * staff zone, named, as the text without script. Customers read the date only, a calendar day. */
    public static function date(int|\DateTimeInterface $at, Reader $reader): self
    {
        $at = $at instanceof \DateTimeInterface ? $at->getTimestamp() : $at;
        if ($reader === Reader::Customer) { $day = StaffTime::local($at); return new self('date', $day->format('M j, Y'), $day->format('Y-m-d')); }
        $utc = new \DateTimeImmutable('@'.$at);
        return new self('date', StaffTime::at($at), $utc->format('Y-m-d\TH:i:s\Z'), $utc->format('M j, Y, g:i A').' UTC', true);
    }
    /** True when $text is a State or Plain word or a status word Messages types, so computed text can't pass for one. */
    public static function isWord(string $text): bool
    {
        $words = [...array_map(static fn (State|Plain $case): string => $case->label(), [...State::cases(), ...Plain::cases()]), ...State::TYPED_IN_MESSAGES];
        return in_array(mb_strtolower(trim($text)), array_map(mb_strtolower(...), $words), true);
    }
}
