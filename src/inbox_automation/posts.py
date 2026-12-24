"""The posts of an account: reading an upload, and one journaled publish that never happens twice for the same request ID."""

import hashlib
import json
from pathlib import Path

from .errors import InboxError
from .publishing import Post, Publishing, compose, ending
from .state import POSTS, State, request_id
from .writes import digest, once, repeated

SHOWN_TEXT = 280       # characters of a post the journal keeps, so that the owner recognizes it in a list
PART = 256 * 1024
FIELDS = 64 * 1024     # bytes the JSON part may take
NAMES = {"sent": "published"}
INTERRUPTED = {"code": "INTERRUPTED", "message": "Interrupted before anything was published."}


async def received(publishing: Publishing, reader, folder: Path) -> tuple[str, Post, str]:
    """Reads a multipart body: the part "post" with JSON first, then the files as parts "media". Returns the request ID, the post and its fingerprint."""
    part = await reader.next()
    try:
        if part is None or part.name != "post":
            raise ValueError
        head = b""
        while piece := await part.read_chunk(PART):
            head += piece
            if len(head) > FIELDS:
                raise ValueError
        fields = json.loads(head)
        request = request_id(fields["request_id"])
    except (ValueError, KeyError, TypeError, AttributeError):
        raise InboxError("INVALID_ARGUMENTS", "Send multipart: first the part post, JSON with request_id and text, then the files as parts media.") from None
    media, digests = [], []
    while (part := await reader.next()) is not None:
        name = getattr(part, "filename", None) or ""
        most = publishing.largest(name)
        if getattr(part, "name", None) != "media" or not most or len(media) >= max(k.files[1] for k in publishing.kinds):
            raise InboxError("INVALID_MEDIA", "This file cannot be published here; see what can be published.")
        # The name is the caller's; only its known ending is kept.
        path, seen, size = folder / f"{len(media) + 1}{ending(name)}", hashlib.sha256(), 0
        with path.open("wb") as stream:
            path.chmod(0o600)
            while piece := await part.read_chunk(PART):
                size += len(piece)
                if size > most:
                    raise InboxError("TOO_LARGE", f"The file is larger than {most} bytes.")
                seen.update(piece)
                stream.write(piece)
        media.append(path)
        digests.append(seen.hexdigest())
    post = compose(publishing, fields, media, folder)
    return request, post, mark(post, digests)


def file_digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def mark(post: Post, digests: list[str]) -> str:
    """The fingerprint of a post."""
    return digest([post.kind, post.text, post.audience, post.ai_generated, digests])


def output(row: dict) -> dict:
    details = json.loads(row["result"])
    return {"request_id": row["request_id"], "status": NAMES.get(row["status"], row["status"]), **details,
            "error": json.loads(row["error"]) if row["error"] else None, "updated_at": row["updated_at"].replace(" ", "T") + "Z"}


def settled(state: State, row: dict) -> dict:
    """The row of a post nobody is publishing now. A process that died before the click published nothing."""
    if row["status"] == "preparing":
        state.finish(row["account"], row["request_id"], "failed", INTERRUPTED)
        return state.get(row["account"], row["request_id"])
    return state.recover(row)


def accept(network, state: State, account: str, request: str, post: Post, fingerprint: str) -> dict | None:
    """Opens a request in the journal. Returns its row when there is nothing left to do."""
    row = repeated(state, account, request, fingerprint)
    if row:
        return row
    if state.sent_count(account, posts=True) >= network.daily_posts():
        raise InboxError("DAILY_BUDGET", "The daily number of posts of this account is used up.", 3)
    state.start(account, request, POSTS, fingerprint, {"kind": post.kind, "text": post.text[:SHOWN_TEXT], "audience": post.audience, "url": None})
    return None


async def publish(network, state: State, account: str, request: str, post: Post, client) -> tuple[dict, int]:
    """Publishes an accepted request. Returns its row and the exit code."""
    details = json.loads(state.get(account, request)["result"])

    async def act(before_send):
        return {**details, "url": await client.publish(post, before_send)}

    return await once(network, state, account, request, act)
