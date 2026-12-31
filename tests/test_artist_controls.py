"""Testes do botão do Modo Artista e do modal de nome do artista."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

import discord
import pytest

from cogs.music import ArtistNameModal, MusicPlayer, PlaybackState, PlayerControls
from conftest import FakeInteraction, FakeMessage


class FakeCog:
    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self.bot = SimpleNamespace(loop=loop)
        self.players: dict[int, MusicPlayer] = {}
        self.persist_calls = 0

    def persist_states(self) -> bool:
        self.persist_calls += 1
        return True


class FailingEditMessage(FakeMessage):
    async def edit(self, **kwargs):
        raise discord.HTTPException(SimpleNamespace(status=500, reason="erro"), "falha injetada")


async def _new_player(fake_guild, fake_text_channel) -> MusicPlayer:
    player = MusicPlayer(FakeCog(asyncio.get_running_loop()), fake_guild, fake_text_channel)
    player.cog.players[player.guild.id] = player
    player._task.cancel()
    await asyncio.gather(player._task, return_exceptions=True)
    return player


def _artist_button(view: PlayerControls) -> discord.ui.Button:
    matches = [child for child in view.children if child.custom_id == "music:artist-mode"]
    assert len(matches) == 1
    return matches[0]


def _with_controls(player: MusicPlayer, message_cls=FakeMessage) -> PlayerControls:
    controls = PlayerControls(player)
    player._now_view = controls
    player._now_msg = message_cls(view=controls)
    return controls


async def _submit(modal: ArtistNameModal, text: str) -> FakeInteraction:
    interaction = FakeInteraction()
    modal.nome._refresh_state(interaction, {"value": text})
    await modal.on_submit(interaction)
    return interaction


def _replies(interaction: FakeInteraction) -> list[tuple[str | None, bool]]:
    return [(m.content, m.ephemeral) for m in interaction.response.messages + interaction.followup.messages]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("enabled", "name", "expected"),
    [
        (False, None, "Modo artista: desligado"),
        (False, "Gusttavo Lima", "Modo artista: desligado"),
        (True, "Gusttavo Lima", "Modo artista: Gusttavo Lima"),
    ],
)
async def test_artist_button_is_on_same_row_with_label_from_state(enabled, name, expected):
    """Validates: Requirements 10.1, 10.2, 10.3"""
    player = SimpleNamespace(state=PlaybackState(artist_mode_enabled=enabled, artist_name=name))

    controls = PlayerControls(player)

    button = _artist_button(controls)
    assert button.label == expected
    assert button.style is discord.ButtonStyle.secondary
    autoplay = next(c for c in controls.children if c.custom_id == "music:autoplay-toggle")
    assert button.row == autoplay.row
    assert len(controls.children) == 5


@pytest.mark.asyncio
async def test_click_while_inactive_opens_modal_prefilled_with_last_artist(fake_guild, fake_text_channel):
    """Validates: Requirements 10.4, 10.5, 10.6"""
    player = await _new_player(fake_guild, fake_text_channel)
    player.state.artist_name = "Marília Mendonça"
    controls = _with_controls(player)
    interaction = FakeInteraction()

    await _artist_button(controls).callback(interaction)

    assert len(interaction.response.modals) == 1
    modal = interaction.response.modals[0]
    assert isinstance(modal, ArtistNameModal)
    assert modal.title == "Modo artista"
    assert modal.nome.label == "Artista"
    assert modal.nome.max_length == 100
    assert modal.nome.required is True
    assert modal.nome.default == "Marília Mendonça"
    assert player.state.artist_mode_enabled is False
    assert interaction.response.messages == []


@pytest.mark.asyncio
async def test_valid_submit_activates_and_replies_ephemerally(fake_guild, fake_text_channel):
    """Validates: Requirements 10.7, 10.8, 10.13"""
    player = await _new_player(fake_guild, fake_text_channel)
    player.state.autoplay_enabled = True
    version = player.state.playback_version
    controls = _with_controls(player)

    interaction = await _submit(ArtistNameModal(player, default=None), "  Gusttavo Lima  ")

    assert player.state.artist_mode_enabled is True
    assert player.state.artist_name == "Gusttavo Lima"
    assert player.state.autoplay_enabled is True
    assert player.state.playback_version == version + 1
    assert player.cog.persist_calls == 1
    assert _replies(interaction) == [("Modo artista ligado: **Gusttavo Lima**.", True)]
    assert _artist_button(controls).label == "Modo artista: Gusttavo Lima"
    assert player._now_msg.edits == [{"view": controls}]


@pytest.mark.asyncio
async def test_blank_submit_reports_error_and_keeps_state(fake_guild, fake_text_channel):
    """Validates: Requirements 10.11"""
    player = await _new_player(fake_guild, fake_text_channel)
    player.state.artist_name = "Anterior"
    version = player.state.playback_version
    _with_controls(player)

    interaction = await _submit(ArtistNameModal(player, default="Anterior"), "    ")

    assert _replies(interaction) == [("Informe o nome de um artista.", True)]
    assert player.state.artist_mode_enabled is False
    assert player.state.artist_name == "Anterior"
    assert player.state.playback_version == version
    assert player.cog.persist_calls == 0
    assert player._now_msg.edits == []


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["disconnected", "no_voice_client", "player_replaced"])
async def test_submit_when_bot_left_voice_reports_error_and_keeps_state(
    fake_guild, fake_text_channel, scenario
):
    """Validates: Requirements 10.12"""
    player = await _new_player(fake_guild, fake_text_channel)
    version = player.state.playback_version
    if scenario == "disconnected":
        fake_guild.voice_client._connected = False
    elif scenario == "no_voice_client":
        fake_guild.voice_client = None
    else:
        player.cog.players[fake_guild.id] = object()

    interaction = await _submit(ArtistNameModal(player, default=None), "Gusttavo Lima")

    assert _replies(interaction) == [("Nao estou em um canal de voz.", True)]
    assert player.state.artist_mode_enabled is False
    assert player.state.artist_name is None
    assert player.state.playback_version == version
    assert player.cog.persist_calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(("autoplay", "label"), [(True, "ligado"), (False, "desligado")])
async def test_click_while_active_deactivates_and_reports_autoplay(
    fake_guild, fake_text_channel, autoplay, label
):
    """Validates: Requirements 10.9, 10.10, 10.13"""
    player = await _new_player(fake_guild, fake_text_channel)
    player.state.autoplay_enabled = autoplay
    await player.activate_artist_mode("Gusttavo Lima")
    controls = _with_controls(player)
    interaction = FakeInteraction()

    await _artist_button(controls).callback(interaction)

    assert interaction.response.deferred is True
    assert interaction.response.modals == []
    assert player.state.artist_mode_enabled is False
    assert player.state.artist_name == "Gusttavo Lima"
    assert player.state.autoplay_enabled is autoplay
    assert _replies(interaction) == [(f"Modo artista desligado. Autoplay: {label}.", True)]
    assert _artist_button(controls).label == "Modo artista: desligado"
    assert player._now_msg.edits == [{"view": controls}]


@pytest.mark.asyncio
async def test_refresh_controls_edits_message_after_activate_deactivate_and_stop(
    fake_guild, fake_text_channel
):
    """Validates: Requirements 10.13"""
    player = await _new_player(fake_guild, fake_text_channel)
    controls = _with_controls(player)
    button = _artist_button(controls)
    labels: list[str] = []

    await player.activate_artist_mode("Gusttavo Lima")
    labels.append(button.label)
    await player.deactivate_artist_mode()
    labels.append(button.label)
    await player.activate_artist_mode("Henrique e Juliano")
    labels.append(button.label)
    await player.stop()
    labels.append(button.label)

    assert labels == [
        "Modo artista: Gusttavo Lima",
        "Modo artista: desligado",
        "Modo artista: Henrique e Juliano",
        "Modo artista: desligado",
    ]
    assert player._now_msg.edits == [{"view": controls}] * 4


@pytest.mark.asyncio
async def test_refresh_controls_without_message_does_nothing(fake_guild, fake_text_channel):
    """Validates: Requirements 10.13"""
    player = await _new_player(fake_guild, fake_text_channel)
    controls = PlayerControls(player)
    player._now_view = controls

    await player.activate_artist_mode("Gusttavo Lima")

    assert player.state.artist_mode_enabled is True


@pytest.mark.asyncio
async def test_failed_edit_logs_warning_and_keeps_artist_mode_change(
    fake_guild, fake_text_channel, caplog
):
    """Validates: Requirements 10.14"""
    player = await _new_player(fake_guild, fake_text_channel)
    _with_controls(player, FailingEditMessage)

    with caplog.at_level(logging.WARNING):
        interaction = await _submit(ArtistNameModal(player, default=None), "Gusttavo Lima")

    assert player.state.artist_mode_enabled is True
    assert player.state.artist_name == "Gusttavo Lima"
    assert _replies(interaction) == [("Modo artista ligado: **Gusttavo Lima**.", True)]
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert any("Modo Artista" in r.getMessage() for r in warnings)

    caplog.clear()
    with caplog.at_level(logging.WARNING):
        await player.deactivate_artist_mode()

    assert player.state.artist_mode_enabled is False
    assert any("Modo Artista" in r.getMessage() for r in caplog.records if r.levelno == logging.WARNING)
