<?php
// MIT, Copyright (c) 2026 Autonomic Engineering.
declare(strict_types=1);
namespace Paymenter\Extensions\Others\Backups\Panel;
use Illuminate\Contracts\Support\Htmlable;
use Illuminate\Support\HtmlString;
use Paymenter\Extensions\Others\Backups\Panel\Presentation\{Fact, Reader, State, Tone};
/** A page head: the title, then one line with the record's own state, a few facts and one link. It only
 * renders what it is given: no queries, and a job never takes the head (a job gets its own row). Header actions stay
 * native Filament actions on the page, so their modals, authorisation and refresh hooks are untouched.
 * A page returns heading() from getHeading() and line() from getSubheading(). */
final class Head
{
    private ?State $state = null;
    private ?string $record = null;
    /** @var list<array{label:string,fact:Fact}> */
    private array $facts = [];
    private ?array $link = null;
    /** @var ?array{label:string,color:string,tone:?Tone,sentence:string|Htmlable} */
    private ?array $badge = null;
    private function __construct(public readonly string $title, public readonly Reader $reader) {}
    public static function make(string $title, Reader $reader): self { return new self($title, $reader); }
    /** The record's own state. $record names the record, so a skin sweeps the mark only when this record's state changes. */
    public function state(State $state, string $record): self { $this->state = $state; $this->record = $record; return $this; }
    /** A history record's own word on the stock badge, then its sentence. */
    public function badge(string $label, string $color, string|Htmlable|null $sentence): self
    { $this->badge = ['label' => $label, 'color' => $color, 'tone' => Tone::forColor($color), 'sentence' => $sentence ?? '']; return $this; }
    /** A fact on the line, after its short label: "Expires Mar 4, 2027". */
    public function fact(string $label, Fact $fact): self { $this->facts[] = ['label' => $label, 'fact' => $fact]; return $this; }
    /** The one link on the line, such as the registrar account. */
    public function link(string $label, string $url): self { $this->link = ['label' => $label, 'url' => $url]; return $this; }
    public function heading(): Htmlable
    { return new HtmlString(view('backups::panel.head-title', ['title' => $this->title])->render()); }
    /** Null when there is nothing to say under the title. */
    public function line(): ?Htmlable
    {
        if ($this->state === null && $this->badge === null && $this->facts === [] && $this->link === null) { return null; }
        return new HtmlString(view('backups::panel.head-line', ['tone' => $this->state?->tone($this->reader), 'word' => $this->state?->label(),
            'record' => $this->record, 'badge' => $this->badge, 'facts' => $this->facts, 'link' => $this->link])->render());
    }
}
