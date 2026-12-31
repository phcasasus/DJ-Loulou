"""Testes de exemplo da ativação e desativação do Modo Artista no MusicPlayer."""

from __future__ import annotations

import asyncio

import pytest

from cogs.music import PlayerControls, Track, TrackOrigin, YouTubeSource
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
