"""Testes de exemplo do início e do fim de faixas no Modo Artista."""

from __future__ import annotations

import pytest

from cogs.music import Track, TrackOrigin, YouTubeSource
from test_music_autoplay_integration import IntegrationRepository, _automatic, _explicit, _new_player


def _artist(video_id: str, artist: str = "Gusttavo Lima") -> Track:
    return Track(
        url=f"https://www.youtube.com/watch?v={video_id}",
        title=f"{artist} - {video_id}",
        duration=200,
        origin=TrackOrigin.ARTIST,
        provider="youtube",
        video_id=video_id,
        artist_query=artist,
    )


def _enable_artist_mode(player, name: str = "Gusttavo Lima", history: set[str] | None = None) -> None:
    player.state.artist_mode_enabled = True
    player.state.artist_name = name
    player.state.artist_history = set(history or set())


@pytest.mark.asyncio
async def test_artist_track_start_adds_id_without_touching_autoplay_context(fake_guild, fake_text_channel):
    player, _ = await _new_player(fake_guild, fake_text_channel, IntegrationRepository())
    _enable_artist_mode(player, history={"old"})
    source = YouTubeSource(video_id="seed", webpage_url="https://www.youtube.com/watch?v=seed")
    player.state.recommendation_source = source
    player.state.automatic_history = {"auto1"}
    player._recommendation_decision = object()
    version = player.state.playback_version

    track = _artist("art1")
    async with player.lock:
        await player._mark_track_started_locked(track)

    assert player.current is track
    assert player.state.artist_history == {"old", "art1"}
    assert player._recommendation_decision is None
    assert player.state.recommendation_source == source
    assert player.state.automatic_history == {"auto1"}
    assert player.state.playback_version == version


@pytest.mark.asyncio
@pytest.mark.parametrize("make_track", [_explicit, _automatic], ids=["explicit", "automatic"])
async def test_explicit_and_automatic_start_keep_artist_fields(fake_guild, fake_text_channel, make_track):
    player, _ = await _new_player(fake_guild, fake_text_channel, IntegrationRepository())
    _enable_artist_mode(player, history={"art1"})

    async with player.lock:
        await player._mark_track_started_locked(make_track("vid1"))

    assert player.state.artist_mode_enabled is True
    assert player.state.artist_name == "Gusttavo Lima"
    assert player.state.artist_history == {"art1"}


@pytest.mark.asyncio
async def test_automatic_start_still_updates_automatic_history(fake_guild, fake_text_channel):
    player, _ = await _new_player(fake_guild, fake_text_channel, IntegrationRepository())
    version = player.state.playback_version

    async with player.lock:
        await player._mark_track_started_locked(_automatic("auto2"))

    assert player.state.automatic_history == {"auto2"}
    assert player.state.artist_history == set()
    assert player.state.playback_version == version


@pytest.mark.asyncio
async def test_artist_track_error_marks_failure_version(fake_guild, fake_text_channel):
    player, _ = await _new_player(fake_guild, fake_text_channel, IntegrationRepository())
    _enable_artist_mode(player)
    track = _artist("art1")
    async with player.lock:
        await player._mark_track_started_locked(track)

    await player._finish_track(track, "erro")

    assert player.current is None
    assert player._recommendation_failure_version == player.state.playback_version


@pytest.mark.asyncio
async def test_artist_track_with_queue_loop_stays_out_of_explicit_queue(fake_guild, fake_text_channel):
    player, _ = await _new_player(fake_guild, fake_text_channel, IntegrationRepository())
    _enable_artist_mode(player)
    player.loop_mode = "fila"
    track = _artist("art1")
    async with player.lock:
        await player._mark_track_started_locked(track)

    await player._finish_track(track, "fim")

    assert list(player.explicit_queue) == []
    assert player._recommendation_failure_version is None
