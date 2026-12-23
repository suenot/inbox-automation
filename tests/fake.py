"""An invented network whose mailbox is a dictionary: conversation id -> messages, oldest first."""

from contextlib import asynccontextmanager

from inbox_automation import Client, InboxError, Network, before_time, page_size


def message(number, at, text="hi", outgoing=False):
    return {"id": f"{at}.m{number}", "sender": {"id": "ann", "handle": "ann-lee", "name": "Ann Lee"}, "outgoing": outgoing, "text": text, "subject": None,
            "created_at": None, "edited": False, "deleted": False, "attachments": []}


class Context:
    def __init__(self, mailbox):
        self.mailbox, self.signed_in, self.opened, self.sent, self.changes = mailbox, True, [], [], 0
        self.reading_marks_read = False
        self.pages = [self]

    def on(self, *_):
        pass

    async def goto(self, url, **_):
        self.opened.append(url)

    async def add_cookies(self, cookies):
        self.signed_in = bool(cookies)


class Demo(Client):
    def __init__(self, context):
        self.context, self.reading_marks_read = context, context.reading_marks_read

    async def open(self):
        self.me, self.handle, self.name = "max", "max-owner", "Max Owner"
        await self.shown()
        return self

    async def shown(self):
        if not self.context.signed_in:
            raise InboxError("SIGNED_OUT", "Demo ended this session; run login again.")
        return str(self.context.changes)

    async def conversations(self, limit=20):
        return [{"id": name, "title": "Ann Lee", "last_message": found[-1] if found else None}
                for name, found in self.context.mailbox.items()][:page_size(limit)]

    async def messages(self, conversation, limit=20, before=None):
        end = before_time(before)
        found = [m for m in self.context.mailbox[conversation] if int(m["id"].split(".")[0]) < end]
        return found[::-1][:page_size(limit)]

    async def send(self, conversation, text, before_send):
        if before_send is None:
            return None
        before_send()
        self.context.sent.append(text)
        return message(9, 9000, text, True)


async def signed_in(context):
    return context.signed_in


NETWORK = Network(id="demo", title="Demo", login_url="https://demo.example/login", signed_in=signed_in, client=Demo, port=8799)


def session_of(context):
    @asynccontextmanager
    async def session(profile, headless=True):
        context.headless = headless
        yield context

    return session
