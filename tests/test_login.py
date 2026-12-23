import asyncio

import pytest

from fake import NETWORK, Context, session_of
from inbox_automation.errors import InboxError
from inbox_automation.login import sign_in
from inbox_automation.state import State


@pytest.fixture
def state(tmp_path):
    return State(tmp_path / "state")


async def test_a_window_waits_for_the_owner(state):
    context = Context({})
    context.signed_in = False
    waiting = asyncio.create_task(sign_in(NETWORK, state, "main", session=session_of(context)))
    await asyncio.sleep(0.05)
    assert context.opened == [NETWORK.login_url] and context.headless is False and not waiting.done()
    context.signed_in = True
    assert (await waiting)["member_id"] == "max"


async def test_copied_cookies_need_no_window(state):
    context = Context({})
    context.signed_in = False
    assert (await sign_in(NETWORK, state, "main", [{"name": "session"}], session=session_of(context)))["handle"] == "max-owner"
    assert context.headless is True and context.opened == []


@pytest.mark.parametrize("closed,timeout,code", [(True, 5, "LOGIN_CANCELLED"), (False, 0.01, "LOGIN_TIMEOUT")])
async def test_an_unfinished_sign_in_leaves_nothing(state, closed, timeout, code):
    context = Context({})
    context.signed_in = False
    if closed:
        goto = context.goto

        async def close(url, **options):
            await goto(url, **options)
            context.pages = []

        context.goto = close
    with pytest.raises(InboxError) as failure:
        await sign_in(NETWORK, state, "main", timeout=timeout, session=session_of(context))
    assert failure.value.code == code
    assert state.accounts() == [] and not (state.root / "accounts" / "main").exists()
