from __future__ import annotations

import json
from collections.abc import Generator
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from src.cache import _clear_cache
from src.tools.companion import explain_card, find_review_card, get_card_context

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "quiz_index.json").read_text(encoding="utf-8")
)
EMPTY = {"pending_attempt": [], "pending_wrapup": []}


@pytest.fixture(autouse=True)
def token(monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    monkeypatch.setenv("BUNPRO_FRONTEND_API_TOKEN", "companion-token")
    _clear_cache()
    yield
    _clear_cache()


def _mock_request(*payloads: object) -> AsyncMock:
    return AsyncMock(side_effect=list(payloads))


async def test_find_review_card_returns_summary() -> None:
    with patch(
        "src.api_client.BunproClient.request_json", _mock_request(FIXTURE)
    ) as mock:
        result = await find_review_card("好きな色は")

    assert mock.call_count == 1
    assert result["searched"] == 4
    assert result["ambiguous"] is False
    [top, *_] = result["matches"]  # type: ignore[misc]
    assert top["card_id"] == "review:67893636"
    assert top["target"] == "黒"


async def test_find_refreshes_once_when_nothing_matches() -> None:
    with patch(
        "src.api_client.BunproClient.request_json", _mock_request(EMPTY, FIXTURE)
    ) as mock:
        result = await find_review_card("好きな色は")

    assert mock.call_count == 2
    assert result["matches"]


async def test_find_flags_ambiguity() -> None:
    second = json.loads(json.dumps(FIXTURE["pending_attempt"][1]))
    second["data"]["id"] = "999"
    duplicated = {**FIXTURE, "pending_attempt": [*FIXTURE["pending_attempt"], second]}
    with patch("src.api_client.BunproClient.request_json", _mock_request(duplicated)):
        result = await find_review_card("くろ")

    assert result["ambiguous"] is True


async def test_get_card_context() -> None:
    with patch("src.api_client.BunproClient.request_json", _mock_request(FIXTURE)):
        card = await get_card_context("review:67893636")

    assert card["sentence_full"] == "僕の好きな色は黒です。"
    assert card["not_wanted_answers"][0]["answer"] == "くろい"  # type: ignore[index]


async def test_get_card_context_unknown_card() -> None:
    with patch(
        "src.api_client.BunproClient.request_json", _mock_request(FIXTURE, FIXTURE)
    ) as mock:
        with pytest.raises(RuntimeError, match="find_review_card"):
            _ = await get_card_context("review:0")
    assert mock.call_count == 2  # cached, then one forced refresh


def test_explain_card_prompt_mentions_workflow() -> None:
    text = explain_card("why 黒 and not 黒い?")
    assert "why 黒 and not 黒い?" in text
    for tool in (
        "find_review_card",
        "get_card_context",
        "get_grammar_point",
        "lookup_wanikani",
    ):
        assert tool in text
