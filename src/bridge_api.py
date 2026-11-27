"""HTTP endpoints the browser extension posts to (``/companion/*``).

Disabled unless ``BUNPRO_COMPANION_SECRET`` is set. Every request must send
that secret in the ``X-Companion-Secret`` header.
"""

from __future__ import annotations

import hmac
import os

from fastapi import APIRouter, Depends, Header, HTTPException

from src.core.bridge import QuizState, Selection, store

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


@router.get("/health")
async def health() -> dict[str, object]:
    return {"ok": True, "has_state": store.state is not None}


@router.post("/state")
async def post_state(state: QuizState) -> dict[str, object]:
    store.update_state(state)
    return {"ok": True}


@router.post("/selection")
async def post_selection(selection: Selection) -> dict[str, object]:
    store.update_selection(selection)
    return {"ok": True}
