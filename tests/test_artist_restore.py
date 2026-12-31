"""Testes de exemplo da gravação e restauração dos campos do Modo Artista."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from cogs.music import Music, MusicPlayer, StateRepository, Track, TrackOrigin
from conftest import FakeTextChannel
from test_music_autoplay_integration import (
    IntegrationRepository,
    RestorableGuild,
    RestorableVoiceChannel,
    RestoreBot,
    RestoreRepository,
    _explicit,
    _new_player,
)


def _artist(video_id: str, artist_name: str = "Gusttavo Lima") -> Track:
    return Track(
        url=f"https://www.youtube.com/watch?v={video_id}",
        title=f"{artist_name} - {video_id}",
        duration=200,
        origin=TrackOrigin.ARTIST,
        provider="youtube",
        video_id=video_id,
        artist_query=artist_name,
    )


def _artist_document(*, with_source: bool) -> dict[str, Any]:
    source = (
        {"video_id": "manual-origem", "webpage_url": "https://www.youtube.com/watch?v=manual-origem"}
        if with_source
        else None
    )
    return {
        "schema_version": StateRepository.SCHEMA_VERSION,
        "guilds": {
            "77": {
                "voice_channel_id": 55,
                "text_channel_id": 56,
                "current": _artist("artista-atual").to_snapshot(),
                "explicit_queue": [_explicit("pedido-pendente").to_snapshot()],
                "autoplay_enabled": False,
                "recommendation_source": source,
                "automatic_history": ["auto-anterior"] if with_source else [],
                "volume": 0.75,
                "loop_mode": "off",
                "artist_mode_enabled": True,
                "artist_name": "Gusttavo Lima",
                "artist_history": ["artista-anterior", "artista-atual"],
            }
        },
    }


async def _restore(monkeypatch, document: dict[str, Any]) -> tuple[Music, FakeTextChannel]:
    async def dormant_loop(self) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr("cogs.music.discord.VoiceChannel", RestorableVoiceChannel)
    monkeypatch.setattr(MusicPlayer, "_player_loop", dormant_loop)

    guild = RestorableGuild()
    voice = RestorableVoiceChannel(guild, [SimpleNamespace(bot=False)])
    text = FakeTextChannel(channel_id=56)
    guild.channels = {55: voice, 56: text}
    music = Music.__new__(Music)
    music.bot = RestoreBot(asyncio.get_running_loop(), guild)
    music.players = {}
    music.state_repository = RestoreRepository(document)
    music.ffmpeg = "ffmpeg"
    await music._restore_states()
    return music, text


async def _cancel(player: MusicPlayer) -> None:
    player._task.cancel()
    await asyncio.gather(player._task, return_exceptions=True)


@pytest.mark.asyncio
async def test_snapshot_includes_artist_fields(fake_guild, fake_text_channel):
    """Validates: Requirements 8.1"""
    player, _ = await _new_player(fake_guild, fake_text_channel, IntegrationRepository())
    player.state.artist_mode_enabled = True
    player.state.artist_name = "Gusttavo Lima"
    player.state.artist_history = {"b-id", "a-id"}

    snapshot = player.snapshot()

    assert snapshot["artist_mode_enabled"] is True
    assert snapshot["artist_name"] == "Gusttavo Lima"
    assert snapshot["artist_history"] == ["a-id", "b-id"]


@pytest.mark.asyncio
async def test_snapshot_with_artist_mode_off_keeps_last_artist_name(fake_guild, fake_text_channel):
    """Validates: Requirements 8.1"""
    player, _ = await _new_player(fake_guild, fake_text_channel, IntegrationRepository())
    player.state.artist_name = "Gusttavo Lima"

    snapshot = player.snapshot()

    assert snapshot["artist_mode_enabled"] is False
    assert snapshot["artist_name"] == "Gusttavo Lima"
    assert snapshot["artist_history"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("with_source", [True, False], ids=["com-source", "sem-source"])
async def test_restore_artist_mode_and_resume_artist_track_outside_explicit_queue(monkeypatch, with_source):
    """Validates: Requirements 8.2, 8.6"""
    music, text = await _restore(monkeypatch, _artist_document(with_source=with_source))
    player = music.players[77]
    try:
        assert player.state.artist_mode_enabled is True
        assert player.state.artist_name == "Gusttavo Lima"
        assert player.state.artist_history == {"artista-anterior", "artista-atual"}

        assert [track.video_id for track in player.explicit_queue] == ["pedido-pendente"]
        assert all(track.origin is TrackOrigin.EXPLICIT for track in player.explicit_queue)
        assert player._pending_automatic is not None
        decision, pending = player._pending_automatic
        assert decision is None
        assert pending.origin is TrackOrigin.ARTIST
        assert pending.video_id == "artista-atual"
        assert pending.artist_query == "Gusttavo Lima"

        assert any("(2 musica(s))" in message for message in _sent_texts(text))
    finally:
        await _cancel(player)


@pytest.mark.asyncio
async def test_restore_with_source_keeps_other_fields(monkeypatch):
    """Validates: Requirements 8.2"""
    music, _ = await _restore(monkeypatch, _artist_document(with_source=True))
    player = music.players[77]
    try:
        assert player.state.autoplay_enabled is False
        assert player.state.automatic_history == {"auto-anterior"}
        assert player.state.volume == 0.75
        assert player.state.loop_mode == "off"
    finally:
        await _cancel(player)


@pytest.mark.asyncio
async def test_restore_legacy_snapshot_leaves_artist_mode_off(monkeypatch):
    """Validates: Requirements 8.3"""
    document = _artist_document(with_source=True)
    snapshot = document["guilds"]["77"]
    for key in ("artist_mode_enabled", "artist_name", "artist_history"):
        del snapshot[key]
    snapshot["current"] = None

    music, _ = await _restore(monkeypatch, document)
    player = music.players[77]
    try:
        assert player.state.artist_mode_enabled is False
        assert player.state.artist_name is None
        assert player.state.artist_history == set()
        assert player._pending_automatic is None
    finally:
        await _cancel(player)


def _sent_texts(channel: FakeTextChannel) -> list[str]:
    return [message.content or "" for message in channel.sent_messages]
