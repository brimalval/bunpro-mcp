"""Match a pasted fragment (Japanese or English) to review cards."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher

from src.core.cards import ReviewCard, strip_furigana

MIN_SCORE = 0.45
_FUZZY_MIN_RATIO = 0.6


@dataclass(frozen=True)
class Match:
    card: ReviewCard
    score: float
    matched_field: str


def _fold_kana(text: str) -> str:
    # Katakana → hiragana so テキスト matches てきすと.
    return "".join(chr(ord(ch) - 0x60) if "ァ" <= ch <= "ヶ" else ch for ch in text)


def normalize(text: str) -> str:
    """NFKC, drop furigana/whitespace/punctuation, fold case and kana."""

    text = unicodedata.normalize("NFKC", strip_furigana(text))
    kept = (
        ch
        for ch in text
        if not unicodedata.category(ch).startswith(("P", "Z", "S", "C"))
    )
    return _fold_kana("".join(kept).casefold())


def _fields(card: ReviewCard) -> list[tuple[str, str, float]]:
    """(field name, text, weight). Japanese fields weigh more than English."""

    fields: list[tuple[str, str, float]] = [
        ("sentence_ja", card.sentence_ja, 1.0),
        ("sentence_full", card.sentence_full, 1.0),
        ("answer", card.answer, 1.0),
        ("kanji_answer", card.kanji_answer or "", 1.0),
        ("target", card.target.title or "", 0.95),
        ("reading", card.target.reading or "", 0.95),
        ("sentence_en", card.sentence_en, 0.9),
        ("meaning", card.target.meaning or "", 0.85),
    ]
    fields.extend(("accepted_answer", a, 0.95) for a in card.accepted_answers)
    return fields


def _score(query: str, field: str) -> float:
    if not query or not field:
        return 0.0
    if query == field:
        return 1.0
    shorter, longer = sorted((query, field), key=len)
    if shorter in longer:
        # Containment either way: the user pasted part of the sentence, or the
        # whole sentence plus surrounding text. Reward closer length ratios.
        coverage = len(shorter) / len(longer)
        if len(shorter) == 1 and coverage < 0.5:
            return 0.0  # a single character inside a long field is noise
        return 0.7 + 0.25 * coverage
    ratio = SequenceMatcher(None, query, field, autojunk=False).ratio()
    return ratio * 0.7 if ratio >= _FUZZY_MIN_RATIO else 0.0


def score_card(query: str, card: ReviewCard) -> tuple[float, str]:
    normalized_query = normalize(query)
    best_score, best_field = 0.0, ""
    for name, text, weight in _fields(card):
        score = _score(normalized_query, normalize(text)) * weight
        if score > best_score:
            best_score, best_field = score, name
    return best_score, best_field


def find_cards(
    query: str, cards: list[ReviewCard], limit: int = 5, min_score: float = MIN_SCORE
) -> list[Match]:
    """Rank cards by how well they match ``query``; best first."""

    matches: list[Match] = []
    for card in cards:
        score, field = score_card(query, card)
        if score >= min_score:
            matches.append(Match(card=card, score=round(score, 3), matched_field=field))
    matches.sort(key=lambda m: (-m.score, m.card.status != "pending"))
    return matches[: max(limit, 1)]
