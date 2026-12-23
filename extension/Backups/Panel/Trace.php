<?php
// MIT, Copyright (c) 2026 Autonomic Engineering.
declare(strict_types=1);
namespace Paymenter\Extensions\Others\Backups\Panel;
use Filament\Actions\Action;
use Filament\Schemas\Components\Component;
use Filament\Support\Components\Contracts\HasEmbeddedView;
use Paymenter\Extensions\Others\Backups\Panel\Presentation\{Fact, Reader, State};
/** Things that happened in order (activity, checks, setup steps): one thin line with a rail-size mark per step. Each
 * step is a State with its word, the event's own label, when, who, and an optional reason. The mark and word tone
 * come from the State for this reader; staff see the time, customers the date. An event with no state of its own (a
 * note, a request) passes null and draws no mark and no word, never a borrowed Completed. Emits an ordered list with
 * data-domains-tone, so without a skin it reads as a plain numbered list. */
final class Trace extends Component implements HasEmbeddedView
{
    /** @var list<array{label:string,state:?State,at:?Fact,by:?string,reason:?string,record:?string,link:?Action}> */
    private array $steps = [];
    final public function __construct(private Reader $reader) {}
    public static function make(Reader $reader): self
    {
        $trace = app(self::class, ['reader' => $reader]);
        $trace->configure();
        return $trace;
    }
    /** $label is the event as history names it ("Renewal sent to Enom TEST"). $state is null for an event with no
     * state of its own. $by is who did it ("the customer",
     * "Sam"). $reason is a sentence with no time. $record names the step, so a skin sweeps it only on a real change.
     * $link opens where the reason and its fix are shown. */
    public function step(string $label, ?State $state, int|\DateTimeInterface|null $at = null, ?string $by = null, ?string $reason = null, ?string $record = null, ?Action $link = null): self
    {
        if (trim($label) === '') { throw new \InvalidArgumentException('A step needs its label.'); }
        if ($reason !== null && (trim($reason) === '' || Fact::isWord($reason))) { throw new \InvalidArgumentException('A reason is a sentence, never a state or plain word.'); }
        $this->steps[] = ['label' => $label, 'state' => $state, 'at' => $at === null ? null : Fact::date($at, $this->reader),
            'by' => $by === null || trim($by) === '' ? null : trim($by), 'reason' => $reason, 'record' => $record, 'link' => $link];
        return $this;
    }
    public function toEmbeddedHtml(): string
    {
        return view('backups::panel.trace', ['steps' => array_map(fn (array $step): array => [...$step,
            'tone' => $step['state']?->tone($this->reader), 'word' => $step['state']?->label(), 'link' => $step['link']?->toHtml()], $this->steps)])->render();
    }
}
