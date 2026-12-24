# Changelog

## [Unreleased]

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
