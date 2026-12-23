import json

from fake import NETWORK
from inbox_automation.cli import main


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
