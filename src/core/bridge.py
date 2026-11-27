"""State pushed by the browser extension, and how it maps onto review cards.

The extension reads Bunpro's ``#quiz-metadata-element`` (``data-meta-*``
attributes) on bunpro.jp/reviews and posts it here, so the server knows the
exact card on screen and what the user typed.
"""

from __future__ import annotations

import time
import unicodedata
from collections.abc import Callable
from typing import Literal

from pydantic import BaseModel, Field

from src.core.cards import ReviewCard, strip_furigana

STALE_AFTER_SECONDS = 30 * 60
SELECTION_TTL_SECONDS = 10 * 60


class QuizState(BaseModel):
    """Snapshot of the reviews page, from ``#quiz-metadata-element``."""

    session_id: str | None = Field(default=None, max_length=64)
    reviewable_type: str | None = Field(
        default=None, max_length=32, description="e.g. 'vocab'"
    )
    reviewable_id: int | None = None
    question_mode: str | None = Field(default=None, max_length=32)
    input: str = Field(
        default="", max_length=200, description="What the user has typed"
    )
    is_post_attempt: bool = False
    is_correct: bool = False
    sentence: str | None = Field(default=None, max_length=500)
    page_url: str | None = Field(default=None, max_length=500)


class Selection(BaseModel):
    """A word the user picked on the page."""

    text: str = Field(min_length=1, max_length=200)
    sentence: str | None = Field(default=None, max_length=500)
    reviewable_type: str | None = Field(default=None, max_length=32)
    reviewable_id: int | None = None


class AnswerCheck(BaseModel):
    typed: str
    verdict: Literal["accepted", "not_wanted", "wrong", "unlisted"]
    notes: list[str] = Field(
        default_factory=list, description="Bunpro's explanations that apply"
    )


class BridgeStore:
    """Latest state and selection from the extension (one user, in memory)."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._now: Callable[[], float] = clock
        self.state: QuizState | None = None
        self.state_at: float | None = None
        self.selection: Selection | None = None
        self.selection_at: float | None = None

    def update_state(self, state: QuizState) -> None:
        if self.state and state.reviewable_id != self.state.reviewable_id:
            self.selection = None  # a pick belongs to the card it was made on
            self.selection_at = None
        self.state, self.state_at = state, self._now()

    def update_selection(self, selection: Selection) -> None:
        self.selection, self.selection_at = selection, self._now()

    def state_age(self) -> float | None:
        return None if self.state_at is None else self._now() - self.state_at

    def fresh_selection(self) -> Selection | None:
        if self.selection is None or self.selection_at is None:
            return None
        if self._now() - self.selection_at > SELECTION_TTL_SECONDS:
            return None
        return self.selection

    def pick_is_newer_card(self) -> bool:
        """True when the latest pick was made on a different card than the
        stored page state, and after it. The pick is an explicit action on the
        tab the user is looking at, so trust it over possibly stale state."""

        selection = self.fresh_selection()
        if selection is None or selection.reviewable_id is None or self.state is None:
            return False
        if selection.reviewable_id == self.state.reviewable_id:
            return False
        return (self.selection_at or 0.0) >= (self.state_at or 0.0)

    def clear(self) -> None:
        self.state = self.selection = None
        self.state_at = self.selection_at = None


store = BridgeStore()


def card_for_state(state: QuizState, cards: list[ReviewCard]) -> ReviewCard | None:
    """Find the card on screen by its reviewable (exact, no fuzzy matching)."""

    if state.reviewable_id is None:
        return None
    kind = "vocab" if (state.reviewable_type or "").lower() == "vocab" else "grammar"
    matches = [
        c for c in cards if c.kind == kind and c.target.id == state.reviewable_id
    ]
    # Prefer the not-yet-answered copy; fall back to the wrap-up copy.
    matches.sort(key=lambda c: c.status != "pending")
    return matches[0] if matches else None


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKC", strip_furigana(text))
    return "".join(ch for ch in text if not ch.isspace())


def check_answer(typed: str, card: ReviewCard) -> AnswerCheck | None:
    """Classify a typed answer against Bunpro's own lists for this card."""

    typed_norm = _norm(typed)
    if not typed_norm:
        return None
    if any(_norm(a) == typed_norm for a in card.accepted_answers):
        return AnswerCheck(typed=typed, verdict="accepted")
    not_wanted = [
        n.note for n in card.not_wanted_answers if _norm(n.answer) == typed_norm
    ]
    wrong = [n.note for n in card.wrong_answers if _norm(n.answer) == typed_norm]
    if not_wanted:
        return AnswerCheck(typed=typed, verdict="not_wanted", notes=not_wanted + wrong)
    if wrong:
        return AnswerCheck(typed=typed, verdict="wrong", notes=wrong)
    return AnswerCheck(typed=typed, verdict="unlisted")
