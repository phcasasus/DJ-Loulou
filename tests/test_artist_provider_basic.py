"""Testes de exemplo para ArtistProvider com extractor injetado, sem rede real."""

from __future__ import annotations

import logging
import random
import threading

import pytest

from cogs.music import (
    ArtistProvider,
    ArtistResult,
    NoQualifiedRecommendation,
    RecommendationFailure,
    TrackOrigin,
    YTDL_ARTIST_OPTS,
    YTDL_ARTIST_VERIFY_OPTS,
)

WATCH_PREFIX = "https://www.youtube.com/watch?v="


class RecordedExtractor:
    """Dublê de yt-dlp que registra as consultas.

    Responde à busca com a resposta gravada e à verificação (``watch?v=<id>``)
    com uma info completa: ``artists`` vem de ``artists_by_id`` (padrão
    ``["Djavan"]``).
    """

    def __init__(self, response: object, artists_by_id: dict[str, list[str]] | None = None) -> None:
        self.response = response
        self.artists_by_id = artists_by_id or {}
        self.calls: list[tuple[dict, str]] = []

    def __call__(self, options: dict, query: str) -> object:
        self.calls.append((options, query))
        if query.startswith(WATCH_PREFIX):
            video_id = query.removeprefix(WATCH_PREFIX)
            return {
                "id": video_id,
                "title": f"Faixa {video_id}",
                "artists": self.artists_by_id.get(video_id, ["Djavan"]),
                "duration": 240,
                "live_status": "not_live",
            }
        return self.response


def _entry(video_id: str, title: str, channel: str = "Djavan", duration: float = 240) -> dict:
    return {
        "id": video_id,
        "title": title,
        "channel": channel,
        "duration": duration,
        "url": "https://stream.example.test/temporario",
    }


def test_query_and_options_use_search_limit():
    """Validates: Requirements 2.1, 3.5 (artist-music-only)"""
    default = ArtistProvider()
    assert default._query_for("Djavan") == "https://music.youtube.com/search?q=Djavan#songs"
    assert default._options() == YTDL_ARTIST_OPTS
    assert default._options()["playlistend"] == 25

    custom = ArtistProvider(search_limit=5)
    assert (
        custom._query_for("http://exemplo")
        == "https://music.youtube.com/search?q=http%3A%2F%2Fexemplo#songs"
    )
    assert custom._options() == {**YTDL_ARTIST_OPTS, "playlistend": 5}
    assert YTDL_ARTIST_OPTS["playlistend"] == 25


async def test_fetch_returns_qualified_track_excluding_history_and_current():
    """Validates: Requirements 2.1, 2.2, 2.3, 3.4 (artist-music-only)"""
    extractor = RecordedExtractor(
        {
            "entries": [
                _entry("atual", "Djavan - Atual"),
                _entry("historico", "Djavan - Histórico"),
                _entry("outro", "Outra banda", channel="Outro"),
                _entry("longa", "Djavan - Álbum completo", duration=3600),
                _entry("valida", "Djavan - Oceano"),
            ]
        },
        artists_by_id={"outro": ["Outro"]},
    )
    provider = ArtistProvider(extractor=extractor, rng=random.Random(0))

    result = await provider.fetch_qualified("Djavan", frozenset({"historico"}), "atual")

    assert isinstance(result, ArtistResult)
    assert result.history_reset is False
    assert result.track.video_id == "valida"
    assert result.track.url == "https://www.youtube.com/watch?v=valida"
    assert result.track.origin is TrackOrigin.ARTIST
    assert result.track.artist_query == "Djavan"
    assert result.track.requested_by_id is None

    search, *verifications = extractor.calls
    assert search == ({**YTDL_ARTIST_OPTS}, "https://music.youtube.com/search?q=Djavan#songs")
    assert 1 <= len(verifications) <= 2
    assert all(options == YTDL_ARTIST_VERIFY_OPTS for options, _ in verifications)
    verified_queries = [query for _, query in verifications]
    assert verified_queries[-1] == f"{WATCH_PREFIX}valida"
    assert set(verified_queries) <= {f"{WATCH_PREFIX}outro", f"{WATCH_PREFIX}valida"}


async def test_fetch_resets_history_when_all_qualified_are_in_history():
    """Validates: Requirements 3.2 (artist-music-only)"""
    extractor = RecordedExtractor({"entries": [_entry("a", "Djavan - A")]})
    provider = ArtistProvider(extractor=extractor, rng=random.Random(0))

    result = await provider.fetch_qualified("Djavan", frozenset({"a"}), None)

    assert isinstance(result, ArtistResult)
    assert result.history_reset is True
    assert result.track.video_id == "a"


async def test_fetch_times_out_with_slow_extractor():
    """Validates: Requirements 2.5 (artist-music-only)"""
    release = threading.Event()

    def slow_extractor(options: dict, query: str) -> dict:
        release.wait(5)
        return {"entries": [_entry("a", "Djavan - A")]}

    provider = ArtistProvider(extractor=slow_extractor, timeout=0.05)
    try:
        result = await provider.fetch_qualified("Djavan", frozenset(), None)
    finally:
        release.set()

    assert result == RecommendationFailure("timeout")


async def test_fetch_maps_extractor_error_and_logs_only_type(caplog):
    """Validates: Requirements 3.3 (artist-music-only)"""

    def failing_extractor(options: dict, query: str) -> dict:
        raise RuntimeError("segredo https://stream.example.test/token")

    provider = ArtistProvider(extractor=failing_extractor)
    with caplog.at_level(logging.WARNING):
        result = await provider.fetch_qualified("Djavan", frozenset(), None)

    assert result == RecommendationFailure("extractor_error")
    assert "RuntimeError" in caplog.text
    assert "Djavan" in caplog.text
    assert "segredo" not in caplog.text


async def test_fetch_without_candidates_returns_no_qualified():
    """Validates: Requirements 2.4 (artist-music-only)"""
    extractor = RecordedExtractor(
        {"entries": [_entry("outro", "Outra banda", channel="Outro"), "lixo"]},
        artists_by_id={"outro": ["Outro"]},
    )
    provider = ArtistProvider(extractor=extractor)

    assert await provider.fetch_qualified("Djavan", frozenset(), None) == NoQualifiedRecommendation()
    assert await ArtistProvider(extractor=RecordedExtractor(None)).fetch_qualified(
        "Djavan", frozenset(), None
    ) == NoQualifiedRecommendation()
