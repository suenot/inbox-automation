import asyncio

import pytest
from aiohttp.test_utils import TestClient, TestServer

from fake import NETWORK, Context, Demo, message, session_of
from inbox_automation import InboxError
from inbox_automation import service as module
from inbox_automation.service import Events, Service, application
from inbox_automation.state import State

TOKEN = "t" * 32
READY = {"account": "demo-1", "name": "Max Owner", "handle": "max-owner", "status": "ready", "error": None}


@pytest.fixture
async def api(tmp_path, monkeypatch):
    monkeypatch.setattr(module, "LOOK_EVERY", 0.01)
    monkeypatch.setattr(module, "RETRY", (0.01, 0.01))
    context = Context({"c1": [message(1, 1000)]})
    service = Service(NETWORK, State(tmp_path / "state"), session_of(context))
    async with TestClient(TestServer(application(service, TOKEN)), headers={"Authorization": f"Bearer {TOKEN}"}) as client:
        client.context, client.service = context, service
        yield client


async def signed(api):
    await api.post("/accounts")
    return await ready(api)


async def ready(api):
    async with asyncio.timeout(5):
        while True:
            accounts = (await (await api.get("/accounts")).json())["accounts"]
            if accounts and accounts[0]["status"] not in {"signing_in", "starting"}:
                return accounts[0]
            await asyncio.sleep(0.01)


async def news(api, count, *messages):
    """Puts messages into the mailbox and returns the texts the service reports."""
    start = await (await api.get("/events")).json()
    assert start["reset"]
    await asyncio.sleep(0.1)
    api.context.mailbox["c1"] += messages
    api.context.changes += 1
    found, cursor = [], start["cursor"]
    async with asyncio.timeout(5):
        while len(found) < count:
            answer = await (await api.get("/events", params={"after": cursor, "wait": 5})).json()
            found, cursor = found + [e["message"]["text"] for e in answer["events"]], answer["cursor"]
    return found


async def test_every_path_needs_the_token(api):
    for path in ("/health", "/accounts", "/events", "/nothing"):
        assert (await api.get(path, headers={"Authorization": "Bearer wrong"})).status == 401


async def test_health_names_both_versions(api):
    health = await (await api.get("/health")).json()
    assert health["status"] == "ok" and health["version"] == "0" and health["core"]


async def test_sign_in_read_and_forget(api):
    added = await api.post("/accounts")
    assert added.status == 202 and (await added.json())["account"] == "demo-1"
    assert await ready(api) == READY
    path = "/accounts/demo-1/conversations"
    assert (await (await api.get(path)).json())["conversations"][0]["id"] == "c1"
    assert len((await (await api.get(path + "/c1/messages?limit=5")).json())["messages"]) == 1
    assert (await api.get(path + "?limit=x")).status == 400
    assert (await api.delete("/accounts/demo-1")).status == 200
    assert (await (await api.get("/accounts")).json())["accounts"] == []
    assert (await api.get(path)).status == 404


async def test_new_messages_are_reported_in_order(api):
    await signed(api)
    assert await news(api, 2, message(2, 2000, "one"), message(3, 3000, "two")) == ["one", "two"]


async def test_messages_of_one_second_are_not_lost(api):
    await signed(api)
    assert await news(api, 2, message(2, 1000, "same"), message(3, 1000, "second")) == ["same", "second"]


async def test_a_network_that_marks_as_read_is_watched_from_the_list(api):
    api.context.reading_marks_read = True
    await signed(api)
    api.service.boxes["demo-1"].client.messages = None  # opening the conversation would fail
    assert await news(api, 1, message(2, 2000, "one"), message(3, 3000, "two")) == ["two"]


async def test_an_old_conversation_that_moves_up_is_not_news(api):
    api.context.mailbox |= {f"old{n}": [message(100 + n, 900 - n, "old")] for n in range(30)}
    await signed(api)
    await asyncio.sleep(0.1)
    for n in range(5):
        del api.context.mailbox[f"old{n}"]
    assert await news(api, 1, message(2, 2000, "new")) == ["new"]


async def test_news_behind_the_watched_page_is_not_lost(api):
    api.context.mailbox |= {f"busy{n}": [message(100 + n, 900 - n, "old")] for n in range(30)}
    await signed(api)
    await asyncio.sleep(0.1)
    for n in range(30):
        api.context.mailbox[f"busy{n}"].append(message(200 + n, 3000 - n, f"new{n}"))
    assert sorted(await news(api, 31, message(2, 4000, "new"))) == sorted(["new", *(f"new{n}" for n in range(30))])


def unreadable(monkeypatch, failures):
    """The next reads of a history fail; returns the conversations that were asked for."""
    asked, read = [], Demo.messages

    async def messages(self, conversation, limit=20, before=None):
        asked.append(conversation)
        if len(asked) <= failures:
            raise InboxError("NETWORK_ERROR", "Demo did not answer.")
        return await read(self, conversation, limit, before)

    monkeypatch.setattr(Demo, "messages", messages)
    return asked


async def test_a_failed_read_loses_no_news(api, monkeypatch):
    api.context.mailbox["c2"] = [message(10, 900)]
    await signed(api)
    await asyncio.sleep(0.1)
    unreadable(monkeypatch, 1)
    api.context.mailbox["c2"] += [message(11, 1900, "first"), message(12, 1950, "second")]
    assert await news(api, 4, message(2, 2000, "one"), message(3, 3000, "two")) == ["first", "second", "one", "two"]


async def test_news_is_taken_from_the_list_when_no_history_can_be_read(api, monkeypatch):
    api.context.mailbox["c2"] = [message(10, 900)]
    await signed(api)
    await asyncio.sleep(0.1)
    asked = unreadable(monkeypatch, 1000)
    api.context.mailbox["c2"] += [message(11, 1900, "first"), message(12, 1950, "second")]
    assert await news(api, 2, message(2, 2000, "one"), message(3, 3000, "two")) == ["second", "two"]
    await asyncio.sleep(0.1)
    assert asked == ["c2", "c2", "c1"]  # opened again once, then nothing is asked twice
    assert (await ready(api))["status"] == "ready"


async def test_an_ended_session_stops_and_says_so(api):
    await signed(api)
    api.context.signed_in = False
    async with asyncio.timeout(5):
        while (await ready(api))["status"] == "ready":
            await asyncio.sleep(0.01)
    assert (await ready(api))["status"] == "signed_out"
    assert (await api.get("/accounts/demo-1/conversations")).status == 409
    api.context.signed_in = True
    assert (await api.post("/accounts/demo-1/login")).status == 202
    assert await ready(api) == READY


async def test_send_validates_and_reports(api):
    await signed(api)
    path = "/accounts/demo-1/conversations/c1/messages"
    assert (await api.post(path, data="x")).status == 400
    assert (await api.post(path, json={"text": " ", "request_id": "r"})).status == 400
    for _ in range(2):
        answer = await api.post(path, json={"text": "hello", "request_id": "r1"})
        assert answer.status == 200 and (await answer.json())["message"]["id"] == "9000.m9"
    assert api.context.sent == ["hello"]


async def test_event_cursor():
    events = Events(size=2)
    start = (await events.after("", 0))["cursor"]
    assert await events.after(start, 0.01) == {"events": [], "cursor": start, "reset": False}
    for number in range(2):
        await events.add({"n": number})
    assert [e["n"] for e in (await events.after(start, 0))["events"]] == [0, 1]
    await events.add({"n": 2})
    assert (await events.after(start, 0))["reset"]  # the oldest event is gone, so say that something was missed
