"""The command line every network package gets: main = partial(cli.main, NETWORK)."""

import argparse
import asyncio
from contextlib import redirect_stdout
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from .errors import InboxError
from .network import Network
from .state import POSTS, State, account_name, request_id


class HelpRequested(Exception):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise InboxError("INVALID_ARGUMENTS", message)

    def print_help(self, file=None):
        raise HelpRequested(self.format_help())


def parser(network: Network):
    root = Parser(prog=network.package, description=f"{network.title} messages{' and posts' if network.publishing else ''} of your own account through Camoufox.")
    root.add_argument("--state-dir", type=Path, default=network.state_root())
    root.add_argument("--version", action="store_true")
    commands = root.add_subparsers(dest="command")
    account = Parser(add_help=False)
    account.add_argument("--account", required=True, help="Your own name for the account, for example main.")
    login = commands.add_parser("login", parents=[account], help="Sign in in a visible window.")
    if network.chrome_cookies:
        login.add_argument("--chrome-profile", help=f"Copy the {network.title} session of this Chrome profile instead (macOS). {network.title} may end the session.")
    login.add_argument("--timeout-seconds", type=int, default=900)
    commands.add_parser("accounts", help="List signed-in accounts.")
    commands.add_parser("logout", parents=[account], help="Delete the saved session from this computer.")
    listing = commands.add_parser("conversations", parents=[account])
    listing.add_argument("--limit", type=int, default=20)
    reading = commands.add_parser("messages", parents=[account], help="Messages of a conversation, newest first.")
    reading.add_argument("--conversation", required=True)
    reading.add_argument("--limit", type=int, default=20)
    reading.add_argument("--before", help="A message id; returns older messages.")
    writing = commands.add_parser("send", parents=[account])
    writing.add_argument("--conversation", required=True)
    writing.add_argument("--request-id", required=True, help="Repeating a request never sends the message twice.")
    writing.add_argument("--dry-run", action="store_true", help="Do everything except the click on Send.")
    text = writing.add_mutually_exclusive_group(required=True)
    text.add_argument("--text")
    text.add_argument("--text-file", type=Path)
    if network.publishing:
        posting = commands.add_parser("publish", parents=[account], help="Publish a post.")
        posting.add_argument("--request-id", required=True, help="Repeating a request never publishes twice.")
        posting.add_argument("--dry-run", action="store_true", help="Do everything except the last click.")
        words = posting.add_mutually_exclusive_group()
        words.add_argument("--text", default="")
        words.add_argument("--text-file", type=Path)
        posting.add_argument("--media", type=Path, action="append", default=[], help="A photo or a video; repeat it for more files.")
        posting.add_argument("--audience", choices=network.publishing.audiences)
        if network.publishing.ai_label:
            posting.add_argument("--ai-generated", action="store_true", help="Mark the post as made with AI.")
    status = commands.add_parser("status", parents=[account], help="What happened to a request.")
    status.add_argument("--request-id", required=True)
    service = commands.add_parser("serve", help="Keep the mailboxes open behind a local HTTP API.")
    service.add_argument("--port", type=int, default=network.port)
    return root


async def with_client(network, state, account, work):
    from .browser import browser_session
    state.account(account)
    with state.lock(account):
        async with browser_session(state.profile(account)) as context:
            client = await network.client(context).open()
            state.bind(account, client.me, client.handle, client.name)
            return await work(client)


async def run(network, state, args) -> tuple[dict, int]:
    if args.command == "login":
        from .login import sign_in
        profile = getattr(args, "chrome_profile", None)
        if profile is not None and Path(profile).name != profile:
            raise InboxError("INVALID_ARGUMENTS", "Name a Chrome profile directory, for example Default.")
        cookies = None if profile is None else await asyncio.to_thread(network.chrome_cookies, profile)
        if cookies is None:
            print(f"Sign in to {network.title} in the window that opens.", file=sys.stderr)
        return {"member": await sign_in(network, state, args.account, cookies, args.timeout_seconds)}, 0
    if args.command == "conversations":
        return {"items": await with_client(network, state, args.account, lambda c: c.conversations(args.limit))}, 0
    if args.command == "messages":
        return {"items": await with_client(network, state, args.account, lambda c: c.messages(args.conversation, args.limit, args.before))}, 0
    try:
        text = args.text if args.text_file is None else args.text_file.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        raise InboxError("INVALID_TEXT", "Cannot read the text file as UTF-8.") from None
    if args.command == "publish":
        return await publish(network, state, args, text)
    from .writes import send
    return await with_client(network, state, args.account, lambda c: send(network, state, args.account, args.request_id, args.conversation, text, c, args.dry_run))


async def publish(network, state, args, text) -> tuple[dict, int]:
    from .posts import SHOWN_TEXT, accept, file_digest, mark, output, publish
    from .publishing import compose
    request_id(args.request_id)
    with TemporaryDirectory(prefix=network.package) as folder:
        fields = {"text": text, "audience": args.audience, "ai_generated": getattr(args, "ai_generated", False)}
        try:
            media = [path.expanduser().resolve(strict=True) for path in args.media]
            post = compose(network.publishing, fields, media, Path(folder))
            fingerprint = mark(post, [file_digest(path) for path in media])
        except OSError:
            raise InboxError("INVALID_MEDIA", "Cannot read a media file.") from None
        if network.publishing.check:
            network.publishing.check(post)
        if args.dry_run:
            await with_client(network, state, args.account, lambda c: c.publish(post, None))
            return {"request_id": args.request_id, "status": "dry_run", "kind": post.kind, "text": post.text[:SHOWN_TEXT], "audience": post.audience, "url": None}, 0

        async def work(client):
            row = accept(network, state, args.account, args.request_id, post, fingerprint)
            if row:
                return output(row), 0 if row["status"] == "sent" else 4
            row, code = await publish(network, state, args.account, args.request_id, post, client)
            return output(row), code

        return await with_client(network, state, args.account, work)


def execute(network, args) -> tuple[dict, int]:
    if args.version:
        return {"version": network.version}, 0
    if not args.command:
        raise InboxError("INVALID_ARGUMENTS", "Name a command; see --help.")
    if hasattr(args, "account"):
        account_name(args.account)
    state = State(args.state_dir.expanduser().absolute())
    if args.command == "accounts":
        return {"accounts": state.accounts()}, 0
    if args.command == "logout":
        with state.lock(args.account):
            pass
        state.forget(args.account)
        return {}, 0
    if args.command == "status":
        from . import posts, writes
        row = state.get(args.account, args.request_id)
        if row is None:
            raise InboxError("REQUEST_NOT_FOUND", "There is no such request.")
        return (posts if row["conversation"] == POSTS else writes).output(row), 0
    if args.command == "serve":
        from .service import serve
        serve(network, state, args.port)
        return {}, 0
    try:
        return asyncio.run(run(network, state, args))
    except KeyboardInterrupt:
        # Only the journal knows whether the click was before the interruption.
        row = state.get(args.account, args.request_id) if args.command in {"send", "publish"} and not args.dry_run else None
        if row and row["status"] in {"submitting", "sent", "uncertain"}:
            raise InboxError("INTERRUPTED", "Interrupted, but it may have been sent; ask status before another request.", 4) from None
        raise


def main(network: Network, argv=None) -> int:
    args, os_mask = None, os.umask(0o077)
    try:
        with redirect_stdout(sys.stderr):  # stdout carries only the final JSON line
            args = parser(network).parse_args(argv)
            payload, code = execute(network, args)
        payload = {"status": "ok", "error": None, **payload}
    except HelpRequested as help_text:
        payload, code = {"status": "ok", "help": str(help_text), "error": None}, 0
    except InboxError as error:
        payload, code = {"status": "failed", "error": error.json()}, error.exit_code
    except KeyboardInterrupt:
        payload, code = {"status": "failed", "error": {"code": "INTERRUPTED", "message": "Interrupted."}}, 3
    except Exception as error:
        print(type(error).__name__, file=sys.stderr)
        payload, code = {"status": "failed", "error": {"code": "TECHNICAL_FAILURE", "message": "The local state or the browser failed."}}, 3
    finally:
        os.umask(os_mask)
    head = {"platform": network.id, "schema": 1}
    if getattr(args, "account", None):
        head["account"] = args.account
    print(json.dumps({**head, **payload}, ensure_ascii=False, separators=(",", ":")))
    return code
