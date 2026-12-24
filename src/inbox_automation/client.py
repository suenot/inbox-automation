"""The contract between the core and a network's page.

A conversation is {id, title, group, participants, unread, can_reply, folder, updated_at, last_message}.
A message is {id, sender {id, handle, name}, outgoing, text, subject, created_at, edited, deleted, attachments [{kind, name}]}.
A message id is "<milliseconds>.<the network's id>": the time orders messages and serves as the cursor of older pages.
A network that does not say when a message was written puts there a number that keeps the order and never changes; created_at tells the time as well as it is known.
A message the client has just sent always has its time there: a send is confirmed by it.
"""

import asyncio
from collections.abc import Callable
import time
from typing import Protocol, Self

from .errors import InboxError
from .publishing import Post

PAGE = 20
MOST = 100
CLOCKS_APART = 10_000  # milliseconds this computer's clock may be ahead of the network's
LOOK_AGAIN = 2          # seconds between two looks for a sent message


class Client(Protocol):
    me: str       # the network's lasting id of the signed-in account
    handle: str
    name: str
    # True when opening a conversation marks it as read. The service then reports new messages from the list alone.
    reading_marks_read: bool = False

    async def open(self) -> Self:
        """Open the mailbox and learn who is signed in. Raises SIGNED_OUT or CHALLENGE when only the owner can go on."""

    async def shown(self) -> str:
        """What the page shows now, without a request to the network. A change means "look again"."""

    async def conversations(self, limit: int = PAGE) -> list[dict]:
        """Latest first."""

    async def messages(self, conversation: str, limit: int = PAGE, before: str | None = None) -> list[dict]:
        """Newest first."""

    async def send(self, conversation: str, text: str, before_send: Callable[[], None] | None) -> dict | None:
        """Call before_send right before the one irreversible click. Without it, check everything but the click."""

    async def publish(self, post: Post, before_send: Callable[[], None] | None) -> str | None:
        """Only for a network with publishing. Works like send, in a page of its own that it closes, while the other methods go on in theirs.

        Returns the address of the post, or None when the network took it without telling the address."""


def page_size(limit) -> int:
    if not isinstance(limit, int) or not 1 <= limit <= MOST:
        raise InboxError("INVALID_ARGUMENTS", f"Limit must be 1-{MOST}.")
    return limit


def message_time(message: dict | None) -> int:
    return int(message["id"].split(".", 1)[0]) if message else 0


def before_time(value: str | None) -> int:
    """The time a page of older messages ends at; without a cursor, a moment after now."""
    if not value:
        return int(time.time() * 1000) + 60_000
    stamp = value.split(".", 1)[0]
    if not stamp.isdigit() or len(stamp) > 15:
        raise InboxError("INVALID_ARGUMENTS", "before must be a message id.")
    return int(stamp)


async def accepted_message(client: Client, conversation: str, text: str, clicked_at: int, known: set[str], within: float = 20) -> dict:
    """The message a network took without naming it in its answer, as the conversation shows it.

    clicked_at is in milliseconds. known holds the ids the conversation showed right before the click, so an earlier message with the same words is never taken for this one.
    Only for a send the network has answered without refusing it. Nothing here proves that it was not sent, so every failure is an uncertain one."""
    deadline = time.monotonic() + within
    while True:
        try:
            for item in await client.messages(conversation):
                if item["outgoing"] and item["id"] not in known and message_time(item) >= clicked_at - CLOCKS_APART and item["text"].split() == text.split():
                    return {"id": item["id"], "created_at": item["created_at"]}
        except Exception:
            pass  # the next look may work
        if time.monotonic() >= deadline:
            raise InboxError("SUBMISSION_UNCERTAIN", "The network answered the send, but the conversation does not show the message yet; look there before another request.", 4)
        await asyncio.sleep(LOOK_AGAIN)
