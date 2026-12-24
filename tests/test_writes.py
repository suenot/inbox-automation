import asyncio
import sqlite3

import pytest

from fake import NETWORK
from inbox_automation.errors import InboxError
from inbox_automation.state import State
from inbox_automation.writes import send


class Client:
    def __init__(self, fail_before=None, fail_after=None):
        self.calls, self.sent, self.fail_before, self.fail_after = 0, 0, fail_before, fail_after

    async def send(self, conversation, text, before_send):
        self.calls += 1
        if self.fail_before:
            raise self.fail_before
        if before_send is None:
            return None
        before_send()
        self.sent += 1
        if self.fail_after:
            raise self.fail_after
        return {"id": "m1", "text": text}


@pytest.fixture
def state(tmp_path):
    state = State(tmp_path / "state")
    state.bind("main", "member-1", "someone", "Some One")
    return state


async def test_a_repeated_request_returns_the_first_result(state):
    client = Client()
    first = await send(NETWORK, state, "main", "r1", "c1", "hello", client)
    assert first[1] == 0 and first[0]["status"] == "sent" and first[0]["message"]["id"] == "m1"
    assert await send(NETWORK, state, "main", "r1", "c1", "hello", client) == first
    assert client.sent == 1


async def test_same_id_for_another_message_is_refused(state):
    await send(NETWORK, state, "main", "r1", "c1", "hello", Client())
    for conversation, text in (("c1", "other"), ("c2", "hello")):
        with pytest.raises(InboxError) as failure:
            await send(NETWORK, state, "main", "r1", conversation, text, Client())
        assert failure.value.code == "REQUEST_CONFLICT"


async def test_failure_before_the_boundary_may_be_retried(state):
    payload, code = await send(NETWORK, state, "main", "r1", "c1", "hello", Client(fail_before=RuntimeError("private detail")))
    assert (payload["status"], code) == ("failed", 3) and "private" not in str(payload)
    assert (await send(NETWORK, state, "main", "r1", "c1", "hello", Client()))[0]["status"] == "sent"


@pytest.mark.parametrize("error", [RuntimeError("x"), InboxError("SEND_REJECTED", "no", 4)])
async def test_failure_after_the_boundary_is_never_retried(state, error):
    payload, code = await send(NETWORK, state, "main", "r1", "c1", "hello", Client(fail_after=error))
    assert (payload["status"], code) == ("uncertain", 4)
    again = Client()
    assert (await send(NETWORK, state, "main", "r1", "c1", "hello", again))[1] == 4 and again.calls == 0


@pytest.mark.parametrize("client", [Client(), Client(fail_after=RuntimeError("x"))])
async def test_a_journal_that_fails_after_the_boundary_does_not_look_like_nothing_sent(state, monkeypatch, client):
    client.calls = client.sent = 0
    finish = state.finish

    def full(account, request, status, *args, **kwargs):
        if status != "submitting":
            raise sqlite3.OperationalError("database or disk is full")
        finish(account, request, status, *args, **kwargs)

    monkeypatch.setattr(state, "finish", full)
    for _ in range(2):  # the send, and the same request again while the journal still fails
        with pytest.raises(InboxError) as failure:
            await send(NETWORK, state, "main", "r1", "c1", "hello", client)
        assert (failure.value.code, failure.value.exit_code, client.calls) == ("SUBMISSION_UNCERTAIN", 4, 1)
    monkeypatch.undo()
    payload, code = await send(NETWORK, state, "main", "r1", "c1", "hello", client)
    assert (payload["status"], code, client.calls) == ("uncertain", 4, 1)


async def test_cancellation_after_the_boundary_is_recorded(state):
    with pytest.raises(asyncio.CancelledError):
        await send(NETWORK, state, "main", "r1", "c1", "hello", Client(fail_after=asyncio.CancelledError()))
    assert state.get("main", "r1")["status"] == "uncertain"


async def test_a_crash_at_the_boundary_is_uncertain(state):
    import hashlib
    from inbox_automation.state import canonical
    state.start("main", "r1", "c1", hashlib.sha256(canonical(["c1", "hello"]).encode()).hexdigest())
    state.finish("main", "r1", "submitting")
    client = Client()
    payload, code = await send(NETWORK, state, "main", "r1", "c1", "hello", client)
    assert (payload["status"], code, client.calls) == ("uncertain", 4, 0)


async def test_dry_run_and_budget(state, monkeypatch):
    assert (await send(NETWORK, state, "main", "r1", "c1", "hello", Client(), dry_run=True))[0]["status"] == "dry_run"
    assert state.get("main", "r1") is None
    monkeypatch.setenv("DEMO_AUTOMATION_DAILY_SENDS", "1")
    await send(NETWORK, state, "main", "r1", "c1", "hello", Client())
    with pytest.raises(InboxError) as failure:
        await send(NETWORK, state, "main", "r2", "c1", "hello", Client())
    assert failure.value.code == "DAILY_BUDGET"


async def test_journal_keeps_no_text_and_private_modes(state):
    await send(NETWORK, state, "main", "r1", "c1", "very private words", Client(fail_after=RuntimeError()))
    assert b"very private words" not in state.db_path.read_bytes()
    assert state.db_path.stat().st_mode & 0o777 == 0o600 and state.root.stat().st_mode & 0o777 == 0o700


def test_binding_and_lock(state):
    for account, member in (("other", "member-1"), ("main", "member-2")):
        with pytest.raises(InboxError) as failure:
            state.bind(account, member, "h", "n")
        assert failure.value.code == "ACCOUNT_BINDING_CONFLICT"
    with state.lock("main"), pytest.raises(InboxError) as failure:
        with state.lock("main"):
            pass
    assert failure.value.code == "PROFILE_BUSY"
    state.profile("main")
    state.forget("main")
    assert state.accounts() == [] and not (state.root / "accounts" / "main").exists()
