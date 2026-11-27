from __future__ import annotations

import json
import os
import stat
import sys
from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.bridge_api import router
from src.core import chat

SECRET = "chat-secret"

# Mimics `claude -p --output-format stream-json --include-partial-messages`:
# intro text, a tool call, then more text and a result. It reports which
# session flag it got, and argv/env go to a file for the test to inspect.
FAKE_CLAUDE = r"""#!PYTHON
import json, os, sys, time
argv = sys.argv[1:]
with open(os.environ["FAKE_CLAUDE_LOG"], "w") as f:
    json.dump({"argv": argv, "orca": [k for k in os.environ if k.startswith("ORCA_")]}, f)
mode = os.environ.get("FAKE_CLAUDE_MODE", "ok")
def out(obj): print(json.dumps(obj), flush=True)
def ev(e): out({"type": "stream_event", "event": e})
print("Warning: not json", flush=True)
out({"type": "system", "subtype": "init", "session_id": "x"})
if mode == "crash":
    print("boom: something broke", file=sys.stderr); sys.exit(3)
if mode == "slow":
    time.sleep(5)
flag = "resume" if "--resume" in argv else "new"
ev({"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}})
ev({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Let me check (" + flag + ")."}})
ev({"type": "content_block_start", "index": 1, "content_block": {"type": "tool_use", "name": "mcp__bunpro__get_current_card"}})
ev({"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": "{}"}})
ev({"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}})
ev({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "It's 辺."}})
if mode == "error_result":
    out({"type": "result", "subtype": "error_max_turns", "is_error": True, "result": "max turns"})
else:
    out({"type": "result", "subtype": "success", "is_error": False, "duration_ms": 42})
"""


@pytest.fixture
def fake_claude(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[Path, None, None]:
    script = tmp_path / "claude"
    script.write_text(FAKE_CLAUDE.replace("PYTHON", sys.executable), encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "argv.json"
    monkeypatch.setenv("BUNPRO_CLAUDE_BIN", str(script))
    monkeypatch.setenv("BUNPRO_CHAT_DIR", str(tmp_path / "work"))
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    monkeypatch.setenv("BUNPRO_COMPANION_SECRET", SECRET)
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term_should_not_leak")
    yield log


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def _post(client: TestClient, body: dict[str, object]) -> list[dict[str, object]]:
    response = client.post(
        "/companion/chat", json=body, headers={"X-Companion-Secret": SECRET}
    )
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/x-ndjson")
    return [json.loads(line) for line in response.text.splitlines() if line]


def test_new_chat_streams_events(client: TestClient, fake_claude: Path) -> None:
    events = _post(client, {"message": "explain this"})

    assert events[0]["type"] == "session"
    session_id = events[0]["session_id"]
    text = "".join(str(e["text"]) for e in events if e["type"] == "text")
    assert text == "Let me check (new).\n\nIt's 辺."
    assert {"type": "tool", "name": "get_current_card"} in events
    assert events[-1] == {"type": "done", "duration_ms": 42}

    log = json.loads(fake_claude.read_text())
    argv = log["argv"]
    assert argv[argv.index("--session-id") + 1] == session_id
    assert "--resume" not in argv
    # Locked down: no built-in tools, only the bunpro MCP server, user settings ignored.
    assert "--restricted" in argv and "--strict-mcp-config" in argv
    assert argv[argv.index("--tools") + 1] == ""
    assert argv[argv.index("--allowedTools") + 1] == "mcp__bunpro"
    assert argv[-2:] == ["--", "explain this"]
    assert log["orca"] == []  # terminal-app variables are not passed on


def test_follow_up_resumes_session(client: TestClient, fake_claude: Path) -> None:
    session_id = "0b6f5e3c-1d2a-4c5b-9e8f-7a6b5c4d3e2f"
    events = _post(client, {"message": "and the grammar?", "session_id": session_id})

    assert events[0] == {"type": "session", "session_id": session_id}
    assert "(resume)" in "".join(str(e.get("text", "")) for e in events)
    argv = json.loads(fake_claude.read_text())["argv"]
    assert argv[argv.index("--resume") + 1] == session_id


def test_message_starting_with_dash_is_not_a_flag(
    client: TestClient, fake_claude: Path
) -> None:
    _post(client, {"message": "--help me"})
    argv = json.loads(fake_claude.read_text())["argv"]
    assert argv[-2:] == ["--", "--help me"]


def test_crash_reports_stderr(
    client: TestClient, fake_claude: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "crash")
    events = _post(client, {"message": "hi"})
    assert events[-1]["type"] == "error"
    assert "boom: something broke" in str(events[-1]["message"])


def test_error_result(
    client: TestClient, fake_claude: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "error_result")
    events = _post(client, {"message": "hi"})
    assert events[-1] == {"type": "error", "message": "Claude Code failed: max turns"}


def test_timeout(
    client: TestClient, fake_claude: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "slow")
    monkeypatch.setattr(chat, "TIMEOUT_SECONDS", 1)
    events = _post(client, {"message": "hi"})
    assert events[-1] == {
        "type": "error",
        "message": "Claude Code took too long to reply.",
    }


def test_missing_binary(
    client: TestClient, fake_claude: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BUNPRO_CLAUDE_BIN", "")
    monkeypatch.setenv("PATH", str(fake_claude.parent / "empty"))
    events = _post(client, {"message": "hi"})
    assert events == [
        {
            "type": "error",
            "message": "Claude Code (`claude`) isn't installed or on PATH for the server.",
        }
    ]


def test_busy_session_rejected(client: TestClient, fake_claude: Path) -> None:
    session_id = "0b6f5e3c-1d2a-4c5b-9e8f-7a6b5c4d3e2f"
    chat.runner._busy.add(session_id)  # pyright: ignore[reportPrivateUsage]
    try:
        response = client.post(
            "/companion/chat",
            json={"message": "hi", "session_id": session_id},
            headers={"X-Companion-Secret": SECRET},
        )
    finally:
        chat.runner._busy.discard(session_id)  # pyright: ignore[reportPrivateUsage]
    assert response.status_code == 409


@pytest.mark.parametrize(
    "body",
    [
        {"message": ""},
        {"message": "x" * 4001},
        {"message": "hi", "session_id": "../../etc/passwd"},
    ],
)
def test_rejects_bad_requests(
    client: TestClient, fake_claude: Path, body: dict[str, object]
) -> None:
    response = client.post(
        "/companion/chat", json=body, headers={"X-Companion-Secret": SECRET}
    )
    assert response.status_code == 422


def test_requires_secret(client: TestClient, fake_claude: Path) -> None:
    assert client.post("/companion/chat", json={"message": "hi"}).status_code == 401


def test_health_reports_chat(client: TestClient, fake_claude: Path) -> None:
    response = client.get("/companion/health", headers={"X-Companion-Secret": SECRET})
    assert response.json()["chat_available"] is True
    assert os.environ["BUNPRO_CLAUDE_BIN"]
