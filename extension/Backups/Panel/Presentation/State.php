<?php
// MIT, Copyright (c) 2026 Autonomic Engineering.
declare(strict_types=1);
namespace Paymenter\Extensions\Others\Backups\Panel\Presentation;
use Filament\Support\Contracts\HasLabel;
/** The status words of the overview, its checks and the page head, owned here and never synced. There a page passes a
 * case and never types the word, colour or mark. Backup and task rows don't use it: Messages types their words and
 * colours (runStatus, taskStatus, S3_COPY), and TYPED_IN_MESSAGES lists the ones with no case here. The shared block
 * (results and the availability states) keeps Domains' words and tones. Only staff read these pages, so every case
 * has one tone. HasLabel only: a State is never a Filament colour. */
enum State: string implements HasLabel
{
    #[Entry([], 'A check that passed.', 'Shared block. Nov 12, 2026.')]
    case Ok = 'ok';

    #[Entry([State::Checking], 'A value never read, or waiting its turn. Checking is a read happening now.', 'Shared block. Nov 12, 2026.')]
    case NotReadYet = 'not_read_yet';

    #[Entry([State::Queued, State::Running], 'A read or check waiting on something outside this server now.', 'Shared block. Nov 12, 2026.')]
    case Checking = 'checking';
    #[Entry([State::Running, State::Checking], 'Waiting to start. The reason says what it waits for.', 'Waiting and Starting merged into it. Nov 12, 2026.')]
    case Queued = 'queued';
    #[Entry([State::Queued], 'A backup or task running on this server now.', 'Nov 12, 2026.')]
    case Running = 'running';

    #[Entry([State::NeedsReview, State::NotReadYet], 'A setting staff must choose is empty, such as S3 keys for uploads.', 'Shared block. Replaces Missing on settings. Nov 12, 2026.')]
    case NotSet = 'not_set';
    #[Entry([State::NotSet, State::Failed], 'A check found something staff must fix before backups can run, and nothing broke.', 'Not ready and Not saved merged into it. Nov 12, 2026.')]
    case NeedsReview = 'needs_review';
    #[Entry([State::NeedsReview, State::Failed], 'A cron job has not run: Paymenter\'s own, so nothing scheduled starts, or the separate health check\'s.', 'Nov 12, 2026.')]
    case NotRunning = 'not_running';
    #[Entry([State::NotSet, State::NotRunning], 'Both backup types are off, so no backup runs on its own. Not set would read as a missing value, and the cron job is fine.', 'Dec 16, 2026.')]
    case NoSchedule = 'no_schedule';
    #[Entry([State::NotReadYet, State::NeedsReview], 'A result that was true once but settings changed since, like the storage test.', 'Stale and Test again merged into it. Nov 12, 2026.')]
    case OutOfDate = 'out_of_date';
    #[Entry([], 'A backup whose copy has not been checked since it changed.', 'Backups\' existing word.')]
    case NotVerified = 'not_verified';
    #[Entry([State::Failed, State::NeedsReview], 'An interrupted full backup left something to fix before new backups start.', 'Backups\' existing word.')]
    case NeedsRecovery = 'needs_recovery';

    #[Entry([], 'A backup, task or check that broke. The reason says what.', 'Interrupted and Didn\'t start merged into it. Nov 12, 2026.')]
    case Failed = 'failed';
    #[Entry([State::Failed, State::NeedsReview], 'The last cleanup of old backups broke. The line under it says what to do. Amber, because no backup is lost.', 'Dec 22, 2026.')]
    case CleanupFailed = 'cleanup_failed';

    /** Backup and task status words that Messages types with no case here (runStatus, taskStatus, S3_COPY). A fact or a
     * reason must not read as one of them either, so Fact::isWord checks this list with the cases. */
    public const TYPED_IN_MESSAGES = ['Verified', 'In S3', 'Deleted', 'Skipped', 'Cancelled', 'Covered', 'Deleting', 'Deletion incomplete',
        'S3 copy missing', 'Old S3 folder', 'S3 copy unchecked', 'Upload failed', 'Damaged', 'S3 copy damaged', 'Not usable', 'Expired', 'Not recognized'];

    public function label(): string
    {
        return match ($this) {
            self::Ok => 'OK', self::NotReadYet => 'Not read yet',
            self::Checking => 'Checking', self::Queued => 'Queued', self::Running => 'Running',
            self::NotSet => 'Not set', self::NeedsReview => 'Needs review', self::NotRunning => 'Not running', self::NoSchedule => 'No backups scheduled', self::OutOfDate => 'Out of date',
            self::NotVerified => 'Not verified', self::NeedsRecovery => 'Needs recovery',
            self::Failed => 'Failed', self::CleanupFailed => 'Cleanup failed',
        };
    }
    public function getLabel(): string { return $this->label(); }
    /** Only staff read Backups pages, so no state differs by reader. */
    public function tone(Reader $reader): Tone
    {
        return match ($this) {
            self::Ok => Tone::Ok,
            self::NotReadYet => Tone::Off,
            self::Checking, self::Queued, self::Running => Tone::Progress,
            self::NotSet, self::NeedsReview, self::NotRunning, self::NoSchedule, self::OutOfDate, self::NotVerified, self::NeedsRecovery, self::CleanupFailed => Tone::Attention,
            self::Failed => Tone::Failed,
        };
    }
}
