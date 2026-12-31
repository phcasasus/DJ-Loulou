"""Exibição do Modo Artista em /queue, /nowplaying e no anúncio "Tocando agora" (Req. 7, 9.3)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from cogs.music import Music, MusicPlayer, Track, TrackOrigin
from conftest import FakeGuild, FakeInteraction, FakeMessage, FakeTextChannel, FakeVoiceClient

ARTIST = "Gusttavo Lima"


class _Cog:
    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self.bot = SimpleNamespace(loop=loop)
        self.players: dict[int, MusicPlayer] = {}

    def persist_states(self) -> bool:
        return True


class _EmbedResponse:
    """Resposta de interação que guarda também o embed enviado."""

    def __init__(self) -> None:
        self.messages: list[FakeMessage] = []

    def is_done(self) -> bool:
        return bool(self.messages)

    async def send_message(self, content: str | None = None, **kwargs: Any) -> FakeMessage:
        message = FakeMessage(
            content=content, embed=kwargs.get("embed"), ephemeral=kwargs.get("ephemeral", False)
        )
        self.messages.append(message)
        return message


def _track(origin: TrackOrigin, *, artist_query: str | None = None) -> Track:
    return Track(
        url="https://www.youtube.com/watch?v=abc123",
        title="Faixa abc123",
        duration=180,
        requested_by_id=1,
        requested_by_name="Ana",
        origin=origin,
        provider="youtube",
        video_id="abc123",
        artist_query=artist_query,
    )


async def _player(*, artist_active: bool) -> MusicPlayer:
    """Player conectado com o loop de reprodução parado; ``artist_name`` sempre preenchido."""
    guild = FakeGuild(voice_client=FakeVoiceClient())
    player = MusicPlayer(_Cog(asyncio.get_running_loop()), guild, FakeTextChannel())
    player._task.cancel()
    await asyncio.gather(player._task, return_exceptions=True)
    player.state.artist_mode_enabled = artist_active
    # Com o modo desligado, o nome fica como Last_Artist_Name e não deve aparecer.
    player.state.artist_name = ARTIST
    return player


def _music_for(player: MusicPlayer) -> tuple[Music, FakeInteraction]:
    music = Music.__new__(Music)
    music.players = {player.guild.id: player}
    interaction = FakeInteraction()
    interaction.guild = player.guild
    interaction.response = _EmbedResponse()
    return music, interaction


def _fields(embed: Any) -> list[tuple[str, str]]:
    return [(field.name, field.value) for field in embed.fields]


async def test_queue_shows_artist_line_below_autoplay_when_active():
    player = await _player(artist_active=True)
    music, interaction = _music_for(player)

    await Music.queue.callback(music, interaction)

    lines = interaction.response.messages[0].embed.description.split("\n")
    assert lines[0] == "Autoplay: ligado"
    assert lines[1] == f"Modo artista: ligado: {ARTIST}"


async def test_queue_omits_artist_line_when_inactive():
    player = await _player(artist_active=False)
    music, interaction = _music_for(player)

    await Music.queue.callback(music, interaction)

    description = interaction.response.messages[0].embed.description
    assert description == "Autoplay: ligado\nFila vazia."
    assert "Modo artista" not in description


async def test_nowplaying_shows_artist_field_and_artist_origin_when_active():
    player = await _player(artist_active=True)
    player.current = _track(TrackOrigin.ARTIST, artist_query=ARTIST)
    music, interaction = _music_for(player)

    await Music.nowplaying.callback(music, interaction)

    fields = _fields(interaction.response.messages[0].embed)
    assert [name for name, _ in fields] == ["Duracao", "Origem", "Autoplay", "Modo artista", "Volume"]
    assert dict(fields)["Origem"] == f"Modo artista: {ARTIST}"
    assert dict(fields)["Modo artista"] == ARTIST


async def test_nowplaying_omits_artist_field_when_inactive():
    player = await _player(artist_active=False)
    player.current = _track(TrackOrigin.EXPLICIT)
    music, interaction = _music_for(player)

    await Music.nowplaying.callback(music, interaction)

    fields = _fields(interaction.response.messages[0].embed)
    assert [name for name, _ in fields] == ["Duracao", "Origem", "Autoplay", "Volume"]


async def test_announce_now_playing_includes_artist_field_when_active():
    player = await _player(artist_active=True)
    track = _track(TrackOrigin.ARTIST, artist_query=ARTIST)

    await player._announce_now_playing(track)

    embed = player.text_channel.sent_messages[-1].embed
    fields = _fields(embed)
    assert [name for name, _ in fields] == ["Duracao", "Origem", "Autoplay", "Modo artista"]
    assert dict(fields)["Origem"] == f"Modo artista: {ARTIST}"
    assert dict(fields)["Modo artista"] == ARTIST
    player._now_view.stop()


async def test_announce_now_playing_omits_artist_field_when_inactive():
    player = await _player(artist_active=False)

    await player._announce_now_playing(_track(TrackOrigin.EXPLICIT))

    fields = _fields(player.text_channel.sent_messages[-1].embed)
    assert [name for name, _ in fields] == ["Duracao", "Origem", "Autoplay"]
    player._now_view.stop()
