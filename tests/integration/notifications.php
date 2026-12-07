<?php
/** Read the native mailbox in a disposable Livewire test, which bypasses HTTP middleware. */
function takeFixtureNotifications(): array
{
    $mailbox = app(Filament\Notifications\NotificationMailbox::class);
    $mailbox->flush();
    return $mailbox->pull();
}
