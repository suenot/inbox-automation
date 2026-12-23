"""Signing in: a visible window where the owner signs in, or cookies the owner asked to copy."""

import asyncio

from .browser import browser_session
from .errors import InboxError
from .network import Network
from .state import State


async def sign_in(network: Network, state: State, account: str, cookies: list[dict] | None = None, timeout=900, session=browser_session) -> dict:
    """Returns the bound account. The password is typed by a person into the network's own page and is never seen here."""
    known = any(a["account"] == account for a in state.accounts())
    try:
        with state.lock(account):
            async with session(state.profile(account), cookies is not None) as context:
                if cookies is not None:
                    await context.add_cookies(cookies)
                elif not await network.signed_in(context):
                    page = context.pages[0] if context.pages else await context.new_page()
                    await page.goto(network.login_url, wait_until="domcontentloaded")
                    await _wait_for_owner(network, context, timeout)
                client = await network.client(context).open()
            state.bind(account, client.me, client.handle, client.name)
    except BaseException:
        if not known:
            state.forget(account)
        raise
    return state.account(account)


async def _wait_for_owner(network, context, timeout):
    closed = asyncio.Event()
    context.on("close", lambda *_: closed.set())
    try:
        async with asyncio.timeout(timeout):
            while not await network.signed_in(context):
                if closed.is_set() or not context.pages:
                    raise InboxError("LOGIN_CANCELLED", "The sign-in window was closed.")
                await asyncio.sleep(1)
    except TimeoutError:
        raise InboxError("LOGIN_TIMEOUT", "Nobody finished the sign-in in time.") from None
    except InboxError:
        raise
    except Exception:
        raise InboxError("LOGIN_CANCELLED", "The sign-in window was closed.") from None
