from __future__ import annotations

import time
from collections.abc import Generator

import httpx
import pytest

from src.core import wanikani
from src.tools.companion import lookup_wanikani

from .utils import make_mock_async_client

SUBJECTS: list[dict[str, object]] = [
    {
        "id": 1,
        "object": "radical",
        "data": {
            "level": 1,
            "characters": "一",
            "meanings": [{"meaning": "Ground", "primary": True}],
        },
    },
    {
        "id": 2,
        "object": "radical",
        "data": {
            "level": 1,
            "characters": None,
            "meanings": [{"meaning": "Stick", "primary": True}],
        },
    },
    {
        "id": 10,
        "object": "kanji",
        "data": {
            "level": 2,
            "slug": "下",
            "characters": "下",
            "document_url": "https://www.wanikani.com/kanji/下",
            "meanings": [
                {"meaning": "Below", "primary": True, "accepted_answer": True},
                {"meaning": "Down", "primary": False, "accepted_answer": True},
            ],
            "readings": [
                {
                    "reading": "か",
                    "primary": True,
                    "accepted_answer": True,
                    "type": "onyomi",
                }
            ],
            "meaning_mnemonic": "The <radical>ground</radical> is <kanji>below</kanji>.",
            "reading_mnemonic": "<reading>か</reading> like a car.",
            "component_subject_ids": [1, 2],
        },
    },
    {
        "id": 11,
        "object": "kanji",
        "data": {
            "level": 9,
            "slug": "折",
            "characters": "折",
            "document_url": "https://www.wanikani.com/kanji/折",
            "meanings": [{"meaning": "Fold", "primary": True}],
            "meaning_mnemonic": "secret",
            "component_subject_ids": [1],
        },
    },
    {
        "id": 20,
        "object": "vocabulary",
        "data": {
            "level": 2,
            "slug": "下",
            "characters": "下",
            "document_url": "https://www.wanikani.com/vocabulary/下",
            "meanings": [{"meaning": "Below", "primary": True}],
            "readings": [{"reading": "した", "primary": True, "accepted_answer": True}],
            "meaning_mnemonic": "Same as the <kanji>kanji</kanji>.",
            "reading_mnemonic": "Sounds like した.",
            "component_subject_ids": [10],
        },
    },
    {
        "id": 21,
        "object": "vocabulary",
        "data": {
            "level": 9,
            "slug": "折れる",
            "characters": "折れる",
            "meanings": [{"meaning": "To Break", "primary": True}],
            "meaning_mnemonic": "secret",
            "component_subject_ids": [11],
        },
    },
]


class FakeWaniKani:
    def __init__(self, max_level: int = 3) -> None:
        self.max_level: int = max_level
        self.requests: list[httpx.Request] = []
        self.status: int = 200
        self.headers: dict[str, str] = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(self.status, headers=self.headers, text="error")
        if request.url.path.endswith("/user"):
            return httpx.Response(
                200,
                json={"data": {"subscription": {"max_level_granted": self.max_level}}},
            )
        params = request.url.params
        found = SUBJECTS
        if "ids" in params:
            ids = {int(i) for i in params["ids"].split(",")}
            found = [s for s in found if s["id"] in ids]
        if "types" in params:
            types = set(params["types"].split(","))
            found = [s for s in found if s["object"] in types]
        if "slugs" in params:
            slugs = set(params["slugs"].split(","))
            found = [s for s in found if s["data"].get("slug") in slugs]  # type: ignore[union-attr]
        return httpx.Response(200, json={"object": "collection", "data": found})

    def factory(self) -> httpx.AsyncClient:
        return make_mock_async_client(self.handler, base_url=wanikani.BASE_URL)


@pytest.fixture(autouse=True)
def clear_caches(monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    wanikani.clear_caches()
    monkeypatch.setenv("WANIKANI_API_TOKEN", "wk-token")
    yield
    wanikani.clear_caches()


async def test_vocab_lookup_with_components() -> None:
    fake = FakeWaniKani()
    result = await wanikani.lookup_word("下", client_factory=fake.factory)

    assert result.vocabulary is not None
    assert result.vocabulary.readings == ["した"]
    assert result.vocabulary.meaning_mnemonic == "Same as the kanji."
    [kanji] = result.kanji
    assert kanji.characters == "下"
    assert kanji.meanings == ["Below", "Down"]
    assert kanji.readings == ["か (onyomi)"]
    assert kanji.meaning_mnemonic == "The ground is below."
    assert kanji.components == ["一 (Ground)", "(image) (Stick)"]
    assert fake.requests[0].headers["Authorization"] == "Bearer wk-token"
    assert fake.requests[0].headers["Wanikani-Revision"] == wanikani.API_REVISION


async def test_level_cap_withholds_content() -> None:
    fake = FakeWaniKani(max_level=3)
    result = await wanikani.lookup_word("折（お）れる", client_factory=fake.factory)

    assert result.word == "折れる"
    assert result.vocabulary is not None and result.vocabulary.locked
    assert result.vocabulary.meaning_mnemonic is None
    assert result.vocabulary.meanings == []
    [kanji] = result.kanji
    assert kanji.locked and kanji.meaning_mnemonic is None and kanji.components == []


async def test_subscriber_sees_everything() -> None:
    fake = FakeWaniKani(max_level=60)
    result = await wanikani.lookup_word("折れる", client_factory=fake.factory)
    assert (
        result.vocabulary is not None and result.vocabulary.meaning_mnemonic == "secret"
    )


async def test_falls_back_to_kanji_when_word_unknown() -> None:
    fake = FakeWaniKani()
    result = await wanikani.lookup_word("下手", client_factory=fake.factory)

    assert result.vocabulary is None
    assert [k.characters for k in result.kanji] == ["下"]
    assert result.not_found == ["下手", "手"]


async def test_cache_avoids_repeat_requests() -> None:
    fake = FakeWaniKani()
    _ = await wanikani.lookup_word("下", client_factory=fake.factory)
    first_count = len(fake.requests)
    _ = await wanikani.lookup_word("下", client_factory=fake.factory)
    assert len(fake.requests) == first_count


async def test_rate_limit_error() -> None:
    fake = FakeWaniKani()
    fake.status = 429
    fake.headers = {"RateLimit-Reset": str(int(time.time()) + 30)}
    with pytest.raises(wanikani.WaniKaniRateLimitError) as info:
        _ = await wanikani.lookup_word("下", client_factory=fake.factory)
    assert info.value.retry_after_seconds is not None
    assert 0 < info.value.retry_after_seconds <= 30


async def test_auth_error() -> None:
    fake = FakeWaniKani()
    fake.status = 401
    with pytest.raises(wanikani.WaniKaniAuthError):
        _ = await wanikani.lookup_word("下", client_factory=fake.factory)


async def test_tool_reports_missing_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WANIKANI_API_TOKEN")
    result = await lookup_wanikani("下")
    assert result["configured"] is False
    assert "WANIKANI_API_TOKEN" in str(result["error"])
