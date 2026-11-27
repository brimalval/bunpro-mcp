"""Review companion tools: find the card being reviewed and explain it."""

from __future__ import annotations

from mcp.server.fastmcp import FastMCP

from src.api_client import resolve_frontend_api_token
from src.cache import get_pending_reviews_cache
from src.core import bridge
from src.core.cards import ReviewCard, parse_quiz_index
from src.core.matching import find_cards
from src.core import wanikani
from src.tools.review import get_pending_reviews

_AMBIGUITY_MARGIN = 0.05
_SENTENCE_MATCH_MIN = 0.9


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
    """Find the Bunpro review card the user is asking about, by searching text.

    Use when get_current_card reports bridge_active=false (no browser extension).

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


async def get_current_card() -> dict[str, object]:
    """Get the card the user has on screen in Bunpro right now. TRY THIS FIRST.

    Works when the Bunpro Review Companion browser extension is running: it
    reports the exact card on the reviews page, what the user typed, and any
    word they picked with the extension's picker. No searching needed.

    Returns:
        bridge_active: false if the extension hasn't reported anything. Then
            fall back to find_review_card with text from the user's question.
        stale: true if the last report is over 30 minutes old (the user may
            have closed the tab). Confirm with the user, or use find_review_card.
        typed_answer / submitted / correct: what the user entered, whether they
            submitted it, and Bunpro's verdict
        answer_check: how the typed answer compares to Bunpro's lists for this
            card. verdict is accepted | not_wanted | wrong | unlisted, and notes
            holds Bunpro's explanations. "unlisted" means Bunpro gives no
            explanation, so any judgement is yours; say so.
        picked_word: the word the user pointed at, if any. Focus the
            explanation on it.
        card_source: how the card was identified. "page" = the card on screen;
            "picked_word" = the card the user just picked a word on (newer than
            the page report); "sentence_match" = near-exact match on the page
            sentence (mention it if anything looks off); null = card not found.
            In that case, show page_sentence and ask the user.
        card: same shape as get_card_context.
    """

    state = bridge.store.state
    if state is None:
        return {
            "bridge_active": False,
            "message": "The browser extension hasn't reported a card. "
            "Use find_review_card with text from the user's question.",
        }

    age = bridge.store.state_age() or 0.0
    selection = bridge.store.fresh_selection()
    use_pick = bridge.store.pick_is_newer_card() and selection is not None
    target = (
        bridge.QuizState(
            reviewable_type=selection.reviewable_type,
            reviewable_id=selection.reviewable_id,
            sentence=selection.sentence,
        )
        if use_pick and selection is not None
        else state
    )

    card_source: str | None = "picked_word" if use_pick else "page"
    card = bridge.card_for_state(target, await _load_cards())
    if card is None:
        card = bridge.card_for_state(target, await _load_cards(refresh=True))
    if card is None and target.sentence:
        # Last resort: a near-exact sentence match only. Never a loose guess.
        matches = find_cards(
            target.sentence, await _load_cards(), limit=1, min_score=_SENTENCE_MATCH_MIN
        )
        card = matches[0].card if matches else None
        card_source = "sentence_match" if card else None
    if card is None:
        card_source = None

    # Typed answer and verdict describe the page state's card; drop them when
    # the pick points at a different card.
    submitted = state.is_post_attempt and not use_pick
    check = bridge.check_answer(state.input, card) if card and submitted else None
    return {
        "bridge_active": True,
        "stale": age > bridge.STALE_AFTER_SECONDS and not use_pick,
        "seconds_since_update": round(age),
        "card_source": card_source,
        "reviewable": {"type": target.reviewable_type, "id": target.reviewable_id},
        "typed_answer": (state.input or None) if not use_pick else None,
        "submitted": submitted,
        "correct": state.is_correct if submitted else None,
        "answer_check": check.model_dump(mode="json") if check else None,
        "picked_word": selection.model_dump(mode="json") if selection else None,
        "card": card.model_dump(mode="json") if card else None,
        "page_sentence": target.sentence if card is None else None,
    }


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

1. Call get_current_card. If bridge_active is true and the result isn't stale,
   use its card, typed_answer, answer_check and picked_word, then go to step 3.
2. Otherwise, call find_review_card with the most distinctive Japanese text from
   the question (or English words if that's all there is). If `ambiguous` is true
   or nothing matches, show the candidates or ask for a fragment of the sentence.
   Don't guess. Then call get_card_context with the chosen card_id.
3. Answer based on what they asked:
   - "Why was my answer wrong?": start from answer_check and Bunpro's notes.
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

    _ = mcp.tool()(get_current_card)
    _ = mcp.tool()(find_review_card)
    _ = mcp.tool()(get_card_context)
    _ = mcp.tool()(lookup_wanikani)
    _ = mcp.prompt()(explain_card)
