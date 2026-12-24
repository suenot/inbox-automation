"""One journaled send: a message is never sent twice for the same request ID."""

import hashlib
import json

from .errors import InboxError
from .network import Network
from .state import State, canonical, request_id


def text_value(text, longest: int) -> str:
    if not isinstance(text, str) or not text.strip():
        raise InboxError("INVALID_TEXT", "Message text must not be empty.")
    if len(text) > longest:
        raise InboxError("INVALID_TEXT", f"Message text is longer than {longest} characters.")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def output(row: dict) -> dict:
    return {"request_id": row["request_id"], "conversation": row["conversation"], "status": row["status"],
            "message": json.loads(row["result"]) if row["result"] else None,
            "error": json.loads(row["error"]) if row["error"] else None}


def unrecorded() -> InboxError:
    return InboxError("SUBMISSION_UNCERTAIN", "The message may have been sent, but the journal could not record it; look at the conversation before another request.", 4)


async def send(network: Network, state: State, account: str, request: str, conversation: str, text: str, client, dry_run=False):
    """Returns (payload, exit code). The caller serializes sends of one account."""
    request_id(request)
    text = text_value(text, network.max_text)
    state.account(account)
    if dry_run:
        await client.send(conversation, text, None)
        return {"request_id": request, "conversation": conversation, "status": "dry_run", "message": None, "error": None}, 0
    # The journal keeps a digest, not the text of a private message.
    fingerprint = hashlib.sha256(canonical([conversation, text]).encode()).hexdigest()
    row = state.get(account, request)
    if row:
        if row["fingerprint"] != fingerprint:
            raise InboxError("REQUEST_CONFLICT", "This request ID was already used for a different message.")
        try:
            row = state.recover(row)
        except Exception:
            raise unrecorded() from None
        if row["status"] in {"sent", "uncertain"}:
            return output(row), 0 if row["status"] == "sent" else 4
    if state.sent_count(account) >= network.daily_budget():
        raise InboxError("DAILY_BUDGET", "The daily send budget of this account is used up.", 3)
    state.start(account, request, conversation, fingerprint)
    submitted = False

    def before_send():
        nonlocal submitted
        state.finish(account, request, "submitting")  # on disk before the one irreversible action
        submitted = True

    async def work():
        try:
            message = await client.send(conversation, text, before_send)
        except BaseException as exc:
            if isinstance(exc, InboxError):
                error = exc
            elif submitted:
                error = InboxError("SUBMISSION_UNCERTAIN", f"{network.title} did not confirm the send; look at the conversation before another request.", 4)
            else:
                error = InboxError("TECHNICAL_FAILURE", "The send failed before anything was sent.", 3)
            state.finish(account, request, "uncertain" if submitted else "failed", error.json())
            if not isinstance(exc, Exception):
                raise
            return output(state.get(account, request)), 4 if submitted else error.exit_code
        state.finish(account, request, "sent", result=message)
        return output(state.get(account, request)), 0

    try:
        return await work()
    except Exception:
        if not submitted:
            raise
        # Only the journal can fail here. Its row still says "submitting", so this request is never sent again.
        raise unrecorded() from None
