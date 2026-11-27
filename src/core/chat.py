"""In-browser chat backed by Claude Code in headless mode (``claude -p``).

Each message runs one ``claude -p`` process that sees only the bunpro MCP tools
(no shell, no file access, none of the user's personal settings or hooks) and
streams its reply. Follow-up messages resume the same Claude Code session, so
the conversation carries over. It runs on the user's own Claude login, so no
API key is needed.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import cast

TIMEOUT_SECONDS = 180
_STDERR_TAIL = 600

SYSTEM_PROMPT = """\
You are a Japanese tutor helping a learner who is in the middle of a Bunpro \
review session. You chat in a small panel beside the reviews page.

How to work:
- When the question is about "this", the current card, their answer, or a word \
they picked, call get_current_card first. It returns the exact card on screen, \
what they typed (with answer_check against Bunpro's own lists) and picked_word.
- If get_current_card says the bridge is inactive or the card wasn't found, use \
find_review_card with text from the question, or ask for part of the sentence. \
Don't guess which card they mean.
- "Why was my answer wrong?" or "would X work?": rely on answer_check, \
accepted_answers, not_wanted_answers and wrong_answers, and quote Bunpro's \
reasoning. If the answer isn't listed, say the judgement is your own.
- Grammar in the sentence: use get_grammar_point with ids from grammar_ids.
- Remembering a word: use lookup_wanikani. If entries are locked, offer your own \
mnemonic and say it isn't from WaniKani.

Style: they're mid-review, so keep replies short (usually under 120 words). \
Answer in English, with Japanese for examples, and use the card's own sentence \
where you can. Light Markdown only: **bold**, short bullet lists, `code`. \
No headings or tables.
"""


class ChatBusyError(Exception):
    """A reply for this conversation is already being generated."""


def claude_binary() -> str | None:
    configured = os.environ.get("BUNPRO_CLAUDE_BIN", "").strip()
    return configured or shutil.which("claude")


def mcp_url() -> str:
    host = os.environ.get("BUNPRO_HOST", "127.0.0.1")
    port = os.environ.get("BUNPRO_PORT", "8000")
    path = os.environ.get("BUNPRO_STREAM_PATH", "/mcp")
    return f"http://{host}:{port}{path}"


def work_dir() -> Path:
    # A neutral directory, so Claude Code picks up no project CLAUDE.md and the
    # chat sessions don't clutter any project's history.
    path = Path(
        os.environ.get(
            "BUNPRO_CHAT_DIR", Path.home() / ".cache" / "bunpro-mcp" / "chat"
        )
    )
    path.mkdir(parents=True, exist_ok=True)
    return path


def build_command(
    binary: str, message: str, session_id: str, resume: bool
) -> list[str]:
    mcp_config = json.dumps(
        {"mcpServers": {"bunpro": {"type": "http", "url": mcp_url()}}}
    )
    command = [
        binary,
        "-p",
        "--restricted",  # no code-running tools; ignores the user's settings/hooks
        "--tools",
        "",
        "--strict-mcp-config",
        "--mcp-config",
        mcp_config,
        "--allowedTools",
        "mcp__bunpro",
        "--permission-mode",
        "dontAsk",
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-partial-messages",
        "--system-prompt",
        SYSTEM_PROMPT,
    ]
    model = os.environ.get("BUNPRO_CHAT_MODEL", "").strip()
    if model:
        command += ["--model", model]
    command += ["--resume", session_id] if resume else ["--session-id", session_id]
    command += ["--", message]
    return command


def _child_env() -> dict[str, str]:
    # Drop variables that would make the child register with the terminal app or
    # think it's nested inside another Claude Code session.
    return {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("ORCA_")
        and key not in {"CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT"}
    }


def _dict(value: object) -> dict[str, object]:
    return cast(dict[str, object], value) if isinstance(value, dict) else {}


class _EventMapper:
    """Turns Claude Code stream-json lines into small events for the panel."""

    def __init__(self) -> None:
        self.wrote_text = False

    def map(self, line: dict[str, object]) -> list[dict[str, object]]:
        kind = line.get("type")
        if kind == "stream_event":
            event = _dict(line.get("event"))
            etype = event.get("type")
            if etype == "content_block_start":
                block = _dict(event.get("content_block"))
                if block.get("type") == "tool_use":
                    name = str(block.get("name") or "")
                    return [
                        {"type": "tool", "name": name.removeprefix("mcp__bunpro__")}
                    ]
                if block.get("type") == "text" and self.wrote_text:
                    return [{"type": "text", "text": "\n\n"}]
            if etype == "content_block_delta":
                delta = _dict(event.get("delta"))
                text = delta.get("text")
                if delta.get("type") == "text_delta" and isinstance(text, str) and text:
                    self.wrote_text = True
                    return [{"type": "text", "text": text}]
            return []
        if kind == "result":
            if line.get("is_error"):
                detail = line.get("result") or line.get("subtype") or "unknown error"
                return [{"type": "error", "message": f"Claude Code failed: {detail}"}]
            return [{"type": "done", "duration_ms": line.get("duration_ms")}]
        return []


class ChatRunner:
    def __init__(self) -> None:
        self._busy: set[str] = set()

    def is_busy(self, session_id: str | None) -> bool:
        return session_id is not None and session_id in self._busy

    async def stream(
        self, message: str, session_id: str | None
    ) -> AsyncIterator[dict[str, object]]:
        binary = claude_binary()
        if binary is None:
            yield {
                "type": "error",
                "message": "Claude Code (`claude`) isn't installed or on PATH for the server.",
            }
            return

        resume = session_id is not None
        sid = session_id or str(uuid.uuid4())
        if sid in self._busy:
            raise ChatBusyError(sid)
        self._busy.add(sid)
        try:
            yield {"type": "session", "session_id": sid}
            async for event in self._run(build_command(binary, message, sid, resume)):
                yield event
        finally:
            self._busy.discard(sid)

    async def _run(self, command: list[str]) -> AsyncIterator[dict[str, object]]:
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=work_dir(),
            env=_child_env(),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=4 * 1024 * 1024,
        )
        assert process.stdout is not None and process.stderr is not None
        stderr_task = asyncio.create_task(process.stderr.read())
        mapper = _EventMapper()
        finished = False
        try:
            async with asyncio.timeout(TIMEOUT_SECONDS):
                async for raw in process.stdout:
                    try:
                        line = json.loads(raw)
                    except ValueError:
                        continue
                    if not isinstance(line, dict):
                        continue
                    for event in mapper.map(cast(dict[str, object], line)):
                        finished = finished or event["type"] in {"done", "error"}
                        yield event
                await process.wait()
        except TimeoutError:
            process.kill()
            yield {"type": "error", "message": "Claude Code took too long to reply."}
            return
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
        stderr = (await stderr_task).decode(errors="replace").strip()
        if not finished:
            tail = (
                stderr[-_STDERR_TAIL:] if stderr else f"exit code {process.returncode}"
            )
            yield {
                "type": "error",
                "message": f"Claude Code stopped without replying ({tail}).",
            }


runner = ChatRunner()
