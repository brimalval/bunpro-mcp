from __future__ import annotations

import json
from collections.abc import Generator
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.bridge_api import router
from src.cache import _clear_cache
from src.core.bridge import (
    SELECTION_TTL_SECONDS,
    BridgeStore,
    QuizState,
    Selection,
    card_for_state,
    check_answer,
    store,
)
from src.core.cards import ReviewCard, parse_quiz_index
from src.tools.companion import get_current_card

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "quiz_index.json").read_text(encoding="utf-8")
)
SECRET = "test-secret"


@pytest.fixture(autouse=True)
def reset(monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    monkeypatch.setenv("BUNPRO_FRONTEND_API_TOKEN", "bridge-token")
    monkeypatch.setenv("BUNPRO_COMPANION_SECRET", SECRET)
    store.clear()
    _clear_cache()
    yield
    store.clear()
    _clear_cache()


@pytest.fixture
def cards() -> list[ReviewCard]:
    return parse_quiz_index(FIXTURE)


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


# --- HTTP endpoints ---------------------------------------------------------


def test_rejects_missing_or_wrong_secret(client: TestClient) -> None:
    assert client.get("/companion/health").status_code == 401
    bad = client.get("/companion/health", headers={"X-Companion-Secret": "nope"})
    assert bad.status_code == 401


def test_disabled_without_server_secret(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("BUNPRO_COMPANION_SECRET")
    response = client.get("/companion/health", headers={"X-Companion-Secret": SECRET})
    assert response.status_code == 503


def test_state_and_selection_round_trip(client: TestClient) -> None:
    headers = {"X-Companion-Secret": SECRET}
    state = {"reviewable_type": "vocab", "reviewable_id": 1096, "input": "くろい"}
    assert client.post("/companion/state", json=state, headers=headers).json() == {
        "ok": True
    }
    assert (
        client.post(
            "/companion/selection", json={"text": "色"}, headers=headers
        ).status_code
        == 200
    )
    assert store.state is not None and store.state.reviewable_id == 1096
    assert store.fresh_selection() == Selection(text="色")
    assert client.get("/companion/health", headers=headers).json()["has_state"] is True


def test_rejects_oversized_payload(client: TestClient) -> None:
    response = client.post(
        "/companion/selection",
        json={"text": "あ" * 500},
        headers={"X-Companion-Secret": SECRET},
    )
    assert response.status_code == 422


# --- store ------------------------------------------------------------------


def test_selection_expires_and_resets_on_card_change() -> None:
    now = [1000.0]
    local = BridgeStore(clock=lambda: now[0])
    local.update_state(QuizState(reviewable_type="vocab", reviewable_id=1))
    local.update_selection(Selection(text="色"))
    assert local.fresh_selection() is not None
    now[0] += SELECTION_TTL_SECONDS + 1
    assert local.fresh_selection() is None

    local.update_selection(Selection(text="色"))
    local.update_state(QuizState(reviewable_type="vocab", reviewable_id=2))
    assert local.fresh_selection() is None


# --- card resolution and answer checks --------------------------------------


def test_card_for_state_exact(cards: list[ReviewCard]) -> None:
    vocab = card_for_state(
        QuizState(reviewable_type="vocab", reviewable_id=1096), cards
    )
    assert vocab is not None and vocab.card_id == "review:67893636"
    grammar = card_for_state(
        QuizState(reviewable_type="grammar_point", reviewable_id=64), cards
    )
    assert grammar is not None and grammar.card_id == "ghost_review:14574815"
    assert (
        card_for_state(QuizState(reviewable_type="vocab", reviewable_id=64), cards)
        is None
    )


@pytest.mark.parametrize(
    ("typed", "verdict", "has_notes"),
    [
        ("くろ", "accepted", False),
        ("黒", "accepted", False),
        ("くろい", "not_wanted", True),
        ("しろ", "unlisted", False),
    ],
)
def test_check_answer(
    cards: list[ReviewCard], typed: str, verdict: str, has_notes: bool
) -> None:
    card = next(c for c in cards if c.card_id == "review:67893636")
    result = check_answer(typed, card)
    assert result is not None
    assert result.verdict == verdict
    assert bool(result.notes) == has_notes


def test_check_answer_wrong(cards: list[ReviewCard]) -> None:
    card = next(c for c in cards if c.card_id == "ghost_review:14574815")
    result = check_answer("なったから", card)
    assert result is not None and result.verdict == "wrong"
    assert "because" in result.notes[0]


# --- MCP tool ---------------------------------------------------------------


async def test_get_current_card_inactive() -> None:
    result = await get_current_card()
    assert result["bridge_active"] is False


async def test_get_current_card_with_typed_answer_and_pick() -> None:
    store.update_state(
        QuizState(
            reviewable_type="vocab",
            reviewable_id=1096,
            input="くろい",
            is_post_attempt=True,
            is_correct=False,
        )
    )
    store.update_selection(
        Selection(text="色", reviewable_type="vocab", reviewable_id=1096)
    )
    with patch(
        "src.api_client.BunproClient.request_json", AsyncMock(return_value=FIXTURE)
    ):
        result = await get_current_card()

    assert result["bridge_active"] is True
    assert result["stale"] is False
    assert result["correct"] is False
    assert result["answer_check"]["verdict"] == "not_wanted"  # type: ignore[index]
    assert result["picked_word"]["text"] == "色"  # type: ignore[index]
    assert result["card"]["card_id"] == "review:67893636"  # type: ignore[index]


async def test_get_current_card_before_submit_has_no_verdict() -> None:
    store.update_state(
        QuizState(reviewable_type="vocab", reviewable_id=1277, input="てき")
    )
    with patch(
        "src.api_client.BunproClient.request_json", AsyncMock(return_value=FIXTURE)
    ):
        result = await get_current_card()

    assert result["submitted"] is False
    assert result["correct"] is None
    assert result["answer_check"] is None
    assert result["card"]["target"]["title"] == "テキスト"  # type: ignore[index]


# --- regressions: stale tab state vs. a newer pick --------------------------


async def test_newer_pick_on_other_card_wins_over_stale_state() -> None:
    # A background tab reported テキスト; the user then picked a word on 黒.
    store.update_state(
        QuizState(
            reviewable_type="vocab",
            reviewable_id=1277,
            input="てきすと",
            is_post_attempt=True,
        )
    )
    store.update_selection(
        Selection(text="色", reviewable_type="vocab", reviewable_id=1096)
    )
    with patch(
        "src.api_client.BunproClient.request_json", AsyncMock(return_value=FIXTURE)
    ):
        result = await get_current_card()

    assert result["card_source"] == "picked_word"
    assert result["card"]["card_id"] == "review:67893636"  # type: ignore[index]
    # The typed answer belonged to the other card, so it's not reported.
    assert result["typed_answer"] is None
    assert result["answer_check"] is None


async def test_unknown_card_with_loose_sentence_is_not_guessed() -> None:
    store.update_state(
        QuizState(
            reviewable_type="grammar_point",
            reviewable_id=646,
            sentence="折角の友達との遠足だから、たくさん遊びたい。",
        )
    )
    with patch(
        "src.api_client.BunproClient.request_json", AsyncMock(return_value=FIXTURE)
    ):
        result = await get_current_card()

    assert result["card"] is None
    assert result["card_source"] is None
    assert result["page_sentence"] == "折角の友達との遠足だから、たくさん遊びたい。"


async def test_sentence_match_requires_near_exact_text() -> None:
    store.update_state(
        QuizState(
            reviewable_type="vocab",
            reviewable_id=999999,
            sentence="僕の好きな色はです。",  # the page sentence, blank removed
        )
    )
    with patch(
        "src.api_client.BunproClient.request_json", AsyncMock(return_value=FIXTURE)
    ):
        result = await get_current_card()

    assert result["card_source"] == "sentence_match"
    assert result["card"]["card_id"] == "review:67893636"  # type: ignore[index]
