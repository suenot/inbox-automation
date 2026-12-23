"""What a network package tells the core about its network."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
import os
from pathlib import Path


@dataclass(frozen=True)
class Network:
    id: str                # "x"; names the command, the settings, the state directory and new accounts
    title: str             # "X", as people read it
    login_url: str         # opened in the sign-in window
    signed_in: Callable[..., Awaitable[bool]]   # context -> is the owner done in the sign-in window
    client: Callable       # context -> Client
    port: int              # default port of serve
    daily_sends: int = 40
    max_text: int = 8000
    chrome_cookies: Callable[[str], list[dict]] | None = None   # Chrome profile name -> cookies; adds --chrome-profile

    @property
    def package(self) -> str:
        return f"{self.id}-automation"

    @property
    def version(self) -> str:
        try:
            return version(self.package)
        except PackageNotFoundError:
            return "0"

    def setting(self, name: str) -> str:
        return f"{self.id.upper()}_AUTOMATION_{name}"

    def state_root(self) -> Path:
        root = os.environ.get(self.setting("STATE_DIR")) or f"~/.local/state/{self.package}"
        return Path(root).expanduser().absolute()

    def daily_budget(self) -> int:
        try:
            return max(0, int(os.environ.get(self.setting("DAILY_SENDS"), self.daily_sends)))
        except ValueError:
            return self.daily_sends
