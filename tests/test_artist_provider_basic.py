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
)


class RecordedExtractor:
    """Dublê de yt-dlp que devolve uma resposta gravada e registra a consulta."""

    def __init__(self, response: object) -> None:
        self.response = response
        self.calls: list[tuple[dict, str]] = []

    def __call__(self, options: dict, query: str) -> object:
        self.calls.append((options, query))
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
    """Validates: Requirements 4.1"""
    default = ArtistProvider()
    assert default._query_for("Djavan") == "ytsearch25:Djavan"
    assert default._options() == YTDL_ARTIST_OPTS
    assert default._options()["playlistend"] == 25

    custom = ArtistProvider(search_limit=5)
    assert custom._query_for("http://exemplo") == "ytsearch5:http://exemplo"
    assert custom._options() == {**YTDL_ARTIST_OPTS, "playlistend": 5}
    assert YTDL_ARTIST_OPTS["playlistend"] == 25


async def test_fetch_returns_qualified_track_excluding_history_and_current():
    """Validates: Requirements 4.1"""
    extractor = RecordedExtractor(
        {
            "entries": [
                _entry("atual", "Djavan - Atual"),
                _entry("historico", "Djavan - Histórico"),
                _entry("outro", "Outra banda", channel="Outro"),
                _entry("longa", "Djavan - Álbum completo", duration=3600),
                _entry("valida", "Djavan - Oceano"),
            ]
        }
    )
    provider = ArtistProvider(extractor=extractor, rng=random.Random(0))

    result = await provider.fetch_qualified("Djavan", frozenset({"historico"}), "atual")

    assert isinstance(result, ArtistResult)
    assert result.history_reset is False
    assert result.track.video_id == "valida"
    assert result.track.url == "https://www.youtube.com/watch?v=valida"
    assert result.track.origin is TrackOrigin.ARTIST
    assert result.track.artist_query == "Djavan"
    assert extractor.calls == [({**YTDL_ARTIST_OPTS}, "ytsearch25:Djavan")]


async def test_fetch_resets_history_when_all_qualified_are_in_history():
    """Validates: Requirements 4.1"""
    extractor = RecordedExtractor({"entries": [_entry("a", "Djavan - A")]})
    provider = ArtistProvider(extractor=extractor, rng=random.Random(0))

    result = await provider.fetch_qualified("Djavan", frozenset({"a"}), None)

    assert isinstance(result, ArtistResult)
    assert result.history_reset is True
    assert result.track.video_id == "a"


async def test_fetch_times_out_with_slow_extractor():
    """Validates: Requirements 6.2"""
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
    """Validates: Requirements 6.3"""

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
    """Validates: Requirements 6.1"""
    extractor = RecordedExtractor(
        {"entries": [_entry("outro", "Outra banda", channel="Outro"), "lixo"]}
    )
    provider = ArtistProvider(extractor=extractor)

    assert await provider.fetch_qualified("Djavan", frozenset(), None) == NoQualifiedRecommendation()
    assert await ArtistProvider(extractor=RecordedExtractor(None)).fetch_qualified(
        "Djavan", frozenset(), None
    ) == NoQualifiedRecommendation()
