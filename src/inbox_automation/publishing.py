"""What a network takes as a post, and the post itself."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePath

from .errors import InboxError


@dataclass(frozen=True)
class Kind:
    """One sort of post, told apart by its files."""
    id: str                          # "text", "photo", "carousel" or "video"
    files: tuple[int, int] = (0, 0)  # fewest and most
    types: tuple[str, ...] = ()      # endings of file names, for example (".mp4", ".mov")
    max_bytes: int = 0               # of one file
    needs_text: bool = False

    def json(self):
        return {"id": self.id, "min_files": self.files[0], "max_files": self.files[1], "types": list(self.types),
                "max_bytes": self.max_bytes, "needs_text": self.needs_text}


@dataclass(frozen=True)
class Post:
    kind: str
    text: str
    media: tuple[Path, ...]
    audience: str
    ai_generated: bool
    folder: Path   # private, removed after the publish; the client may keep its own files there


@dataclass(frozen=True)
class Publishing:
    """What a network takes. Its client has the method publish."""
    kinds: tuple[Kind, ...]
    max_text: int
    audiences: tuple[str, ...] = ("public",)       # of "public", "friends", "private"; the first is the default
    ai_label: bool = False                         # can mark a post as made with AI
    daily_posts: int = 5
    check: Callable[[Post], None] | None = None    # what else must hold before the page is opened; may block

    def json(self):
        return {"kinds": [k.json() for k in self.kinds], "max_text": self.max_text, "audiences": list(self.audiences), "ai_label": self.ai_label}

    def kind(self, media) -> Kind:
        endings = [ending(m) for m in media]
        for kind in self.kinds:
            if kind.files[0] <= len(endings) <= kind.files[1] and all(e in kind.types for e in endings):
                return kind
        raise InboxError("INVALID_MEDIA", "These files do not make a post here; see what can be published.")

    def largest(self, name: str) -> int:
        """The most bytes a file of this type may have in any kind."""
        return max((k.max_bytes for k in self.kinds if ending(name) in k.types), default=0)


def ending(name) -> str:
    return PurePath(name).suffix.lower()


def compose(publishing: Publishing, fields: dict, media: list[Path], folder: Path) -> Post:
    text, audience, made = fields.get("text", ""), fields.get("audience") or publishing.audiences[0], fields.get("ai_generated", False)
    if not isinstance(text, str) or not isinstance(made, bool):
        raise InboxError("INVALID_ARGUMENTS", "text must be a string and ai_generated a boolean.")
    if audience not in publishing.audiences:
        raise InboxError("INVALID_AUDIENCE", f"Audience must be one of: {', '.join(publishing.audiences)}.")
    if made and not publishing.ai_label:
        raise InboxError("INVALID_ARGUMENTS", "This network has no label for posts made with AI.")
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(text) > publishing.max_text:
        raise InboxError("INVALID_TEXT", f"Text is longer than {publishing.max_text} characters.")
    kind = publishing.kind(media)
    if kind.needs_text and not text:
        raise InboxError("INVALID_TEXT", "This post needs a text.")
    post = Post(kind.id, text, tuple(media), audience, made, folder)
    for path in media:
        if not 0 < path.stat().st_size <= kind.max_bytes:
            raise InboxError("INVALID_MEDIA", f"A file must have 1-{kind.max_bytes} bytes.")
    return post
