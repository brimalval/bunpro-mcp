"""HTTP endpoints the browser extension posts to (``/companion/*``).

Disabled unless ``BUNPRO_COMPANION_SECRET`` is set. Every request must send
that secret in the ``X-Companion-Secret`` header.
"""

from __future__ import annotations

import hmac
import json
import os
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from src.core.bridge import QuizState, Selection, store
from src.core.chat import ChatBusyError, claude_binary, runner

SECRET_ENV = "BUNPRO_COMPANION_SECRET"


def require_secret(
    x_companion_secret: str | None = Header(default=None),
) -> None:
    expected = os.environ.get(SECRET_ENV, "").strip()
    if not expected:
        raise HTTPException(
            status_code=503, detail=f"Bridge disabled: set {SECRET_ENV} on the server"
        )
    if not x_companion_secret or not hmac.compare_digest(
        x_companion_secret.encode(), expected.encode()
    ):
        raise HTTPException(status_code=401, detail="Bad or missing X-Companion-Secret")


router = APIRouter(prefix="/companion", dependencies=[Depends(require_secret)])


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    session_id: str | None = Field(
        default=None,
        pattern=r"^[0-9a-fA-F-]{36}$",
        description="Omit to start a new chat",
    )


@router.get("/health")
async def health() -> dict[str, object]:
    return {
        "ok": True,
        "has_state": store.state is not None,
        "chat_available": claude_binary() is not None,
    }


@router.post("/state")
async def post_state(state: QuizState) -> dict[str, object]:
    store.update_state(state)
    return {"ok": True}


@router.post("/selection")
async def post_selection(selection: Selection) -> dict[str, object]:
    store.update_selection(selection)
    return {"ok": True}


@router.post("/chat")
async def chat(request: ChatRequest) -> StreamingResponse:
    """Stream a reply as NDJSON events: session, text, tool, done | error."""

    if runner.is_busy(request.session_id):
        raise HTTPException(
            status_code=409, detail="Still answering the previous message"
        )

    async def events() -> AsyncIterator[bytes]:
        try:
            async for event in runner.stream(request.message, request.session_id):
                yield (json.dumps(event, ensure_ascii=False) + "\n").encode()
        except ChatBusyError:
            busy = {"type": "error", "message": "Still answering the previous message"}
            yield (json.dumps(busy) + "\n").encode()

    return StreamingResponse(events(), media_type="application/x-ndjson")
