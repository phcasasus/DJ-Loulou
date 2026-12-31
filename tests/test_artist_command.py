"""Testes de exemplo do comando /artista chamando o callback com fakes locais."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from cogs.music import Music, MusicPlayer

from conftest import FakeInteraction, FakeTextChannel, FakeVoiceChannel, FakeVoiceClient


class RecordingRepository:
    """Repositório falso: registra publicações sem acessar o disco."""

    def __init__(self) -> None:
        self.published: list[dict[str, Any]] = []

    def serialize(self, players: dict[int, MusicPlayer]) -> dict[str, Any]:
        return {"guilds": {str(gid): p.state.artist_name for gid, p in players.items()}}

    def publish(self, document: dict[str, Any]) -> None:
        self.published.append(document)


class ConnectableVoiceChannel(FakeVoiceChannel):
    """Canal de voz que registra connect e instala um voice client na guild."""

    def __init__(self, guild: SimpleNamespace, channel_id: int = 10) -> None:
        super().__init__(id=channel_id)
        self.guild = guild
        self.connect_calls: list[bool] = []

    async def connect(self, *, self_deaf: bool) -> FakeVoiceClient:
        self.connect_calls.append(self_deaf)
        self.guild.voice_client = FakeVoiceClient(channel=self)
        return self.guild.voice_client


def _music() -> Music:
    music = Music.__new__(Music)
    music.bot = SimpleNamespace(loop=asyncio.get_running_loop())
    music.players = {}
    music.state_repository = RecordingRepository()
    music.ffmpeg = "ffmpeg"
    return music


def _interaction(guild: Any, *, voice_channel: Any | None = None) -> FakeInteraction:
    interaction = FakeInteraction()
    interaction.guild = guild
    interaction.channel = FakeTextChannel()
    interaction.user = SimpleNamespace(
        id=1,
        display_name="Ana",
        voice=SimpleNamespace(channel=voice_channel) if voice_channel is not None else None,
    )
    return interaction


async def _stopped_player(music: Music, guild: Any) -> MusicPlayer:
    player = MusicPlayer(music, guild, FakeTextChannel())
    player._task.cancel()
    await asyncio.gather(player._task, return_exceptions=True)
    music.players[guild.id] = player
    return player


async def _cancel_players(music: Music) -> None:
    tasks = [player._task for player in music.players.values()]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


def _only_response(interaction: FakeInteraction):
    assert len(interaction.response.messages) == 1
    assert interaction.followup.messages == []
    return interaction.response.messages[0]


async def test_artista_outside_guild_replies_ephemeral():
    """Validates: Requirements 1.9"""
    music = _music()
    interaction = _interaction(None)

    await Music.artista.callback(music, interaction, "Marília Mendonça")

    message = _only_response(interaction)
    assert message.content == "Use este comando dentro do servidor."
    assert message.ephemeral is True
    assert music.players == {}


async def test_artista_without_voice_replies_ephemeral_and_keeps_state():
    """Validates: Requirements 1.6"""
    music = _music()
    guild = SimpleNamespace(id=30, voice_client=None)
    interaction = _interaction(guild)

    await Music.artista.callback(music, interaction, "Marília Mendonça")

    message = _only_response(interaction)
    assert message.content == "Entre em um canal de voz primeiro."
    assert message.ephemeral is True
    assert music.players == {}
    assert interaction.response.deferred is False


async def test_artista_name_too_long_replies_ephemeral_without_connecting():
    """Validates: Requirements 1.8"""
    music = _music()
    guild = SimpleNamespace(id=30, voice_client=None)
    voice_channel = ConnectableVoiceChannel(guild)
    player = await _stopped_player(music, guild)
    interaction = _interaction(guild, voice_channel=voice_channel)

    await Music.artista.callback(music, interaction, "a" * 101)

    message = _only_response(interaction)
    assert message.content == "O nome do artista pode ter no maximo 100 caracteres."
    assert message.ephemeral is True
    assert voice_channel.connect_calls == []
    assert player.state.artist_mode_enabled is False
    assert player.state.artist_name is None
    assert music.state_repository.published == []


async def test_artista_activation_connects_and_activates_player():
    """Validates: Requirements 1.1, 1.3, 1.4"""
    music = _music()
    guild = SimpleNamespace(id=30, voice_client=None)
    voice_channel = ConnectableVoiceChannel(guild)
    interaction = _interaction(guild, voice_channel=voice_channel)

    try:
        await Music.artista.callback(music, interaction, "  Henrique e Juliano  ")

        assert voice_channel.connect_calls == [True]
        assert guild.voice_client is not None and guild.voice_client.channel is voice_channel
        assert interaction.response.deferred is True
        player = music.players[guild.id]
        assert player.text_channel is interaction.channel
        assert player.state.artist_mode_enabled is True
        assert player.state.artist_name == "Henrique e Juliano"
        assert player.state.artist_history == set()
        assert [m.content for m in interaction.followup.messages] == [
            "Modo artista ligado: **Henrique e Juliano**. Quando a fila acabar, so toco musicas desse artista."
        ]
        assert interaction.followup.messages[0].ephemeral is False
        assert music.state_repository.published
    finally:
        await _cancel_players(music)


async def test_artista_activation_moves_bot_to_member_channel():
    """Validates: Requirements 1.3"""
    music = _music()
    other_channel = FakeVoiceChannel(id=99)
    moves: list[Any] = []
    vc = FakeVoiceClient(channel=other_channel)

    async def move_to(channel: Any) -> None:
        moves.append(channel)
        vc.channel = channel

    vc.move_to = move_to
    guild = SimpleNamespace(id=30, voice_client=vc)
    voice_channel = ConnectableVoiceChannel(guild)
    player = await _stopped_player(music, guild)
    interaction = _interaction(guild, voice_channel=voice_channel)

    await Music.artista.callback(music, interaction, "Ana Castela")

    assert moves == [voice_channel]
    assert voice_channel.connect_calls == []
    assert player.state.artist_mode_enabled is True
    assert player.state.artist_name == "Ana Castela"


@pytest.mark.parametrize("autoplay, label", [(True, "ligado"), (False, "desligado")])
@pytest.mark.parametrize("nome", [None, "", "   "], ids=["sem-nome", "vazio", "espacos"])
async def test_artista_without_name_deactivates_and_reports_autoplay(autoplay, label, nome):
    """Validates: Requirements 1.7, 2.1, 2.3"""
    music = _music()
    guild = SimpleNamespace(id=30, voice_client=None)
    player = await _stopped_player(music, guild)
    player.state.autoplay_enabled = autoplay
    player.state.artist_mode_enabled = True
    player.state.artist_name = "Ana Castela"
    player.state.artist_history = {"abc12345678"}
    interaction = _interaction(guild)

    await Music.artista.callback(music, interaction, nome)

    message = _only_response(interaction)
    assert message.content == f"Modo artista desligado. Autoplay: {label}."
    assert message.ephemeral is False
    assert player.state.artist_mode_enabled is False
    assert player.state.artist_history == set()
    assert player.state.autoplay_enabled is autoplay


@pytest.mark.parametrize("has_player", [False, True], ids=["sem-player", "modo-inativo"])
async def test_artista_without_name_when_already_off_replies_ephemeral(has_player):
    """Validates: Requirements 2.4"""
    music = _music()
    guild = SimpleNamespace(id=30, voice_client=None)
    player = await _stopped_player(music, guild) if has_player else None
    interaction = _interaction(guild)

    await Music.artista.callback(music, interaction, None)

    message = _only_response(interaction)
    assert message.content == "O modo artista ja esta desligado."
    assert message.ephemeral is True
    assert music.state_repository.published == []
    if player is not None:
        assert player.state.artist_mode_enabled is False
    else:
        assert music.players == {}


def test_artista_is_registered_as_app_command():
    """Validates: Requirements 7.5"""
    music = Music.__new__(Music)
    commands = {cmd.name: cmd for cmd in music.get_app_commands()}

    assert "artista" in commands
    assert commands["artista"].description == (
        "Toca so musicas de um artista quando a fila acabar; sem nome, desliga o modo"
    )
    nome = commands["artista"]._params["nome"]
    assert nome.required is False
