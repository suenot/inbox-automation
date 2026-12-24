"""The long-lived local service: one open mailbox per account behind a loopback HTTP API."""

import asyncio
from collections import deque
from contextlib import asynccontextmanager
import hmac
from importlib.metadata import version
from itertools import takewhile
import os
import secrets
import shutil
import sys

from aiohttp import web

from .browser import browser_session
from .client import MOST, PAGE, message_time, page_size
from .errors import InboxError
from .login import sign_in
from .network import Network
from .posts import accept, output, publish, received, settled
from .state import POSTS, State, account_name, private_dir
from .writes import send

SIGN_IN_AGAIN = {"SIGNED_OUT", "CHALLENGE"}
LOOK_EVERY = 3        # seconds between looks at the open page; no request to the network
ASK_AT_LEAST = 600    # seconds between checks when the page shows no change
RETRY = (60, 1800)    # seconds before a failed mailbox is opened again, first and longest
STATUS = {"UNAUTHORIZED": 401, "UNKNOWN_ACCOUNT": 404, "CONVERSATION_NOT_FOUND": 404, "ACCOUNT_NOT_READY": 409, "PROFILE_BUSY": 409,
          "REQUEST_CONFLICT": 409, "LOGIN_RUNNING": 409, "PUBLISH_RUNNING": 409, "REQUEST_NOT_FOUND": 404, "NOT_SUPPORTED": 404, "TOO_LARGE": 413,
          "DAILY_BUDGET": 429, "RATE_LIMITED": 429}


class Events:
    """The last events in memory. A cursor from another run of the service is answered with reset: true."""

    def __init__(self, size=500):
        self.run, self.last, self.items, self.changed = secrets.token_hex(4), 0, deque(maxlen=size), asyncio.Condition()

    async def add(self, event: dict):
        async with self.changed:
            self.last += 1
            self.items.append((self.last, event))
            self.changed.notify_all()

    async def after(self, cursor: str, wait: float) -> dict:
        run, _, number = (cursor or "").partition("-")
        first = self.items[0][0] if self.items else self.last + 1
        if run != self.run or not number.isdigit() or not first - 1 <= int(number) <= self.last:
            return {"events": [], "cursor": f"{self.run}-{self.last}", "reset": True}
        seen = int(number)
        async with self.changed:
            try:
                await asyncio.wait_for(self.changed.wait_for(lambda: self.last > seen), wait)
            except TimeoutError:
                pass
            return {"events": [e for n, e in self.items if n > seen], "cursor": f"{self.run}-{self.last}", "reset": False}


class Mailbox:
    def __init__(self, network: Network, state: State, account: str, events: Events, session=browser_session):
        self.network, self.state, self.account, self.events, self.session = network, state, account, events, session
        self.status, self.error, self.client, self.task = "starting", None, None, None
        self.lock, self.broken, self.newest, self.unreadable = asyncio.Lock(), None, None, False
        self.publishing = asyncio.Lock()

    def start(self):
        self.task = asyncio.create_task(self._run())

    async def stop(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None

    @asynccontextmanager
    async def use(self):
        """The page does one thing at a time."""
        if self.client is None:
            raise InboxError("ACCOUNT_NOT_READY", f"This account is not connected to {self.network.title} now.", 3)
        async with self.lock:
            try:
                yield self.client
            except InboxError as error:
                if error.code in SIGN_IN_AGAIN:
                    self.broken = error
                raise

    @asynccontextmanager
    async def publisher(self):
        """A post has a page of its own, so the messages go on meanwhile. The browser stays open until it is done."""
        async with self.publishing:
            if self.client is None:
                raise InboxError("ACCOUNT_NOT_READY", f"This account is not connected to {self.network.title} now.", 3)
            yield self.client

    async def _run(self):
        pause = RETRY[0]
        while True:
            try:
                with self.state.lock(self.account):
                    async with self.session(self.state.profile(self.account)) as context:
                        client = await self.network.client(context).open()
                        self.state.bind(self.account, client.me, client.handle, client.name)
                        self.client, self.status, self.error, self.broken, pause = client, "ready", None, None, RETRY[0]
                        try:
                            await self._watch()
                        finally:
                            self.client, self.status = None, "starting"
                            async with self.publishing:
                                pass  # a post is halfway: closing the browser now would leave it uncertain
            except InboxError as error:
                self.error = error.json()
                self.status = "signed_out" if error.code in SIGN_IN_AGAIN else "error"
            except Exception as error:
                print(f"{self.account}: {type(error).__name__}", file=sys.stderr)
                self.error, self.status = {"code": "BROWSER_FAILED", "message": "The browser stopped; it will be opened again."}, "error"
            finally:
                self.client = None
            if self.status == "signed_out":
                return  # only the owner can continue; repeating would look like an attack
            await asyncio.sleep(pause)
            pause = min(pause * 2, RETRY[1])

    async def _watch(self):
        shown, asked, clock = None, 0.0, asyncio.get_running_loop().time
        while True:
            if self.broken:
                raise self.broken
            async with self.use() as client:
                now = await client.shown()
                if now != shown or clock() - asked > ASK_AT_LEAST:
                    await self._collect(client)
                    shown, asked = now, clock()
            await asyncio.sleep(LOOK_EVERY)

    async def _collect(self, client):
        # The start remembers more than it watches: when one of the newest is deleted, an old one moves up into the page, and that is not news.
        conversations = await client.conversations(MOST if self.newest is None else PAGE)
        known = self.newest
        if known is not None and len(conversations) == PAGE and news_in(conversations[-1], known):
            conversations = await client.conversations(MOST)  # news to the end of the page: more may stand behind it
        if known is None:
            self.newest = {c["id"]: c["last_message"] for c in conversations}
            return  # the first look is the starting point, not news
        for item in reversed(conversations):
            if news_in(item, known):
                for message in reversed(await self._news(client, item, known.get(item["id"]))):
                    await self.events.add({"account": self.account, "conversation": item["id"], "message": message})
            known[item["id"]] = item["last_message"]  # only now: what a failed read leaves behind is still news at the next look

    async def _news(self, client, item: dict, before: dict | None) -> list[dict]:
        """The messages after the known one, newest first."""
        last = item["last_message"]
        if not before or getattr(client, "reading_marks_read", False):
            return [last]
        try:
            history = await client.messages(item["id"], PAGE)
        except Exception as error:
            if not self.unreadable or getattr(error, "code", None) in SIGN_IN_AGAIN:
                self.unreadable = True
                raise  # the mailbox is opened again and the read repeated
            return [last]  # it failed again; the list still names the newest message
        self.unreadable = False
        # Some networks give whole seconds, so two messages can share a time; the known id marks the end.
        return list(takewhile(lambda m: m["id"] != before["id"] and message_time(m) >= message_time(before), history)) or [last]


def news_in(item: dict, known: dict) -> bool:
    """False when nothing is new, or when the newest message was deleted."""
    last, before = item["last_message"], known.get(item["id"])
    return last is not None and not (before and (last["id"] == before["id"] or message_time(last) < message_time(before)))


class Service:
    def __init__(self, network: Network, state: State, session=browser_session):
        self.network, self.state, self.session = network, state, session
        self.events, self.boxes, self.logins, self.failed = Events(), {}, {}, {}
        self.jobs = {}   # account -> (request ID, fingerprint, task) of the post being published

    def open(self, account: str):
        self.boxes[account] = Mailbox(self.network, self.state, account, self.events, self.session)
        self.boxes[account].start()

    async def close(self):
        await asyncio.gather(*(self._interrupt(a) for a in list(self.jobs)))
        for task in self.logins.values():
            task.cancel()
        await asyncio.gather(*self.logins.values(), *(b.stop() for b in self.boxes.values()), return_exceptions=True)

    def box(self, account: str) -> Mailbox:
        self.state.account(account)
        if account not in self.boxes:
            raise InboxError("ACCOUNT_NOT_READY", f"This account is not connected to {self.network.title} now.", 3)
        return self.boxes[account]

    def accounts(self) -> list[dict]:
        found = {a["account"]: {"account": a["account"], "name": a["name"], "handle": a["handle"], "status": "starting", "error": None}
                 for a in self.state.accounts()}
        for account, box in self.boxes.items():
            if account in found:
                found[account].update(status=box.status, error=box.error)
        for account, error in self.failed.items():
            found.setdefault(account, {"account": account, "name": "", "handle": "", "status": "error"})["error"] = error
        for account in self.logins:
            found.setdefault(account, {"account": account, "name": "", "handle": ""}).update(status="signing_in", error=None)
        return list(found.values())

    def new_account(self) -> str:
        taken, number = {a["account"] for a in self.state.accounts()} | self.logins.keys(), 1
        while f"{self.network.id}-{number}" in taken:
            number += 1
        return f"{self.network.id}-{number}"

    def uploads(self):
        return private_dir(self.state.root / "uploads")

    async def publish(self, account: str, reader) -> dict:
        """Takes a post and publishes it in the background; post() tells how it went."""
        if self.network.publishing is None:
            raise InboxError("NOT_SUPPORTED", f"Posts on {self.network.title} are not supported.")
        if self.box(account).client is None:
            raise InboxError("ACCOUNT_NOT_READY", f"This account is not connected to {self.network.title} now.", 3)
        folder = private_dir(self.uploads() / secrets.token_hex(8))
        try:
            request, post, fingerprint = await received(self.network.publishing, reader, folder)
            if self.network.publishing.check:
                await asyncio.to_thread(self.network.publishing.check, post)
            # From here to the new task nothing waits, so two posts cannot start together.
            running = self.jobs.get(account)
            if running and running[:2] != (request, fingerprint):
                raise InboxError("PUBLISH_RUNNING", "Another post of this account is being published.", 3)
            if not running and accept(self.network, self.state, account, request, post, fingerprint) is None:
                self.jobs[account] = request, fingerprint, asyncio.create_task(self._publish(account, request, post))
                folder = None  # the task removes it
        finally:
            if folder:
                shutil.rmtree(folder, ignore_errors=True)
        return self.post(account, request)

    async def _publish(self, account: str, request: str, post):
        try:
            async with self.box(account).publisher() as client:
                await publish(self.network, self.state, account, request, post, client)
        except InboxError as error:
            row = self.state.get(account, request)
            if row["status"] == "preparing":
                self.state.finish(account, request, "failed", error.json())
        except Exception as error:
            print(f"{account}: {type(error).__name__}", file=sys.stderr)  # the journal failed; settled() reads what it still says
        finally:
            shutil.rmtree(post.folder, ignore_errors=True)
            self.jobs.pop(account, None)

    async def _interrupt(self, account: str):
        if account in self.jobs:
            task = self.jobs[account][-1]
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self.jobs.pop(account, None)  # a task cancelled before its first step could not

    def _settled(self, row: dict) -> dict:
        running = self.jobs.get(row["account"])
        return output(row if running and running[0] == row["request_id"] else settled(self.state, row))

    def post(self, account: str, request: str) -> dict:
        self.state.account(account)
        row = self.state.get(account, request)
        if row is None or row["conversation"] != POSTS:
            raise InboxError("REQUEST_NOT_FOUND", "There is no such post.")
        return self._settled(row)

    def posts(self, account: str, limit: int) -> list[dict]:
        self.state.account(account)
        return [self._settled(row) for row in self.state.posts(account, page_size(limit))]

    def login(self, account: str):
        account_name(account)
        if account in self.jobs:
            raise InboxError("PUBLISH_RUNNING", "A post of this account is being published.", 3)
        if self.logins:
            raise InboxError("LOGIN_RUNNING", "A sign-in window is already open.", 3)
        self.failed.clear()
        self.logins[account] = asyncio.create_task(self._login(account))

    async def _login(self, account: str):
        try:
            box = self.boxes.pop(account, None)
            if box:
                await box.stop()
            await sign_in(self.network, self.state, account, session=self.session)
        except InboxError as error:
            self.failed[account] = error.json()
        except Exception as error:
            print(f"{account}: {type(error).__name__}", file=sys.stderr)
            self.failed[account] = {"code": "BROWSER_FAILED", "message": "The sign-in window failed."}
        finally:
            self.logins.pop(account, None)
        if any(a["account"] == account for a in self.state.accounts()):
            self.open(account)

    async def forget(self, account: str):
        account_name(account)
        login = self.logins.get(account)
        if login:
            login.cancel()
            await asyncio.gather(login, return_exceptions=True)
        await self._interrupt(account)
        self.failed.pop(account, None)
        box = self.boxes.pop(account, None)
        if box:
            await box.stop()
        self.state.forget(account)


def application(service: Service, token: str) -> web.Application:
    routes = web.RouteTableDef()

    @web.middleware
    async def guard(request, handler):
        try:
            if not hmac.compare_digest(request.headers.get("Authorization", "").encode(), f"Bearer {token}".encode()):
                raise InboxError("UNAUTHORIZED", "Wrong or missing token.")
            return await handler(request)
        except InboxError as error:
            return web.json_response({"error": error.json()}, status=STATUS.get(error.code, 502 if error.exit_code >= 3 else 400))
        except web.HTTPException as error:
            return web.json_response({"error": {"code": "HTTP", "message": error.reason}}, status=error.status)
        except Exception as error:
            print(f"{request.method} {request.match_info.route.resource}: {type(error).__name__}", file=sys.stderr)
            return web.json_response({"error": {"code": "BROWSER_FAILED", "message": "The browser did not finish this."}}, status=502)

    def number(request, name, default):
        value = request.query.get(name, str(default))
        if not value.isdigit():
            raise InboxError("INVALID_ARGUMENTS", f"{name} must be a number.")
        return int(value)

    @routes.get("/health")
    async def health(_):
        return web.json_response({"status": "ok", "version": service.network.version, "core": version("inbox-automation")})

    @routes.get("/accounts")
    async def accounts(_):
        return web.json_response({"accounts": service.accounts()})

    @routes.post("/accounts")
    async def add(_):
        account = service.new_account()
        service.login(account)
        return web.json_response({"account": account, "status": "signing_in"}, status=202)

    @routes.post("/accounts/{account}/login")
    async def again(request):
        account = request.match_info["account"]
        service.state.account(account)
        service.login(account)
        return web.json_response({"account": account, "status": "signing_in"}, status=202)

    @routes.delete("/accounts/{account}")
    async def forget(request):
        await service.forget(request.match_info["account"])
        return web.json_response({"status": "ok"})

    @routes.get("/accounts/{account}/conversations")
    async def conversations(request):
        async with service.box(request.match_info["account"]).use() as client:
            return web.json_response({"conversations": await client.conversations(number(request, "limit", PAGE))})

    @routes.get("/accounts/{account}/conversations/{conversation}/messages")
    async def messages(request):
        async with service.box(request.match_info["account"]).use() as client:
            found = await client.messages(request.match_info["conversation"], number(request, "limit", PAGE), request.query.get("before"))
        return web.json_response({"messages": found})

    @routes.post("/accounts/{account}/conversations/{conversation}/messages")
    async def write(request):
        try:
            body = await request.json()
            text, key = body["text"], body["request_id"]
            if not isinstance(key, str):
                raise TypeError
        except (ValueError, KeyError, TypeError):
            raise InboxError("INVALID_ARGUMENTS", "Send JSON with text and request_id.") from None
        account = request.match_info["account"]

        async def work():
            async with service.box(account).use() as client:
                return await send(service.network, service.state, account, key, request.match_info["conversation"], text, client)

        # A caller that hangs up must not interrupt a send halfway.
        payload, code = await asyncio.shield(asyncio.ensure_future(work()))
        return web.json_response(payload, status=200 if code == 0 else 502)

    @routes.get("/publishing")
    async def publishing(_):
        found = service.network.publishing
        return web.json_response({"publishing": {**found.json(), "daily_posts": service.network.daily_posts()} if found else None})

    @routes.post("/accounts/{account}/posts")
    async def add_post(request):
        if not request.content_type.startswith("multipart/"):
            raise InboxError("INVALID_ARGUMENTS", "Send the post as multipart/form-data.")
        post = await service.publish(request.match_info["account"], await request.multipart())
        return web.json_response(post, status=202 if post["status"] in {"preparing", "submitting"} else 200)

    @routes.get("/accounts/{account}/posts")
    async def posts(request):
        return web.json_response({"posts": service.posts(request.match_info["account"], number(request, "limit", PAGE))})

    @routes.get("/accounts/{account}/posts/{request_id}")
    async def one_post(request):
        return web.json_response(service.post(request.match_info["account"], request.match_info["request_id"]))

    @routes.get("/events")
    async def events(request):
        return web.json_response(await service.events.after(request.query.get("after", ""), min(number(request, "wait", 25), 55)))

    app = web.Application(middlewares=[guard], client_max_size=64 * 1024)
    app.add_routes(routes)

    async def start(_):
        shutil.rmtree(service.uploads(), ignore_errors=True)  # of a service that was killed
        for account in service.state.accounts():
            service.open(account["account"])

    async def stop(_):
        await service.close()

    app.on_startup.append(start)
    app.on_shutdown.append(stop)
    return app


def serve(network: Network, state: State, port: int):
    token = os.environ.get(network.setting("TOKEN"), "")
    if len(token) < 24:
        raise InboxError("TOKEN_REQUIRED", f"Set {network.setting('TOKEN')} to a secret of at least 24 characters.")
    web.run_app(application(Service(network, state), token), host="127.0.0.1", port=port, access_log=None, print=None)
