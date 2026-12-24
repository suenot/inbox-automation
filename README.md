# inbox-automation

The shared core of the message services in the `*-automation` family: [linkedin-automation](https://github.com/suenot/linkedin-automation) and its siblings for other social networks.
It is a library. To read and send messages or to publish posts, install the package of your network.

A network package describes its network and drives its page. This core does the rest:

- a sign-in window and one private browser profile per account ([Camoufox](https://github.com/daijro/camoufox); on Linux also install the system package `xvfb`, because a browser without a window runs on a virtual display there);
- a journal, so a message or a post never leaves twice for the same request ID, and a daily limit for each;
- `serve`: one HTTP API on 127.0.0.1, the same for every network, with new messages as events;
- the command line, with one line of JSON per command and fixed exit codes.

## Add a network

```toml
dependencies = ["inbox-automation @ git+https://github.com/suenot/inbox-automation@v0.4.0"]

[project.scripts]
demo-automation = "demo_automation.inbox:main"
```

```python
from functools import partial
from inbox_automation import Client, Network
from inbox_automation.cli import main as run


class Demo(Client):
    """Drives the page: open, shown, conversations, messages, send."""


async def signed_in(context):
    return any(c["name"] == "session" for c in await context.cookies("https://demo.example"))


NETWORK = Network(id="demo", title="Demo", login_url="https://demo.example/login", signed_in=signed_in, client=Demo, port=8799)
main = partial(run, NETWORK)
```

[`client.py`](src/inbox_automation/client.py) holds the contract of `Client` and the shape of a conversation and a message. [`tests/fake.py`](tests/fake.py) is a complete invented network.

Rules the core relies on:

- A message id is `<milliseconds>.<the network's id>`. The time orders messages and is the cursor of older pages.
- `send` calls `before_send()` right before the one irreversible click. A failure before it may be retried.
- When the network answers that click with a clear no, raise `Refused`: the request is `failed` and may be repeated. Any other failure after the click leaves it `uncertain`.
- `send` without `before_send` checks everything except the click.
- `send` returns the id and time the network gave the message, never invented ones. When the network accepts a message without naming it, `accepted_message` finds it in the conversation; the client passes the ids it read right before the click, so an earlier message with the same words is not mistaken for the new one. If the message does not show up there, the request is `uncertain`.
- `signed_in` is asked once a second while the window is open. It may also lead the owner through a second step, for example a chat PIN.
- Set `reading_marks_read = True` when opening a conversation marks it as read. New messages are then reported from the conversation list alone, so watching does not change the mailbox.
- Raise `SIGNED_OUT` or `CHALLENGE` when only the owner can continue. The service stops that account until the next sign-in.

### Posts

A network that can publish says what it takes, and its client gets the method `publish`:

```python
from inbox_automation import Kind, Publishing

PUBLISHING = Publishing(
    kinds=(Kind("text", needs_text=True), Kind("video", files=(1, 1), types=(".mp4",), max_bytes=512 * 1024**2)),
    max_text=280,
    check=probe,  # optional: what else must hold before the page is opened, for example the length of the video
)
NETWORK = Network(..., publishing=PUBLISHING)
```

- The files decide the kind of a post; the caller never names it.
- `publish(post, before_send)` works on a page of its own and closes it, because the service reads messages in the same browser meanwhile. It returns the address of the post, or `None` when the network shows none.
- `before_send()` comes right before the one click that publishes, as for `send`; without it everything except the click is checked.
- `post.folder` holds the files and is removed after the publish. The client may keep its own files there.

## Settings

For a network with the id `demo`:

| Variable | Default | |
|---|---|---|
| `DEMO_AUTOMATION_STATE_DIR` | `~/.local/state/demo-automation` | Browser profiles and the send journal, readable only by you |
| `DEMO_AUTOMATION_DAILY_SENDS` | `40` | Messages an account may send in 24 hours |
| `DEMO_AUTOMATION_DAILY_POSTS` | `5`, or what the network sets | Posts an account may publish in 24 hours |
| `DEMO_AUTOMATION_TOKEN` | | Secret for `serve`, at least 24 characters |

## HTTP API

Every request needs `Authorization: Bearer <token>`.

| Request | Answer |
|---|---|
| `GET /health` | `{status, version, core}` |
| `GET /accounts` | `{accounts: [{account, name, handle, status, error}]}`; status is `signing_in`, `starting`, `ready`, `signed_out` or `error` |
| `POST /accounts` | Opens a sign-in window for a new account: `202 {account, status}` |
| `POST /accounts/{account}/login` | Opens a sign-in window for an account that was signed out |
| `DELETE /accounts/{account}` | Deletes the session from this computer |
| `GET /accounts/{account}/conversations?limit=20` | `{conversations: [...]}`, latest first |
| `GET /accounts/{account}/conversations/{id}/messages?limit=20&before=MESSAGE_ID` | `{messages: [...]}`, newest first |
| `POST /accounts/{account}/conversations/{id}/messages` | Body `{text, request_id}`; answers `{status, message, error}` |
| `GET /events?after=CURSOR&wait=25` | Waits for new messages: `{events: [{account, conversation, message}], cursor, reset}`. `reset: true` means events may have been missed, so read the conversations again |
| `GET /publishing` | `{publishing: {kinds: [{id, min_files, max_files, types, max_bytes, needs_text}], max_text, audiences, ai_label, daily_posts}}`, or `{publishing: null}` when the network cannot publish |
| `POST /accounts/{account}/posts` | Publishes a post, see below: `202` with the post while it is being published |
| `GET /accounts/{account}/posts?limit=20` | `{posts: [...]}`, latest first |
| `GET /accounts/{account}/posts/{request_id}` | `{request_id, status, kind, text, audience, url, error, updated_at}` |

A post is a multipart body: first the part `post` with JSON `{request_id, text, audience, ai_generated}` (the last two are optional), then every file as a part `media`. An account publishes one post at a time; messages go on meanwhile. The status of a post is one of:

| Status | Meaning |
|---|---|
| `preparing` | The page is being filled in; nothing is public yet |
| `submitting` | The click that publishes has happened |
| `published` | The network confirmed the post; `url` is its address when the network shows one |
| `failed` | Nothing was published; the same request may be sent again |
| `uncertain` | The click happened, but the network did not confirm it. Look at the profile; the same request is never published again |

The journal keeps the first 280 characters of the text and no files.

Errors are `{error: {code, message}}`.

## Command line

`login`, `accounts`, `logout`, `conversations`, `messages`, `send`, `status`, `serve`, and `publish` where the network can publish; `--help` lists the options. `send --dry-run` and `publish --dry-run` check everything except the click.

| Exit code | Meaning |
|---|---|
| 0 | Done |
| 2 | Wrong input, or a sign-in is needed |
| 3 | Failed before anything was sent or published |
| 4 | The click happened, but the network did not confirm it or the result could not be saved. Look at the conversation or the profile; the same request is never repeated |

## Development

```bash
uv run pytest
```

MIT
