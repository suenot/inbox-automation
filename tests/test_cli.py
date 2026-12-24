import asyncio
from dataclasses import replace
import json
import signal

import pytest

from fake import NETWORK, Context, Demo, session_of
from inbox_automation import browser
from inbox_automation.cli import main
from inbox_automation.state import State


def call(capsys, tmp_path, *words):
    code = main(NETWORK, ["--state-dir", str(tmp_path / "state"), *words])
    out = capsys.readouterr().out
    assert out.count("\n") == 1
    return code, json.loads(out)


def test_one_json_line_and_exit_codes(capsys, tmp_path, monkeypatch):
    monkeypatch.delenv("DEMO_AUTOMATION_TOKEN", raising=False)
    assert call(capsys, tmp_path, "accounts") == (0, {"platform": "demo", "schema": 1, "status": "ok", "error": None, "accounts": []})
    assert call(capsys, tmp_path, "--version")[1]["version"]
    assert "conversations" in call(capsys, tmp_path, "--help")[1]["help"]
    for words, error in ((["nothing"], "INVALID_ARGUMENTS"), ([], "INVALID_ARGUMENTS"), (["conversations", "--account", "main"], "UNKNOWN_ACCOUNT"),
                         (["status", "--account", "main", "--request-id", "r"], "REQUEST_NOT_FOUND"), (["conversations", "--account", "../x"], "INVALID_ACCOUNT"),
                         (["serve"], "TOKEN_REQUIRED"), (["login", "--account", "main", "--chrome-profile", "Default"], "INVALID_ARGUMENTS")):
        code, payload = call(capsys, tmp_path, *words)
        assert (code, payload["error"]["code"]) == (2, error)


@pytest.mark.parametrize("clicked, code, journal", [(False, 3, "failed"), (True, 4, "uncertain")])
def test_an_interrupted_send_says_whether_it_may_have_gone_out(capsys, tmp_path, monkeypatch, clicked, code, journal):
    class Slow(Demo):
        async def send(self, conversation, text, before_send):
            if clicked:
                before_send()
            signal.raise_signal(signal.SIGINT)
            await asyncio.sleep(5)

    monkeypatch.setattr(browser, "browser_session", session_of(Context({"c1": []})))
    state = State(tmp_path / "state")
    state.bind("main", "max", "max-owner", "Max Owner")
    words = ["--state-dir", str(tmp_path / "state"), "send", "--account", "main", "--conversation", "c1", "--request-id", "r1", "--text", "hello"]
    assert main(replace(NETWORK, client=Slow), words) == code
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "INTERRUPTED"
    assert state.get("main", "r1")["status"] == journal
