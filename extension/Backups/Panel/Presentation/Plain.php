<?php
// MIT, Copyright (c) 2026 Autonomic Engineering.
declare(strict_types=1);
namespace Paymenter\Extensions\Others\Backups\Panel\Presentation;
use Filament\Support\Contracts\HasLabel;
/** Fixed factual words with no mark and no tone: a setting's value or an answer. They are not statuses, so a
 * page can't make Off grey. Same Entry as State. */
enum Plain: string implements HasLabel
{
    #[Entry([], 'A setting that is off. Stopped is a status.', 'Off stops being a status word. Nov 12, 2026.')]
    case Off = 'off';
    #[Entry([State::NotReadYet], 'A list that was read and has no items. Not read yet means it was never read.', 'Nov 12, 2026.')]
    case None = 'none';

    public function label(): string
    {
        return match ($this) { self::Off => 'Off', self::None => 'None' };
    }
    public function getLabel(): string { return $this->label(); }
}
