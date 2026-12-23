"""Persistent Camoufox session: one private profile and one saved fingerprint per account."""

from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import sys

from .errors import InboxError


@asynccontextmanager
async def browser_session(profile: Path, headless=True):
    """Camoufox starts the browser build it was released with, and downloads it on the first run."""
    from camoufox.fingerprints import generate_fingerprint
    from camoufox.async_api import AsyncCamoufox

    fingerprint_path = profile.parent / "fingerprint.json"
    if fingerprint_path.exists():
        fingerprint = json.loads(fingerprint_path.read_text(encoding="utf-8"))
    else:
        fingerprint = generate_fingerprint(os="macos" if sys.platform == "darwin" else "linux")
        with fingerprint_path.open("w", encoding="utf-8") as stream:
            fingerprint_path.chmod(0o600)
            json.dump(fingerprint, stream)
    mode = "virtual" if headless and sys.platform.startswith("linux") else headless
    try:
        async with AsyncCamoufox(persistent_context=True, user_data_dir=str(profile), fingerprint=fingerprint,
                                 headless=mode, humanize=1.0, locale="en-US", i_know_what_im_doing=True) as context:
            yield context
    finally:
        for parent, dirs, files in os.walk(profile):
            Path(parent).chmod(0o700)
            for name in files:
                path = Path(parent) / name
                if not path.is_symlink():
                    path.chmod(0o600)


async def one(locator, description):
    count = await locator.count()
    if count != 1:
        raise InboxError("UI_CHANGED", f"Cannot uniquely locate {description}; found {count} controls.", 3)
    return locator
