from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.core.cards import ReviewCard, parse_quiz_index
from src.core.matching import find_cards, normalize

FIXTURE = Path(__file__).parent / "fixtures" / "quiz_index.json"


@pytest.fixture(scope="module")
def cards() -> list[ReviewCard]:
    return parse_quiz_index(json.loads(FIXTURE.read_text(encoding="utf-8")))


@pytest.mark.parametrize(
    ("query", "card_id"),
    [
        ("好きな色は", "review:67893636"),  # sentence fragment
        ("僕（ぼく）の好（す）きな色（いろ）", "review:67893636"),  # with furigana
        ("くろ", "review:67893636"),  # answer
        ("黒", "review:67893636"),  # kanji answer
        ("てきすと", "review:68656474"),  # hiragana for katakana word
        ("ﾃｷｽﾄ", "review:68656474"),  # half-width
        ("この＿＿は、私の祖父からです", "review:68656474"),  # with the blank
        ("このは私の祖父からです", "review:68656474"),  # blank omitted
        ("歯が折れてしまった", "review:68583651"),  # filled-in sentence, answered card
        ("broke two of them", "review:68583651"),  # English
        ("てから", "ghost_review:14574815"),  # grammar title
    ],
)
def test_finds_expected_card(cards: list[ReviewCard], query: str, card_id: str) -> None:
    matches = find_cards(query, cards)
    assert matches, query
    assert matches[0].card.card_id == card_id


def test_exact_answer_scores_highest(cards: list[ReviewCard]) -> None:
    match = find_cards("テキスト", cards)[0]
    assert match.score == 1.0
    assert match.matched_field == "answer"


@pytest.mark.parametrize("query", ["は", "zzzz", "", "   "])
def test_noise_returns_nothing(cards: list[ReviewCard], query: str) -> None:
    assert find_cards(query, cards) == []


def test_limit(cards: list[ReviewCard]) -> None:
    assert len(find_cards("です", cards, limit=1, min_score=0.0)) <= 1


def test_normalize() -> None:
    assert normalize("テキスト。 Hello!") == "てきすとhello"
    assert normalize("黒（くろ）") == "黒"
