"""Testes de exemplo da validação persistida do Modo Artista no StateRepository."""

from __future__ import annotations

import pytest

from cogs.music import PersistenceError, StateRepository, Track, TrackOrigin


def _track(*, origin: TrackOrigin, video_id: str, artist_query: str | None = None) -> dict:
    return Track(
        url=f"https://www.youtube.com/watch?v={video_id}",
        title=f"Faixa {video_id}",
        duration=200,
        requested_by_id=42 if origin is TrackOrigin.EXPLICIT else None,
        requested_by_name="Membro" if origin is TrackOrigin.EXPLICIT else None,
        origin=origin,
        provider="youtube",
        video_id=video_id,
        artist_query=artist_query,
    ).to_snapshot()


def _legacy_snapshot() -> dict:
    return {
        "voice_channel_id": 10,
        "text_channel_id": 20,
        "current": _track(origin=TrackOrigin.EXPLICIT, video_id="atual"),
        "explicit_queue": [_track(origin=TrackOrigin.EXPLICIT, video_id="seguinte")],
        "autoplay_enabled": True,
        "recommendation_source": None,
        "automatic_history": [],
        "volume": 0.5,
        "loop_mode": "off",
    }


def _artist_snapshot() -> dict:
    snapshot = _legacy_snapshot()
    snapshot["current"] = _track(origin=TrackOrigin.ARTIST, video_id="abc123", artist_query="Gusttavo Lima")
    snapshot["artist_mode_enabled"] = True
    snapshot["artist_name"] = "Gusttavo Lima"
    snapshot["artist_history"] = ["abc123"]
    return snapshot


def _document(snapshot: dict) -> dict:
    return {"schema_version": StateRepository.SCHEMA_VERSION, "guilds": {"123": snapshot}}


def test_legacy_snapshot_is_accepted_and_normalized_with_artist_mode_off():
    """Validates: Requirements 8.3"""
    validated = StateRepository.validate(_document(_legacy_snapshot()))["guilds"]["123"]

    assert validated["artist_mode_enabled"] is False
    assert validated["artist_name"] is None
    assert validated["artist_history"] == []
    assert {key: validated[key] for key in _legacy_snapshot()} == {
        **_legacy_snapshot(),
        "volume": 0.5,
    }
    assert "artist_query" not in validated["current"]


def test_snapshot_with_artist_fields_is_accepted_and_preserved():
    """Validates: Requirements 8.1"""
    document = _document(_artist_snapshot())

    validated = StateRepository.validate(document)
    snapshot = validated["guilds"]["123"]

    assert snapshot["artist_mode_enabled"] is True
    assert snapshot["artist_name"] == "Gusttavo Lima"
    assert snapshot["artist_history"] == ["abc123"]
    assert snapshot["current"]["origin"] == "artist"
    assert snapshot["current"]["artist_query"] == "Gusttavo Lima"
    assert StateRepository.validate(validated) == validated


def test_inactive_mode_keeps_last_artist_name():
    """Validates: Requirements 8.1"""
    snapshot = _legacy_snapshot()
    snapshot.update(artist_mode_enabled=False, artist_name="Anitta", artist_history=[])

    validated = StateRepository.validate(_document(snapshot))["guilds"]["123"]

    assert validated["artist_mode_enabled"] is False
    assert validated["artist_name"] == "Anitta"


@pytest.mark.parametrize("missing", ["artist_mode_enabled", "artist_name", "artist_history"])
def test_partial_artist_field_set_is_rejected(missing: str):
    """Validates: Requirements 8.1"""
    snapshot = _artist_snapshot()
    del snapshot[missing]

    with pytest.raises(PersistenceError):
        StateRepository.validate(_document(snapshot))


@pytest.mark.parametrize("name", [None, "", "   ", " Gusttavo Lima ", "x" * 101])
def test_active_mode_without_valid_name_is_rejected(name: str | None):
    """Validates: Requirements 8.4, 8.8"""
    snapshot = _artist_snapshot()
    snapshot["artist_name"] = name

    with pytest.raises(PersistenceError):
        StateRepository.validate(_document(snapshot))


@pytest.mark.parametrize("history", [["abc123", "abc123"], ["abc123", ""], ["  "]])
def test_artist_history_with_duplicate_or_empty_ids_is_rejected(history: list[str]):
    """Validates: Requirements 8.5"""
    snapshot = _artist_snapshot()
    snapshot["artist_history"] = history

    with pytest.raises(PersistenceError):
        StateRepository.validate(_document(snapshot))


def test_non_empty_history_with_inactive_mode_is_rejected():
    """Validates: Requirements 8.5"""
    snapshot = _artist_snapshot()
    snapshot["current"] = _track(origin=TrackOrigin.EXPLICIT, video_id="atual")
    snapshot["artist_mode_enabled"] = False

    with pytest.raises(PersistenceError):
        StateRepository.validate(_document(snapshot))


def test_artist_track_without_artist_query_is_rejected():
    """Validates: Requirements 8.3"""
    snapshot = _artist_snapshot()
    snapshot["current"] = _track(origin=TrackOrigin.ARTIST, video_id="abc123")

    with pytest.raises(PersistenceError, match="artist_query"):
        StateRepository.validate(_document(snapshot))


def test_artist_query_on_explicit_track_is_rejected():
    """Validates: Requirements 8.3"""
    snapshot = _artist_snapshot()
    snapshot["explicit_queue"] = [
        _track(origin=TrackOrigin.EXPLICIT, video_id="seguinte", artist_query="Gusttavo Lima")
    ]

    with pytest.raises(PersistenceError, match="artist_query"):
        StateRepository.validate(_document(snapshot))


def test_artist_track_in_explicit_queue_is_rejected():
    """Validates: Requirements 8.3"""
    snapshot = _artist_snapshot()
    snapshot["explicit_queue"] = [
        _track(origin=TrackOrigin.ARTIST, video_id="outra", artist_query="Gusttavo Lima")
    ]

    with pytest.raises(PersistenceError):
        StateRepository.validate(_document(snapshot))
