"""Review companion tools: find the card being reviewed and explain it."""

from __future__ import annotations

from mcp.server.fastmcp import FastMCP

from src.api_client import resolve_frontend_api_token
from src.cache import get_pending_reviews_cache
from src.core.cards import ReviewCard, parse_quiz_index
from src.core.matching import find_cards
from src.core import wanikani
from src.tools.review import get_pending_reviews

_AMBIGUITY_MARGIN = 0.05


async def _load_cards(refresh: bool = False) -> list[ReviewCard]:
    if refresh:
        token = resolve_frontend_api_token()
        if token:
            get_pending_reviews_cache().invalidate(token)
    return parse_quiz_index(await get_pending_reviews())


def _summary(card: ReviewCard) -> dict[str, object]:
    return {
        "card_id": card.card_id,
        "status": card.status,
        "kind": card.kind,
        "target": card.target.title,
        "sentence_ja": card.sentence_ja,
        "sentence_en": card.sentence_en,
    }


async def find_review_card(
    query: str, limit: int = 5, refresh: bool = False
) -> dict[str, object]:
    """Find the Bunpro review card the user is asking about. START HERE during reviews.

    Searches every card in the current review session, both not-yet-answered
    ("pending") and just-answered ("answered") ones, for a pasted fragment:
    part of the Japanese sentence (with or without the blank or furigana), the
    answer word, the vocab/grammar title, or words from the English translation.

    Then call get_card_context(card_id) for the full card.

    Ambiguity: if `ambiguous` is true (the top matches score about the same),
    show the candidates to the user and ask which one they mean. Never assume
    the first match is the right one in that case.

    Args:
        query: Text from the card, e.g. "好きな色は", "くろ", "favorite color".
        limit: Maximum matches to return (default 5).
        refresh: Re-fetch the session from Bunpro, bypassing the 30-minute
            cache. Use when a card the user just started isn't found.

    Returns:
        matches (best first, each with card_id, status, kind, target,
        sentence_ja, sentence_en, score 0–1, matched_field), ambiguous,
        and searched (number of cards in the session).
    """

    cards = await _load_cards(refresh)
    matches = find_cards(query, cards, limit=limit)
    if not matches and not refresh:
        cards = await _load_cards(refresh=True)
        matches = find_cards(query, cards, limit=limit)

    ambiguous = (
        len(matches) > 1 and matches[0].score - matches[1].score < _AMBIGUITY_MARGIN
    )
    return {
        "query": query,
        "matches": [
            {**_summary(m.card), "score": m.score, "matched_field": m.matched_field}
            for m in matches
        ],
        "ambiguous": ambiguous,
        "searched": len(cards),
    }


async def get_card_context(card_id: str) -> dict[str, object]:
    """Get everything Bunpro knows about one review card, for explaining it.

    Use after find_review_card. The result is grounded in Bunpro's own data:
    - sentence_ja / sentence_full / sentence_en: the card sentence, with the blank,
      filled in, and translated (**bold** marks the tested part)
    - hint: the prompt shown on the card (e.g. the base word, or a tense hint)
    - accepted_answers: answers Bunpro accepts
    - not_wanted_answers: answers Bunpro says aren't what this card wants, with
      its reason. Use these to answer "would X also work?"
    - wrong_answers: answers Bunpro marks wrong, with its explanation
    - target: the vocab word or grammar point being tested (meaning, nuance, structure)
    - grammar_ids: grammar points used anywhere in the sentence. Pass one to
      get_grammar_point to explain grammar the card isn't testing directly.
    - srs: streak/accuracy for the card

    If the user's answer isn't in any list, reason it out yourself and say so;
    don't present a guess as Bunpro's verdict.

    Args:
        card_id: The card_id from find_review_card, e.g. "review:67893636".
    """

    for refresh in (False, True):
        for card in await _load_cards(refresh):
            if card.card_id == card_id:
                return card.model_dump(mode="json")
    raise RuntimeError(
        f"No card {card_id!r} in the current review session. "
        "Use find_review_card to look it up again."
    )


async def lookup_wanikani(word: str) -> dict[str, object]:
    """Look up WaniKani mnemonics for a Japanese word and the kanji in it.

    Use when the user wants help remembering a vocab word (meaning or reading).
    Returns the WaniKani vocabulary entry (if any) and each component kanji, with
    meanings, readings, meaning/reading mnemonics, and the radicals behind each kanji.

    Subjects above the user's WaniKani subscription level come back with
    locked=true and no content. Don't make up WaniKani mnemonics for those; offer
    your own mnemonic and say it isn't from WaniKani.

    Args:
        word: The word as written, e.g. "折れる" or "黒". Furigana is stripped.
    """

    try:
        result = await wanikani.lookup_word(word)
    except wanikani.WaniKaniNotConfiguredError as exc:
        return {"word": word, "configured": False, "error": str(exc)}
    return {"configured": True, **result.model_dump(mode="json")}


EXPLAIN_CARD_PROMPT = """\
The user is in the middle of a Bunpro review and asks: {question}

1. Call find_review_card with the most distinctive Japanese text from the question
   (or English words if that's all there is). If `ambiguous` is true or nothing
   matches, show the candidates or ask for a fragment of the sentence. Don't guess.
2. Call get_card_context with the chosen card_id.
3. Answer based on what they asked:
   - Word choice ("why X, not Y?" / "would Y work?"): check accepted_answers,
     not_wanted_answers and wrong_answers first and quote Bunpro's reasoning. If Y
     isn't listed, explain from the sentence and say that's your own judgement.
   - Grammar in the sentence: use grammar_ids → get_grammar_point for the relevant
     point, then explain how it works in this sentence.
   - Remembering a vocab word: call lookup_wanikani on the target word and share
     the mnemonics. If they're locked, write your own and label it as yours.
4. Keep it short. They're mid-review. Use the card's own sentence as the example.
"""


def explain_card(question: str) -> str:
    """Explain the Bunpro review card the user is looking at."""

    return EXPLAIN_CARD_PROMPT.format(question=question)


def register_companion_tools(mcp: FastMCP) -> None:
    """Register review companion tools and prompts."""

    _ = mcp.tool()(find_review_card)
    _ = mcp.tool()(get_card_context)
    _ = mcp.tool()(lookup_wanikani)
    _ = mcp.prompt()(explain_card)
