"""One journaled act: a message or a post never leaves twice for the same request ID."""

import hashlib
import json

from .errors import InboxError, Refused
from .network import Network
from .state import POSTS, State, canonical, request_id


def text_value(text, longest: int) -> str:
    if not isinstance(text, str) or not text.strip():
        raise InboxError("INVALID_TEXT", "Message text must not be empty.")
    if len(text) > longest:
        raise InboxError("INVALID_TEXT", f"Message text is longer than {longest} characters.")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def digest(value) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def output(row: dict) -> dict:
    return {"request_id": row["request_id"], "conversation": row["conversation"], "status": row["status"],
            "message": json.loads(row["result"]) if row["result"] else None,
            "error": json.loads(row["error"]) if row["error"] else None}


def unrecorded() -> InboxError:
    return InboxError("SUBMISSION_UNCERTAIN", "It may have been sent, but the journal could not record it; look whether it arrived before another request.", 4)


def repeated(state: State, account: str, request: str, fingerprint: str) -> dict | None:
    """The row of a request that has already left. None: it may go on."""
    row = state.get(account, request)
    if not row:
        return None
    if row["fingerprint"] != fingerprint:
        raise InboxError("REQUEST_CONFLICT", "This request ID was already used for something else.")
    try:
        row = state.recover(row)
    except Exception:
        raise unrecorded() from None
    return row if row["status"] in {"sent", "uncertain"} else None


async def once(network: Network, state: State, account: str, request: str, act) -> tuple[dict, int]:
    """Runs act(before_send) for a started request and returns its row and the exit code. The caller serializes the acts of one page."""
    submitted = False

    def before_send():
        nonlocal submitted
        state.finish(account, request, "submitting")  # on disk before the one irreversible action
        submitted = True

    async def work():
        try:
            result = await act(before_send)
        except BaseException as exc:
            if isinstance(exc, InboxError):
                error = exc
            elif submitted:
                error = InboxError("SUBMISSION_UNCERTAIN", f"{network.title} did not confirm it; look whether it arrived before another request.", 4)
            else:
                error = InboxError("TECHNICAL_FAILURE", "It failed before anything was sent.", 3)
            unknown = submitted and not isinstance(exc, Refused)
            state.finish(account, request, "uncertain" if unknown else "failed", error.json())
            if not isinstance(exc, Exception):
                raise
            return state.get(account, request), 4 if unknown else error.exit_code
        state.finish(account, request, "sent", result=result)
        return state.get(account, request), 0

    try:
        return await work()
    except Exception:
        if not submitted:
            raise
        # Only the journal can fail here. Its row still says "submitting", so this request is never sent again.
        raise unrecorded() from None


async def send(network: Network, state: State, account: str, request: str, conversation: str, text: str, client, dry_run=False):
    """Returns (payload, exit code)."""
    request_id(request)
    text = text_value(text, network.max_text)
    state.account(account)
    if dry_run:
        await client.send(conversation, text, None)
        return {"request_id": request, "conversation": conversation, "status": "dry_run", "message": None, "error": None}, 0
    if conversation == POSTS:
        raise InboxError("INVALID_CONVERSATION", "Take the conversation id from the conversations list.")
    fingerprint = digest([conversation, text])  # the journal keeps a digest, not the text of a private message
    row = repeated(state, account, request, fingerprint)
    if row:
        return output(row), 0 if row["status"] == "sent" else 4
    if state.sent_count(account) >= network.daily_budget():
        raise InboxError("DAILY_BUDGET", "The daily send budget of this account is used up.", 3)
    state.start(account, request, conversation, fingerprint)
    row, code = await once(network, state, account, request, lambda before_send: client.send(conversation, text, before_send))
    return output(row), code
