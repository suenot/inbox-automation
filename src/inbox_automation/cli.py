"""The command line every network package gets: main = partial(cli.main, NETWORK)."""

import argparse
import asyncio
from contextlib import redirect_stdout
import json
import os
from pathlib import Path
import sys

from .errors import InboxError
from .network import Network
from .state import State, account_name


class HelpRequested(Exception):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise InboxError("INVALID_ARGUMENTS", message)

    def print_help(self, file=None):
        raise HelpRequested(self.format_help())


def parser(network: Network):
    root = Parser(prog=network.package, description=f"Read and send {network.title} messages of your own account through Camoufox.")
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
    status = commands.add_parser("status", parents=[account], help="What happened to a send request.")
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
    from .writes import send
    try:
        text = args.text if args.text is not None else args.text_file.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        raise InboxError("INVALID_TEXT", "Cannot read the text file as UTF-8.") from None
    return await with_client(network, state, args.account, lambda c: send(network, state, args.account, args.request_id, args.conversation, text, c, args.dry_run))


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
        from .writes import output
        row = state.get(args.account, args.request_id)
        if row is None:
            raise InboxError("REQUEST_NOT_FOUND", "There is no such request.")
        return output(row), 0
    if args.command == "serve":
        from .service import serve
        serve(network, state, args.port)
        return {}, 0
    try:
        return asyncio.run(run(network, state, args))
    except KeyboardInterrupt:
        # Only the journal knows whether the click was before the interruption.
        row = state.get(args.account, args.request_id) if args.command == "send" and not args.dry_run else None
        if row and row["status"] in {"submitting", "sent", "uncertain"}:
            raise InboxError("INTERRUPTED", "Interrupted, but the message may have been sent; ask status before another request.", 4) from None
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
