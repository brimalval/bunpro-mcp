"""Read-only WaniKani v2 client for mnemonic lookups.

WaniKani asks API consumers to respect the account's subscription limit
(``subscription.max_level_granted``; 3 on free accounts). Subjects above that
level are returned as locked stubs without meanings, readings or mnemonics.
"""

from __future__ import annotations

import os
import re
import time
from collections.abc import Callable, Iterable
from typing import cast

import httpx
from cachetools import TTLCache
from pydantic import BaseModel, Field

from src.core.cards import strip_furigana

BASE_URL = "https://api.wanikani.com/v2"
API_REVISION = "20170710"
SUBJECT_TTL_SECONDS = 24 * 60 * 60
USER_TTL_SECONDS = 60 * 60
_KANJI_RE = re.compile(r"[㐀-䶿一-鿿]")
_MARKUP_RE = re.compile(r"</?(?:radical|kanji|vocabulary|reading|ja|meaning)>")

ClientFactory = Callable[[], httpx.AsyncClient]


class WaniKaniError(Exception):
    """Base WaniKani failure."""


class WaniKaniNotConfiguredError(WaniKaniError):
    """WANIKANI_API_TOKEN is not set."""


class WaniKaniAuthError(WaniKaniError):
    """Token rejected."""


class WaniKaniRateLimitError(WaniKaniError):
    def __init__(self, retry_after_seconds: int | None) -> None:
        self.retry_after_seconds: int | None = retry_after_seconds
        wait = f" Retry in about {retry_after_seconds}s." if retry_after_seconds else ""
        super().__init__(f"WaniKani rate limit reached (60 requests/min).{wait}")


class SubjectView(BaseModel):
    type: str
    characters: str | None = None
    level: int | None = None
    url: str | None = None
    locked: bool = Field(
        default=False,
        description="Above the account's subscription level; content withheld",
    )
    meanings: list[str] = Field(default_factory=list)
    readings: list[str] = Field(default_factory=list)
    meaning_mnemonic: str | None = None
    reading_mnemonic: str | None = None
    meaning_hint: str | None = None
    reading_hint: str | None = None
    components: list[str] = Field(
        default_factory=list,
        description="Radicals (for kanji) as 'characters (name)'",
    )


class WaniKaniLookup(BaseModel):
    word: str
    max_level_granted: int
    vocabulary: SubjectView | None = None
    kanji: list[SubjectView] = Field(default_factory=list)
    not_found: list[str] = Field(default_factory=list)


# "kind:characters" / "id:N" -> subject dict, or None for a cached miss
_subject_cache: TTLCache = TTLCache(maxsize=4096, ttl=SUBJECT_TTL_SECONDS)
# token suffix -> subscription.max_level_granted
_user_cache: TTLCache = TTLCache(maxsize=4, ttl=USER_TTL_SECONDS)


def clear_caches() -> None:
    _subject_cache.clear()
    _user_cache.clear()


def resolve_token() -> str | None:
    token = os.environ.get("WANIKANI_API_TOKEN", "").strip()
    return token or None


def _dict(value: object) -> dict[str, object]:
    return cast(dict[str, object], value) if isinstance(value, dict) else {}


def _list(value: object) -> list[object]:
    return cast(list[object], value) if isinstance(value, list) else []


def _clean(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return _MARKUP_RE.sub("", value).strip()


def _primary_first(entries: object, key: str) -> list[str]:
    items = [_dict(e) for e in _list(entries)]
    items = [e for e in items if e.get("accepted_answer", True)]
    items.sort(key=lambda e: not e.get("primary"))
    out: list[str] = []
    for entry in items:
        value = entry.get(key)
        if isinstance(value, str):
            kind = entry.get("type")
            out.append(f"{value} ({kind})" if isinstance(kind, str) else value)
    return out


class WaniKaniClient:
    def __init__(
        self, token: str | None = None, client_factory: ClientFactory | None = None
    ) -> None:
        token_value = token or resolve_token()
        if not token_value:
            raise WaniKaniNotConfiguredError(
                "WaniKani is not configured. Set WANIKANI_API_TOKEN to a read-only "
                "personal access token (wanikani.com → Settings → API Tokens)."
            )
        self._token: str = token_value
        headers = {
            "Authorization": f"Bearer {token_value}",
            "Wanikani-Revision": API_REVISION,
        }
        if client_factory is not None:
            self._client: httpx.AsyncClient = client_factory()
            self._client.headers.update(headers)
        else:
            self._client = httpx.AsyncClient(
                base_url=BASE_URL, headers=headers, timeout=httpx.Timeout(10.0)
            )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _get(
        self, path: str, params: dict[str, str] | None = None
    ) -> dict[str, object]:
        try:
            response = await self._client.get(path, params=params)
        except httpx.HTTPError as exc:
            raise WaniKaniError("WaniKani request failed") from exc
        if response.status_code == 401:
            raise WaniKaniAuthError("WaniKani rejected the API token")
        if response.status_code == 429:
            reset = response.headers.get("RateLimit-Reset")
            retry = None
            if reset and reset.isdigit():
                retry = max(int(reset) - int(time.time()), 0)
            raise WaniKaniRateLimitError(retry)
        if response.is_error:
            raise WaniKaniError(f"WaniKani returned status {response.status_code}")
        return _dict(response.json())

    async def max_level_granted(self) -> int:
        key = self._token[-12:]
        cached = _user_cache.get(key)
        if cached is not None:
            return cached
        payload = await self._get("user")
        subscription = _dict(_dict(payload.get("data")).get("subscription"))
        level = subscription.get("max_level_granted")
        value = level if isinstance(level, int) else 3
        _user_cache[key] = value
        return value

    async def _subjects(self, params: dict[str, str]) -> list[dict[str, object]]:
        payload = await self._get("subjects", params)
        return [_dict(item) for item in _list(payload.get("data"))]

    def _remember(self, subject: dict[str, object]) -> None:
        data = _dict(subject.get("data"))
        subject_id = subject.get("id")
        if isinstance(subject_id, int):
            _subject_cache[f"id:{subject_id}"] = subject
        characters = data.get("characters")
        kind = subject.get("object")
        if isinstance(characters, str) and isinstance(kind, str):
            _subject_cache[f"{kind}:{characters}"] = subject

    async def subjects_by_characters(
        self, kind: str, characters: Iterable[str], api_types: str
    ) -> dict[str, dict[str, object] | None]:
        """Look up subjects by exact characters, using the slug filter."""

        result: dict[str, dict[str, object] | None] = {}
        missing: list[str] = []
        for chars in dict.fromkeys(characters):
            key = f"{kind}:{chars}"
            if key in _subject_cache:
                result[chars] = _subject_cache[key]
            else:
                missing.append(chars)
        if missing:
            found = await self._subjects(
                {"types": api_types, "slugs": ",".join(missing)}
            )
            for subject in found:
                self._remember(subject)
            for chars in missing:
                match = next(
                    (
                        s
                        for s in found
                        if _dict(s.get("data")).get("characters") == chars
                    ),
                    None,
                )
                # Cache misses too, so unknown words don't re-query for a day.
                _subject_cache[f"{kind}:{chars}"] = match
                result[chars] = match
        return result

    async def subjects_by_ids(self, ids: Iterable[int]) -> list[dict[str, object]]:
        wanted = list(dict.fromkeys(ids))
        missing = [i for i in wanted if f"id:{i}" not in _subject_cache]
        if missing:
            for subject in await self._subjects({"ids": ",".join(map(str, missing))}):
                self._remember(subject)
        return [s for i in wanted if (s := _subject_cache.get(f"id:{i}")) is not None]

    def _view(self, subject: dict[str, object], cap: int) -> SubjectView:
        data = _dict(subject.get("data"))
        level = data.get("level")
        level_value = level if isinstance(level, int) else None
        characters = data.get("characters")
        url = data.get("document_url")
        view = SubjectView(
            type=str(subject.get("object") or "subject"),
            characters=characters if isinstance(characters, str) else None,
            level=level_value,
            url=url if isinstance(url, str) else None,
        )
        if level_value is not None and level_value > cap:
            view.locked = True
            return view
        view.meanings = _primary_first(data.get("meanings"), "meaning")
        view.readings = _primary_first(data.get("readings"), "reading")
        view.meaning_mnemonic = _clean(data.get("meaning_mnemonic"))
        view.reading_mnemonic = _clean(data.get("reading_mnemonic"))
        view.meaning_hint = _clean(data.get("meaning_hint"))
        view.reading_hint = _clean(data.get("reading_hint"))
        return view

    async def lookup(self, word: str) -> WaniKaniLookup:
        word = strip_furigana(word).strip()
        cap = await self.max_level_granted()
        lookup = WaniKaniLookup(word=word, max_level_granted=cap)

        vocab_map = await self.subjects_by_characters(
            "vocabulary", [word], "vocabulary,kana_vocabulary"
        )
        vocab = vocab_map.get(word)

        kanji_subjects: list[dict[str, object]] = []
        if vocab is not None:
            lookup.vocabulary = self._view(vocab, cap)
            component_ids = [
                i
                for i in _list(_dict(vocab.get("data")).get("component_subject_ids"))
                if isinstance(i, int)
            ]
            kanji_subjects = await self.subjects_by_ids(component_ids)
        else:
            lookup.not_found.append(word)
            chars = _KANJI_RE.findall(word)
            if chars:
                by_char = await self.subjects_by_characters("kanji", chars, "kanji")
                for char in dict.fromkeys(chars):
                    subject = by_char.get(char)
                    if subject is None:
                        lookup.not_found.append(char)
                    else:
                        kanji_subjects.append(subject)

        views = [self._view(subject, cap) for subject in kanji_subjects]
        radical_ids_per_kanji = [
            []
            if view.locked
            else [
                i
                for i in _list(_dict(subject.get("data")).get("component_subject_ids"))
                if isinstance(i, int)
            ]
            for subject, view in zip(kanji_subjects, views)
        ]
        all_radical_ids = [i for ids in radical_ids_per_kanji for i in ids]
        if all_radical_ids:
            await self.subjects_by_ids(all_radical_ids)  # one batched request
        for view, radical_ids in zip(views, radical_ids_per_kanji):
            for radical in await self.subjects_by_ids(radical_ids):  # cache hits
                radical_view = self._view(radical, cap)
                name = radical_view.meanings[0] if radical_view.meanings else "locked"
                view.components.append(
                    f"{radical_view.characters or '(image)'} ({name})"
                )
        lookup.kanji = views
        return lookup


async def lookup_word(
    word: str, client_factory: ClientFactory | None = None
) -> WaniKaniLookup:
    client = WaniKaniClient(client_factory=client_factory)
    try:
        return await client.lookup(word)
    finally:
        await client.aclose()
