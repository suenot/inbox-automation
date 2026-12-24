import asyncio
from dataclasses import replace
import json

import pytest
from aiohttp import FormData
from aiohttp.test_utils import TestClient, TestServer

from fake import NETWORK, Context, message, session_of
from inbox_automation import InboxError, browser
from inbox_automation import service as module
from inbox_automation.cli import main
from inbox_automation.service import Service, application
from inbox_automation.state import State
from inbox_automation.writes import send

TOKEN = "t" * 32
POSTS = "/accounts/demo-1/posts"
BIG = b"v" * 1_500_000   # more than a normal body may have


@pytest.fixture
async def api(tmp_path, monkeypatch):
    monkeypatch.setattr(module, "LOOK_EVERY", 0.01)
    monkeypatch.setattr(module, "RETRY", (0.01, 0.01))
    context = Context({"c1": [message(1, 1000)]})
    State(tmp_path / "state").bind("demo-1", "max", "max-owner", "Max Owner")
    service = Service(NETWORK, State(tmp_path / "state"), session_of(context))
    async with TestClient(TestServer(application(service, TOKEN)), headers={"Authorization": f"Bearer {TOKEN}"}) as client:
        client.context, client.service = context, service
        await until(lambda: service.boxes["demo-1"].status == "ready")
        yield client


async def until(true):
    async with asyncio.timeout(5):
        while not true():
            await asyncio.sleep(0.01)


def form(request="p1", text="hello", files=(), **more):
    body = FormData()
    body.add_field("post", json.dumps({"request_id": request, "text": text, **more}), content_type="application/json")
    for name, content in files:
        body.add_field("media", content, filename=name, content_type="application/octet-stream")
    if not files:
        body._is_multipart = True
    return body


async def add(api, *args, **more):
    answer = await api.post(POSTS, data=form(*args, **more))
    return answer.status, await answer.json()


async def done(api, request="p1"):
    async with asyncio.timeout(5):
        while True:
            post = await (await api.get(f"{POSTS}/{request}")).json()
            if post["status"] not in {"preparing", "submitting"}:
                return post
            await asyncio.sleep(0.01)


def leftovers(api):
    return list(api.service.uploads().iterdir())


async def test_a_service_says_what_it_can_publish(api):
    found = (await (await api.get("/publishing")).json())["publishing"]
    assert found["kinds"][1] == {"id": "photo", "min_files": 1, "max_files": 1, "types": [".jpg", ".png"], "max_bytes": 1000, "needs_text": False}
    assert (found["max_text"], found["audiences"], found["ai_label"], found["daily_posts"]) == (100, ["public", "friends"], False, 2)
    api.service.network = replace(NETWORK, publishing=None)
    assert (await (await api.get("/publishing")).json()) == {"publishing": None}
    assert (await add(api))[0] == 404


async def test_a_video_is_published_once(api):
    status, post = await add(api, files=[("My clip.MP4", BIG)], audience="friends")
    assert status == 202 and post["status"] == "preparing" and post["url"] is None
    post = await done(api)
    assert {k: post[k] for k in ("request_id", "status", "kind", "text", "audience", "url", "error")} == {
        "request_id": "p1", "status": "published", "kind": "video", "text": "hello", "audience": "friends", "url": "https://demo.example/p/1", "error": None}
    assert post["updated_at"].endswith("Z") and "T" in post["updated_at"]
    assert await add(api, files=[("other name.mp4", BIG)], audience="friends") == (200, post)
    assert api.context.posts == [("video", "hello", [BIG], "friends", False)] and leftovers(api) == []
    assert (await (await api.get(POSTS)).json())["posts"] == [post]
    assert (await add(api, files=[("a.mp4", b"another")], audience="friends"))[0] == 409


@pytest.mark.parametrize("change, status, code", [
    ({"text": ""}, 400, "INVALID_TEXT"), ({"text": "x" * 101}, 400, "INVALID_TEXT"), ({"text": 5}, 400, "INVALID_ARGUMENTS"),
    ({"audience": "nobody"}, 400, "INVALID_AUDIENCE"), ({"ai_generated": True}, 400, "INVALID_ARGUMENTS"), ({"request": " "}, 400, "INVALID_REQUEST_ID"),
    ({"files": [("a.exe", b"x")]}, 400, "INVALID_MEDIA"), ({"files": [("a.jpg", b"")]}, 400, "INVALID_MEDIA"),
    ({"files": [("a.jpg", b"x"), ("b.jpg", b"x")]}, 400, "INVALID_MEDIA"), ({"files": [("a.jpg", b"x" * 1001)]}, 413, "TOO_LARGE")])
async def test_what_the_network_does_not_take_is_refused_before_the_page(api, change, status, code):
    found, answer = await add(api, **change)
    assert (found, answer["error"]["code"]) == (status, code)
    assert api.context.posts == [] and leftovers(api) == [] and (await (await api.get(POSTS)).json())["posts"] == []


async def test_other_bodies_are_refused(api):
    assert (await api.post(POSTS, json={"text": "x", "request_id": "p1"})).status == 400
    files_first = FormData()
    files_first.add_field("media", b"x", filename="a.jpg")
    assert (await api.post(POSTS, data=files_first)).status == 400
    assert (await api.post("/accounts/other/posts", data=form())).status == 404


async def test_messages_go_on_while_a_post_waits_and_a_second_post_does_not(api):
    api.context.gate.clear()
    assert (await add(api))[0] == 202
    assert (await add(api))[0] == 202  # the same request again only tells how it goes
    assert (await add(api, "p2"))[1]["error"]["code"] == "PUBLISH_RUNNING"
    assert (await api.post("/accounts/demo-1/login")).status == 409
    assert (await api.get("/accounts/demo-1/conversations")).status == 200
    api.context.gate.set()
    assert (await done(api))["status"] == "published" and len(api.context.posts) == 1


async def test_the_browser_stays_open_until_the_post_is_done(api):
    api.context.gate.clear()
    await add(api)
    box = api.service.boxes["demo-1"]
    box.broken = InboxError("UI_CHANGED", "The mailbox has changed.", 3)
    await until(lambda: box.client is None)
    assert (await add(api, "p2"))[1]["error"]["code"] == "ACCOUNT_NOT_READY"
    api.context.gate.set()
    assert (await done(api))["status"] == "published"
    await until(lambda: box.status == "ready")


@pytest.mark.parametrize("refuse, status, code", [("before", "failed", "UI_CHANGED"), ("no", "failed", "REJECTED"), ("after", "uncertain", "SUBMISSION_UNCERTAIN")])
async def test_only_a_post_that_did_not_leave_may_be_repeated(api, refuse, status, code):
    api.context.refuse = refuse
    await add(api)
    post = await done(api)
    assert (post["status"], post["error"]["code"]) == (status, code) and "private" not in str(post)
    api.context.refuse = None
    await add(api)
    assert (await done(api))["status"] == ("uncertain" if refuse == "after" else "published")
    assert len(api.context.posts) == 1


async def test_the_daily_number_of_posts_and_of_messages_are_apart(api):
    for number in ("p1", "p2"):
        await add(api, number)
        assert (await done(api, number))["status"] == "published"
    assert (await add(api, "p3"))[0] == 429
    state = api.service.state
    assert (state.sent_count("demo-1"), state.sent_count("demo-1", posts=True)) == (0, 2)
    with pytest.raises(InboxError, match="conversations list"):
        await send(NETWORK, state, "demo-1", "m1", "@posts", "hello", api.service.boxes["demo-1"].client)
    with pytest.raises(InboxError) as failure:
        await send(NETWORK, state, "demo-1", "p1", "c1", "hello", api.service.boxes["demo-1"].client)
    assert failure.value.code == "REQUEST_CONFLICT"


async def test_a_stop_before_the_click_publishes_nothing(api):
    api.context.gate.clear()
    await add(api, files=[("a.jpg", b"x")])
    await api.service.close()
    assert (await done(api))["status"] == "failed" and leftovers(api) == [] and api.context.posts == []


async def test_a_dead_process_leaves_an_answer(api):
    state = api.service.state
    for request, submitted in (("early", False), ("late", True)):
        state.start("demo-1", request, "@posts", "f", {"kind": "text", "text": "hi", "audience": "public", "url": None})
        if submitted:
            state.finish("demo-1", request, "submitting")
    found = {p["request_id"]: p for p in (await (await api.get(POSTS)).json())["posts"]}
    assert (found["early"]["status"], found["late"]["status"]) == ("failed", "uncertain") and found["late"]["text"] == "hi"
    state.start("demo-1", "m1", "c1", "f")
    assert (await api.get(POSTS + "/m1")).status == 404 and (await api.get(POSTS + "/none")).status == 404


async def test_the_network_checks_the_files_before_the_journal(api):
    def check(post):
        raise InboxError("INVALID_MEDIA", "The video is too long.")

    api.service.network = replace(NETWORK, publishing=replace(NETWORK.publishing, check=check))
    assert (await add(api, files=[("a.mp4", b"x")]))[1]["error"]["message"] == "The video is too long."
    assert leftovers(api) == [] and api.service.state.posts("demo-1", 5) == []


def test_publish_from_the_command_line(capsys, tmp_path, monkeypatch):
    context, photo = Context({}), tmp_path / "photo.JPG"
    photo.write_bytes(b"x")
    monkeypatch.setattr(browser, "browser_session", session_of(context))
    State(tmp_path / "state").bind("main", "max", "max-owner", "Max Owner")

    def call(*words):
        code = main(NETWORK, ["--state-dir", str(tmp_path / "state"), *words])
        return code, json.loads(capsys.readouterr().out)

    words = ["publish", "--account", "main", "--request-id", "p1", "--text", "hello", "--media", str(photo)]
    assert call(*words, "--dry-run")[1]["status"] == "dry_run" and context.posts == []
    code, post = call(*words)
    assert (code, post["status"], post["kind"], post["url"]) == (0, "published", "photo", "https://demo.example/p/1")
    assert call(*words)[1]["status"] == "published" and len(context.posts) == 1
    assert call("status", "--account", "main", "--request-id", "p1")[1]["url"] == post["url"]
    assert call(*words[:-1], str(tmp_path / "none.jpg"))[1]["error"]["code"] == "INVALID_MEDIA"
