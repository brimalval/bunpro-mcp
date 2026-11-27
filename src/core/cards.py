"""Normalise Bunpro quiz_index payloads into review cards.

The quiz_index endpoint returns JSON:API-style items:

    {"data": {"type": "review" | "ghost_review", "id": ..., "attributes": {...}},
     "included": [{"type": "study_question", ...}, {"type": "vocab" | "grammar_point", ...}]}

``pending_attempt`` holds cards not yet answered in the current session and
``pending_wrapup`` holds cards already answered but not yet wrapped up. The card
a learner asks about right after answering lives in the latter, so both are parsed.
"""

from __future__ import annotations

import html
import re
from typing import Literal, cast

from pydantic import BaseModel, Field

BLANK = "＿＿"

_TAG_RE = re.compile(r"<[^>]+>")
_STRONG_RE = re.compile(r"</?strong>", re.IGNORECASE)
# Bunpro writes furigana inline as 漢字（かな）. Strip the reading group when it
# follows a kanji (or 々 / ヶ), keeping parenthesised text elsewhere intact.
_FURIGANA_RE = re.compile(r"(?<=[㐀-䶿一-鿿々ヶ])（[぀-ヿー]+）")
_BLANK_RE = re.compile(r"_{2,}")
_GP_ID_RE = re.compile(r"data-gp-id=[\"']([\d,\s]+)[\"']")
_VOCAB_ID_RE = re.compile(r"data-vocab-id=[\"']([\d,\s]+)[\"']")


class AnswerNote(BaseModel):
    """An answer Bunpro knows about, with its explanation."""

    answer: str
    note: str


class CardTarget(BaseModel):
    """The vocab word or grammar point the card is testing."""

    type: Literal["vocab", "grammar"]
    id: int | None = None
    slug: str | None = None
    title: str | None = None
    reading: str | None = None
    meaning: str | None = None
    nuance: str | None = None
    structure: str | None = None
    jlpt_level: str | None = None
    discussion_url: str | None = None


class SrsInfo(BaseModel):
    streak: int | None = None
    accuracy: int | None = None
    review_misses: int | None = None
    next_review: str | None = None


class ReviewCard(BaseModel):
    """One Bunpro review card, flattened for explanation."""

    card_id: str = Field(description="Stable id, e.g. 'review:67893636'")
    status: Literal["pending", "answered"] = Field(
        description="pending = not yet answered this session; answered = awaiting wrap-up"
    )
    kind: Literal["vocab", "grammar"]
    is_ghost: bool = False
    sentence_ja: str = Field(description=f"Japanese sentence with the blank as {BLANK}")
    sentence_ja_with_readings: str = Field(
        description="Same sentence keeping Bunpro's inline furigana, e.g. 黒（くろ）"
    )
    sentence_full: str = Field(
        description="Sentence with the blank filled by the answer"
    )
    sentence_en: str = Field(
        description="English translation; **bold** marks the tested part"
    )
    hint: str | None = Field(
        None, description="Prompt shown on the card (word prompt / tense)"
    )
    answer: str
    kanji_answer: str | None = None
    accepted_answers: list[str] = Field(
        default_factory=list, description="Answers Bunpro accepts as correct"
    )
    not_wanted_answers: list[AnswerNote] = Field(
        default_factory=list,
        description="Answers Bunpro treats as valid-ish but not what this card wants ('try another')",
    )
    wrong_answers: list[AnswerNote] = Field(
        default_factory=list,
        description="Answers Bunpro marks wrong, with its explanation",
    )
    target: CardTarget
    grammar_ids: list[int] = Field(
        default_factory=list,
        description="Bunpro grammar point ids used in the sentence (pass to get_grammar_point)",
    )
    vocab_ids: list[int] = Field(default_factory=list)
    srs: SrsInfo = Field(default_factory=SrsInfo)


def strip_html(value: str) -> str:
    return html.unescape(_TAG_RE.sub("", value))


def strip_furigana(value: str) -> str:
    return _FURIGANA_RE.sub("", value)


def _clean_ja(value: object, *, keep_readings: bool = False) -> str:
    if not isinstance(value, str):
        return ""
    text = strip_html(value)
    if not keep_readings:
        text = strip_furigana(text)
    return _BLANK_RE.sub(BLANK, text).strip()


def _clean_en(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return strip_html(_STRONG_RE.sub("**", value)).strip()


def _str(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def _dict(value: object) -> dict[str, object]:
    return cast(dict[str, object], value) if isinstance(value, dict) else {}


def _notes(value: object) -> list[AnswerNote]:
    notes: list[AnswerNote] = []
    for answer, detail in _dict(value).items():
        note = detail.get("en") if isinstance(detail, dict) else detail
        text = strip_html(note).strip() if isinstance(note, str) else ""
        notes.append(AnswerNote(answer=strip_furigana(answer), note=text))
    return notes


def _ids(pattern: re.Pattern[str], *sources: object) -> list[int]:
    seen: dict[int, None] = {}
    for source in sources:
        if not isinstance(source, str):
            continue
        for group in pattern.findall(source):
            for part in cast(str, group).split(","):
                part = part.strip()
                if part.isdigit():
                    seen.setdefault(int(part), None)
    return list(seen)


def _dedupe(values: list[str]) -> list[str]:
    return list(dict.fromkeys(v for v in values if v))


def _target(kind: Literal["vocab", "grammar"], attrs: dict[str, object]) -> CardTarget:
    if kind == "vocab":
        return CardTarget(
            type="vocab",
            id=_int(attrs.get("id")),
            slug=_str(attrs.get("slug")),
            title=_str(attrs.get("title")),
            reading=_str(attrs.get("kana")),
            meaning=_str(attrs.get("meaning")),
            nuance=_clean_en(attrs.get("nuance_translation")) or None,
            jlpt_level=_str(attrs.get("jlpt_level")),
        )
    return CardTarget(
        type="grammar",
        id=_int(attrs.get("id")),
        slug=_str(attrs.get("slug")),
        title=_str(attrs.get("title")),
        meaning=_str(attrs.get("meaning")),
        nuance=_clean_en(attrs.get("nuance_translation")) or None,
        structure=_clean_ja(attrs.get("casual_structure"), keep_readings=True) or None,
        jlpt_level=_str(attrs.get("level")),
        discussion_url=_str(attrs.get("discourse_link")),
    )


def parse_card(
    item: object, status: Literal["pending", "answered"]
) -> ReviewCard | None:
    """Parse one quiz_index item; returns None when it lacks a study question."""

    item_dict = _dict(item)
    data = _dict(item_dict.get("data"))
    included = item_dict.get("included")
    if not data or not isinstance(included, list):
        return None

    question: dict[str, object] = {}
    reviewable: dict[str, object] = {}
    for entry in cast(list[object], included):
        entry_dict = _dict(entry)
        entry_type = entry_dict.get("type")
        if entry_type == "study_question":
            question = _dict(entry_dict.get("attributes"))
        elif entry_type in {"vocab", "grammar_point"}:
            reviewable = _dict(entry_dict.get("attributes"))
    if not question:
        return None

    review_attrs = _dict(data.get("attributes"))
    data_type = _str(data.get("type")) or "review"
    reviewable_type = review_attrs.get("reviewable_type") or question.get(
        "sentenceable_type"
    )
    kind: Literal["vocab", "grammar"] = (
        "vocab" if reviewable_type == "Vocab" else "grammar"
    )

    answer = strip_furigana(_str(question.get("answer")) or "")
    kanji_answer = strip_furigana(_str(question.get("kanji_answer")) or "") or None
    fill = kanji_answer or answer

    content = question.get("content")
    sentence_ja = _clean_ja(content)
    hint_parts = [
        _clean_ja(question.get("word_prompt")),
        _str(question.get("tense")) or "",
    ]
    alt = question.get("alternate_grammar")
    kanji_alt = question.get("kanji_alt_grammar")
    accepted = [answer, kanji_answer or ""]
    for extra in (alt, kanji_alt):
        if isinstance(extra, list):
            accepted.extend(
                strip_furigana(x)
                for x in cast(list[object], extra)
                if isinstance(x, str)
            )

    return ReviewCard(
        card_id=f"{data_type}:{data.get('id')}",
        status=status,
        kind=kind,
        is_ghost=data_type == "ghost_review",
        sentence_ja=sentence_ja,
        sentence_ja_with_readings=_clean_ja(content, keep_readings=True),
        sentence_full=sentence_ja.replace(BLANK, fill, 1),
        sentence_en=_clean_en(question.get("translation")),
        hint=" / ".join(p for p in hint_parts if p) or None,
        answer=answer,
        kanji_answer=kanji_answer,
        accepted_answers=_dedupe(accepted),
        not_wanted_answers=_notes(question.get("alternate_answers")),
        wrong_answers=_notes(question.get("wrong_answers")),
        target=_target(kind, reviewable),
        grammar_ids=_ids(
            _GP_ID_RE, question.get("raw"), content, question.get("word_prompt")
        ),
        vocab_ids=_ids(_VOCAB_ID_RE, question.get("raw"), content),
        srs=SrsInfo(
            streak=_int(review_attrs.get("streak")),
            accuracy=_int(review_attrs.get("accuracy")),
            review_misses=_int(review_attrs.get("review_misses")),
            next_review=_str(review_attrs.get("next_review")),
        ),
    )


def parse_quiz_index(payload: object) -> list[ReviewCard]:
    """Parse every card in a quiz_index payload (pending first, then answered)."""

    payload_dict = _dict(payload)
    cards: list[ReviewCard] = []
    sections: tuple[tuple[str, Literal["pending", "answered"]], ...] = (
        ("pending_attempt", "pending"),
        ("pending_wrapup", "answered"),
    )
    for key, status in sections:
        items = payload_dict.get(key)
        if not isinstance(items, list):
            continue
        for item in cast(list[object], items):
            card = parse_card(item, status)
            if card is not None:
                cards.append(card)
    return cards
