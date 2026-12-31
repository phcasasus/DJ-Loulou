"""Testes de exemplo da qualificação em duas etapas do Modo Artista (só músicas)."""

from __future__ import annotations

import pytest

from cogs.music import (
    ARTIST_MATCH_FIELDS,
    ARTIST_VERIFY_FIELDS,
    ARTIST_VERIFY_LIMIT,
    YTDL_ARTIST_VERIFY_OPTS,
    TrackOrigin,
    artist_candidate_matches,
    music_song_candidate,
    verified_artist_track,
)

NEXT_LEVEL_ID = "4TWR90KJl84"
VOGUE_ID = "Vogue123456"
BACK_IN_BLACK_ID = "pAgnJDJN4VA"


def _next_level_info(**overrides) -> dict:
    info = {
        "id": NEXT_LEVEL_ID,
        "title": "Next Level",
        "artists": ["aespa"],
        "channel": "aespa - Topic",
        "duration": 221,
        "live_status": "not_live",
        "is_live": False,
    }
    info.update(overrides)
    return info


def _candidate(video_id: str = NEXT_LEVEL_ID, title: str = "Next Level", artist: str = "aespa"):
    track = music_song_candidate({"id": video_id, "title": title}, artist)
    assert track is not None
    return track


def test_constants():
    assert ARTIST_VERIFY_LIMIT == 4
    assert ARTIST_VERIFY_FIELDS == ("artists", "artist", "creators")
    assert YTDL_ARTIST_VERIFY_OPTS["noplaylist"] is True
    assert "extract_flat" not in YTDL_ARTIST_VERIFY_OPTS
    assert YTDL_ARTIST_VERIFY_OPTS["socket_timeout"] == 15


def test_matches_default_fields_unchanged():
    entry = {"title": "aespa Play Never Have I Ever | Vogue", "channel": "Vogue"}
    assert artist_candidate_matches(entry, "aespa")
    assert artist_candidate_matches(entry, "aespa", ARTIST_MATCH_FIELDS)
    assert not artist_candidate_matches(entry, "aespa", ARTIST_VERIFY_FIELDS)
    assert artist_candidate_matches({"creators": ["aespa"]}, "aespa", ARTIST_VERIFY_FIELDS)


def test_music_song_candidate_flat_entry_without_artist_or_duration():
    track = music_song_candidate(
        {"id": NEXT_LEVEL_ID, "title": " Next Level ", "url": "https://music.youtube.com/watch?v=x"},
        "aespa",
    )
    assert track is not None
    assert track.url == f"https://www.youtube.com/watch?v={NEXT_LEVEL_ID}"
    assert track.title == "Next Level"
    assert track.duration is None
    assert track.origin is TrackOrigin.ARTIST
    assert track.provider == "youtube"
    assert track.artist_query == "aespa"
    assert track.requested_by_id is None and track.requested_by_name is None


@pytest.mark.parametrize(
    "entry",
    [
        {"id": "bad id!", "title": "Next Level"},
        {"id": NEXT_LEVEL_ID, "title": "   "},
        {"id": NEXT_LEVEL_ID, "title": "Next Level", "is_live": True},
        {"id": NEXT_LEVEL_ID, "title": "Next Level", "live_status": "post_live"},
        {"id": NEXT_LEVEL_ID, "title": "Next Level", "duration": 601},
        {"id": NEXT_LEVEL_ID, "title": "Next Level", "duration": True},
        {"id": NEXT_LEVEL_ID, "title": "Next Level", "duration": float("nan")},
    ],
)
def test_music_song_candidate_rejects(entry):
    assert music_song_candidate(entry, "aespa") is None


def test_music_song_candidate_requires_validated_name():
    assert music_song_candidate({"id": NEXT_LEVEL_ID, "title": "Next Level"}, " aespa ") is None


def test_next_level_is_accepted():
    candidate = _candidate()
    track = verified_artist_track(candidate, _next_level_info(), "aespa")
    assert track is not None
    assert track is not candidate
    assert track.url == f"https://www.youtube.com/watch?v={NEXT_LEVEL_ID}"
    assert track.title == "Next Level"
    assert track.duration == 221
    assert track.origin is TrackOrigin.ARTIST
    assert track.artist_query == "aespa"
    assert track.requested_by_id is None and track.requested_by_name is None
    assert candidate.duration is None


def test_vogue_video_is_rejected():
    title = "aespa Play Never Have I Ever | Vogue"
    candidate = _candidate(VOGUE_ID, title)
    info = {"id": VOGUE_ID, "title": title, "channel": "Vogue", "uploader": "Vogue", "duration": 486}
    assert verified_artist_track(candidate, info, "aespa") is None


def test_back_in_black_is_rejected_for_iron():
    candidate = _candidate(BACK_IN_BLACK_ID, "Back In Black", "iron")
    info = {"id": BACK_IN_BLACK_ID, "title": "Back In Black", "artists": ["AC/DC"], "duration": 255}
    assert verified_artist_track(candidate, info, "iron") is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"is_live": True},
        {"live_status": "is_live"},
        {"live_status": "is_upcoming"},
        {"live_status": "post_live"},
        {"duration": None},
        {"duration": 601},
        {"id": "otherVideo1"},
    ],
)
def test_verification_rejects(overrides):
    info = _next_level_info(**overrides)
    if overrides.get("duration", 0) is None:
        del info["duration"]
    assert verified_artist_track(_candidate(), info, "aespa") is None


def test_verification_uses_candidate_title_when_info_title_empty():
    track = verified_artist_track(_candidate(), _next_level_info(title="  "), "aespa")
    assert track is not None and track.title == "Next Level"


def test_verification_accepts_artist_or_creators_and_missing_info_id():
    info = _next_level_info(artists=None, artist="aespa")
    assert verified_artist_track(_candidate(), info, "aespa") is not None
    info = _next_level_info(artists=None, creators=["aespa"])
    del info["id"]
    assert verified_artist_track(_candidate(), info, "aespa") is not None
    assert verified_artist_track(_candidate(), "not a dict", "aespa") is None


async def test_verification_timeout_returns_timeout_failure():
    """Busca rápida e verificação bloqueada esgotam o tempo total (critério 2.5)."""
    import random
    import threading

    from cogs.music import ArtistProvider, RecommendationFailure

    release = threading.Event()
    calls: list[str] = []
    lock = threading.Lock()

    def extractor(options, query):
        with lock:
            calls.append(query)
        if "watch?v=" not in query:
            return {
                "entries": [
                    {
                        "id": NEXT_LEVEL_ID,
                        "title": "Next Level",
                        "url": f"https://music.youtube.com/watch?v={NEXT_LEVEL_ID}",
                    }
                ]
            }
        release.wait(5)
        return _next_level_info()

    provider = ArtistProvider(extractor=extractor, rng=random.Random(0), timeout=0.05)
    try:
        result = await provider.fetch_qualified("aespa", frozenset(), None)
    finally:
        release.set()

    assert result == RecommendationFailure("timeout")
    with lock:
        recorded = list(calls)
    assert len(recorded) == 2
    assert recorded[0].startswith("https://music.youtube.com/search?q=aespa")
    assert recorded[1] == f"https://www.youtube.com/watch?v={NEXT_LEVEL_ID}"
