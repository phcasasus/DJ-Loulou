"""Testes de exemplo da ativação e desativação do Modo Artista no MusicPlayer."""

from __future__ import annotations

import asyncio

import pytest

from cogs.music import ArtistResult, PlayerControls, Track, TrackOrigin, YouTubeSource
from conftest import FakeMessage
from test_music_autoplay_integration import IntegrationRepository, _automatic, _new_player


SOURCE = YouTubeSource("origem", "https://www.youtube.com/watch?v=origem")


def _artist(video_id: str, name: str = "Gusttavo Lima") -> Track:
    return Track(
        url=f"https://www.youtube.com/watch?v={video_id}",
        title=f"{name} - {video_id}",
        duration=200,
        origin=TrackOrigin.ARTIST,
        provider="youtube",
        video_id=video_id,
        artist_query=name,
    )


def _autoplay_context(player) -> tuple:
    return (
        player.state.autoplay_enabled,
        player.state.recommendation_source,
        frozenset(player.state.automatic_history),
    )


async def _player_with_autoplay_context(fake_guild, fake_text_channel):
    player, cog = await _new_player(fake_guild, fake_text_channel, IntegrationRepository())
    player.state.autoplay_enabled = False
    player.state.recommendation_source = SOURCE
    player.state.automatic_history.update({"auto-1", "auto-2"})
    return player, cog


@pytest.mark.asyncio
async def test_activate_sets_mode_and_keeps_autoplay_context(fake_guild, fake_text_channel):
    """Validates: Requirements 1.1, 1.2, 1.10, 3.9"""
    player, cog = await _player_with_autoplay_context(fake_guild, fake_text_channel)
    player.state.artist_history.add("velho")
    player._recommendation_failure_version = player.state.playback_version
    before_version = player.state.playback_version
    before_autoplay = _autoplay_context(player)
    player._wakeup.clear()

    await player.activate_artist_mode("Gusttavo Lima")

    assert player.state.artist_mode_enabled is True
    assert player.state.artist_name == "Gusttavo Lima"
    assert player.state.artist_history == set()
    assert player.state.playback_version == before_version + 1
    assert player._recommendation_failure_version is None
    assert player._wakeup.is_set()
    assert cog.persist_calls == 1
    assert _autoplay_context(player) == before_autoplay


@pytest.mark.asyncio
async def test_activate_invalidates_pending_search_and_result(fake_guild, fake_text_channel):
    """Validates: Requirements 1.1"""
    player, _ = await _player_with_autoplay_context(fake_guild, fake_text_channel)
    pending = asyncio.get_running_loop().create_future()
    task = asyncio.ensure_future(pending)
    player.recommendation_task = task
    player._pending_automatic = (object(), _automatic("pendente"))

    await player.activate_artist_mode("Anitta")
    await asyncio.gather(task, return_exceptions=True)

    assert task.cancelled()
    assert player._pending_automatic is None
    assert player._recommendation_decision is None


@pytest.mark.asyncio
async def test_activate_with_other_artist_replaces_name_and_clears_history(fake_guild, fake_text_channel):
    """Validates: Requirements 1.2, 1.5, 1.10"""
    player, _ = await _player_with_autoplay_context(fake_guild, fake_text_channel)
    await player.activate_artist_mode("Gusttavo Lima")
    player.state.artist_history.update({"a1", "a2"})
    version = player.state.playback_version

    await player.activate_artist_mode("Marília Mendonça")

    assert player.state.artist_mode_enabled is True
    assert player.state.artist_name == "Marília Mendonça"
    assert player.state.artist_history == set()
    assert player.state.playback_version == version + 1


@pytest.mark.asyncio
async def test_activate_does_not_interrupt_current_track(fake_guild, fake_text_channel):
    """Validates: Requirements 1.1, 3.9"""
    player, _ = await _player_with_autoplay_context(fake_guild, fake_text_channel)
    current = _automatic("tocando")
    player.current = current

    await player.activate_artist_mode("Gusttavo Lima")

    assert player.current is current
    assert fake_guild.voice_client.stop_calls == 0


@pytest.mark.asyncio
async def test_deactivate_when_inactive_returns_false_without_changes(fake_guild, fake_text_channel):
    """Validates: Requirements 2.1"""
    player, cog = await _player_with_autoplay_context(fake_guild, fake_text_channel)
    player.state.artist_name = "Anitta"
    version = player.state.playback_version
    player._wakeup.clear()

    assert await player.deactivate_artist_mode() is False

    assert player.state.artist_mode_enabled is False
    assert player.state.artist_name == "Anitta"
    assert player.state.playback_version == version
    assert not player._wakeup.is_set()
    assert cog.persist_calls == 0


@pytest.mark.asyncio
async def test_deactivate_keeps_name_and_autoplay_and_current_track(fake_guild, fake_text_channel):
    """Validates: Requirements 2.1, 2.2, 2.7, 9.2"""
    player, cog = await _player_with_autoplay_context(fake_guild, fake_text_channel)
    await player.activate_artist_mode("Gusttavo Lima")
    current = _artist("tocando")
    player.current = current
    player.state.artist_history.add("tocando")
    player._recommendation_failure_version = player.state.playback_version
    version = player.state.playback_version
    before_autoplay = _autoplay_context(player)
    player._wakeup.clear()

    assert await player.deactivate_artist_mode() is True

    assert player.state.artist_mode_enabled is False
    assert player.state.artist_name == "Gusttavo Lima"
    assert player.state.artist_history == set()
    assert player.state.playback_version == version + 1
    assert player._recommendation_failure_version is None
    assert player._wakeup.is_set()
    assert cog.persist_calls == 2
    assert _autoplay_context(player) == before_autoplay
    assert player.current is current
    assert fake_guild.voice_client.stop_calls == 0


@pytest.mark.asyncio
async def test_stop_turns_artist_mode_off_and_keeps_name(fake_guild, fake_text_channel):
    """Validates: Requirements 2.5, 9.2"""
    player, cog = await _player_with_autoplay_context(fake_guild, fake_text_channel)
    await player.activate_artist_mode("Gusttavo Lima")
    player.state.artist_history.add("a1")
    autoplay_enabled = player.state.autoplay_enabled

    await player.stop()

    assert player.state.artist_mode_enabled is False
    assert player.state.artist_name == "Gusttavo Lima"
    assert player.state.artist_history == set()
    assert player.state.autoplay_enabled == autoplay_enabled
    assert cog.persist_calls == 2


@pytest.mark.asyncio
async def test_destroy_turns_artist_mode_off_and_keeps_name(fake_guild, fake_text_channel):
    """Validates: Requirements 2.6, 9.2"""
    player, cog = await _player_with_autoplay_context(fake_guild, fake_text_channel)
    await player.activate_artist_mode("Gusttavo Lima")
    player.state.artist_history.add("a1")
    autoplay_enabled = player.state.autoplay_enabled

    await player.destroy(None)

    assert player.state.artist_mode_enabled is False
    assert player.state.artist_name == "Gusttavo Lima"
    assert player.state.artist_history == set()
    assert player.state.autoplay_enabled == autoplay_enabled
    assert fake_guild.id not in cog.players


PLAYED_SONG_KEYS = {"wda", "next level"}


async def _clear_by_stop(player) -> None:
    await player.activate_artist_mode("Gusttavo Lima")
    player._artist_song_keys.update(PLAYED_SONG_KEYS)
    await player.stop()


async def _clear_by_activate(player) -> None:
    player._artist_song_keys.update(PLAYED_SONG_KEYS)
    await player.activate_artist_mode("Gusttavo Lima")


async def _clear_by_deactivate(player) -> None:
    await player.activate_artist_mode("Gusttavo Lima")
    player._artist_song_keys.update(PLAYED_SONG_KEYS)
    assert await player.deactivate_artist_mode() is True


async def _clear_by_destroy(player) -> None:
    await player.activate_artist_mode("Gusttavo Lima")
    player._artist_song_keys.update(PLAYED_SONG_KEYS)
    await player.destroy(None)


async def _clear_by_history_reset(player) -> None:
    from test_artist_fetch import ARTIST, FakeArtistProvider, _request

    track = _artist("art1", ARTIST)
    player.artist_provider = FakeArtistProvider(ArtistResult(track, history_reset=True))
    player.state.artist_mode_enabled = True
    player.state.artist_name = ARTIST
    player.state.artist_history = {"art1", "art2"}
    player._artist_song_keys.update(PLAYED_SONG_KEYS)
    decision = await _request(player)
    await player.recommendation_task
    assert player._pending_automatic == (decision, track)
    assert player.state.artist_history == set()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operation",
    [_clear_by_stop, _clear_by_activate, _clear_by_deactivate, _clear_by_destroy, _clear_by_history_reset],
    ids=["stop", "activate", "deactivate", "destroy", "history_reset"],
)
async def test_operations_clear_played_song_keys(fake_guild, fake_text_channel, operation):
    """Validates: Requirements 2.8 (bugfix track-start-skip)"""
    player, _ = await _player_with_autoplay_context(fake_guild, fake_text_channel)

    await operation(player)

    assert player._artist_song_keys == set()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("delivers_audio", "expected_result", "expected_keys"),
    [(False, "falha_inicio", set()), (True, "fim", {"next level"})],
    ids=["start_failure", "first_frame"],
)
async def test_song_key_registered_only_after_first_frame(
    fake_guild, fake_text_channel, monkeypatch, delivers_audio, expected_result, expected_keys
):
    """Validates: Requirements 2.8 (bugfix track-start-skip)"""
    import cogs.music as music
    from test_stream_start_failures import (
        _ArtistProviderWithHold,
        _CountingExtract,
        _record_finishes,
        _start_artist_player,
    )
    from test_stream_start_preservation import _artist as _aespa, _until

    monkeypatch.setattr(music, "STREAM_RETRY_DELAY", 0, raising=False)
    vc = fake_guild.voice_client
    track = _aespa("aespa-nl", "aespa 에스파 'Next Level' MV")
    extract = _CountingExtract({track.url: track.title})
    monkeypatch.setattr(music, "_extract", extract)
    _start_artist_player(monkeypatch, vc, playing_ids={"aespa-nl"} if delivers_audio else set())

    player, _ = await _new_player(fake_guild, fake_text_channel, IntegrationRepository())
    player.state.autoplay_enabled = False
    player.artist_provider = _ArtistProviderWithHold([track])
    await player.activate_artist_mode("aespa")
    finished = _record_finishes(player)
    player._task = asyncio.create_task(player._player_loop())
    try:
        await _until(lambda: len(finished) == 1)

        assert finished == [("aespa-nl", expected_result)]
        expected_attempts = 1 if delivers_audio else music.STREAM_START_RETRIES + 1
        assert len(extract.calls) == expected_attempts
        assert player._artist_song_keys == expected_keys
    finally:
        await player.destroy(None)
        await asyncio.gather(player._task, return_exceptions=True)


@pytest.mark.asyncio
async def test_refresh_controls_is_safe_with_and_without_message(fake_guild, fake_text_channel):
    """Validates: Requirements 1.1, 2.1"""
    player, _ = await _player_with_autoplay_context(fake_guild, fake_text_channel)

    await player.refresh_controls()

    controls = PlayerControls(player)
    message = FakeMessage(view=controls)
    player._now_view = controls
    player._now_msg = message
    await player.activate_artist_mode("Gusttavo Lima")
    await player.deactivate_artist_mode()

    assert player.state.artist_mode_enabled is False
