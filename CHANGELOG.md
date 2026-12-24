# Changelog

## [Unreleased]

## [0.4.0] - 2026-12-25

### Added

- Posts. A network that sets `Network.publishing` and gives its client `publish` gets `GET /publishing`, `POST` and `GET /accounts/{account}/posts` and the command `publish`, with the same promise as messages: one click per request ID, never repeated after an unknown outcome. Files are uploaded with the request, checked before the page is opened and removed after it.
- `<ID>_AUTOMATION_DAILY_POSTS`: a daily limit of posts, apart from the one of messages.
- `Refused`: a client raises it when the network answers the click with a clear no. The request is then `failed` instead of `uncertain` and may be repeated.

### Changed

- The conversation id `@posts` is reserved for the journal of posts.
- The texts of `SUBMISSION_UNCERTAIN` and `INTERRUPTED` no longer speak of messages alone.

## [0.3.4] - 2026-12-25

### Fixed

- One failed read no longer drops new-message events. The service marked every conversation of a look as seen before it read them, so one failed read dropped the events of that conversation and of all those after it. A conversation now counts as seen only after its events are out; the service opens the mailbox again and repeats the read. If it fails again, only the newest message of that conversation is reported, from the list.

## [0.3.3] - 2026-12-24

### Fixed

- When a message left and the journal could not be written after that (a full disk), `send` ended with exit code 3, which means that nothing was sent. It now says `SUBMISSION_UNCERTAIN` with exit code 4. The same request ID was refused before too, but a caller that trusted the code could have sent the text again under a new one.

## [0.3.2] - 2026-12-24

### Fixed

- More than 20 conversations with news at one look are all reported. The service watches the 20 newest, so on a busy account, or on a network it looks at only every few minutes, the rest went by without an event. When the last conversation of the page has news too, it now asks for 100.

## [0.3.1] - 2026-12-24

### Fixed

- Deleting one of the newest conversations no longer reports an old one as new. The service watches the 20 newest; after a deletion the 21st moved up and looked like a conversation that had just begun. The first look now remembers 100.

## [0.3.0] - 2026-12-24

### Changed

- `accepted_message` needs `known`: the ids the conversation showed right before the click. Without them a message with the same words, sent seconds earlier, could be taken for the new one, and its id would stay in the journal as the result.

### Fixed

- Ctrl+C during `send`: once Send was clicked the exit code is 4, as for every other send with an unknown outcome. Before, it was 3, which means that nothing was sent.

## [0.2.0] - 2026-12-24

### Added

- `accepted_message`: finds a message in its conversation when the network accepted it but did not name it in its answer. A network package no longer has to invent an id for it; a message that does not show up is reported as `uncertain`.

## [0.1.0] - 2026-12-24

### Added

- The core taken out of linkedin-automation 0.1.0: sign-in window, browser profile, send journal, daily limit, local HTTP API and command line. A network package supplies a `Network` and a `Client`.
- A network can say that opening a conversation marks it as read; new messages are then reported from the list alone.
- `GET /health` names the version of the network package and of this core.

### Fixed

- Two messages that share one timestamp are both reported as new.
