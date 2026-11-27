from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.core.cards import BLANK, ReviewCard, parse_quiz_index, strip_furigana

FIXTURE = Path(__file__).parent / "fixtures" / "quiz_index.json"


@pytest.fixture(scope="module")
def cards() -> dict[str, ReviewCard]:
    parsed = parse_quiz_index(json.loads(FIXTURE.read_text(encoding="utf-8")))
    return {card.card_id: card for card in parsed}


def test_parses_pending_and_answered(cards: dict[str, ReviewCard]) -> None:
    assert len(cards) == 4
    assert cards["review:68583651"].status == "answered"
    assert sum(c.status == "pending" for c in cards.values()) == 3


def test_grammar_card(cards: dict[str, ReviewCard]) -> None:
    card = cards["ghost_review:14574815"]
    assert card.kind == "grammar"
    assert card.is_ghost
    assert card.sentence_ja == f"涼しく{BLANK}、スポーツをしたい。"
    assert card.sentence_ja_with_readings.startswith("涼（すず）しく")
    assert card.sentence_full == "涼しくなってから、スポーツをしたい。"
    assert card.sentence_en == "**Once it becomes** cooler, I want to play sports."
    assert card.hint == "なる / Emphasis on order"
    assert card.accepted_answers == ["なってから"]
    assert {n.answer for n in card.not_wanted_answers} == {
        "なったら",
        "なりしだい",
        "なるなり",
    }
    wrong = {n.answer: n.note for n in card.wrong_answers}
    assert "because" in wrong["なったから"]
    assert card.target.title == "てから"
    assert card.target.structure == "Verb［て］+ から"
    assert card.target.discussion_url
    assert 64 in card.grammar_ids and 21 in card.grammar_ids


def test_vocab_card_strips_furigana_from_answers(cards: dict[str, ReviewCard]) -> None:
    card = cards["review:68583651"]
    assert card.kind == "vocab"
    assert card.kanji_answer == "折れ"
    assert card.accepted_answers == ["おれ", "折れ", "おれる", "折れる"]
    assert card.sentence_full.endswith("歯が折れてしまった。")
    assert card.target.reading == "おれる"
    assert card.srs.review_misses == 1


def test_kana_only_vocab(cards: dict[str, ReviewCard]) -> None:
    card = cards["review:68656474"]
    assert card.kanji_answer is None
    assert card.sentence_full == "このテキストは、私の祖父からです。"
    assert card.wrong_answers == []


def test_skips_malformed_items() -> None:
    payload = {
        "pending_attempt": [{}, {"data": {"id": 1}}, "junk"],
        "pending_wrapup": None,
    }
    assert parse_quiz_index(payload) == []


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("黒（くろ）", "黒"),
        ("前歯（まえば）を", "前歯を"),
        ("Verb（て）", "Verb（て）"),  # not after kanji: kept
        ("時々（ときどき）", "時々"),
    ],
)
def test_strip_furigana(raw: str, expected: str) -> None:
    assert strip_furigana(raw) == expected
