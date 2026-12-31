"""Testes de exemplo da busca e da aceitação de faixas do Modo Artista."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

import pytest

from cogs.music import (
    ArtistDecision,
    ArtistResult,
    NoQualifiedRecommendation,
    RecommendationFailure,
    Track,
    TrackOrigin,
)
from test_music_autoplay_integration import (
    FakeWatchedAudio,
    IntegrationRepository,
    _automatic,
    _explicit,
    _new_player,
    _wait_for,
)

ARTIST = "Gusttavo Lima"
NOT_FOUND = f"Nao encontrei musicas de **{ARTIST}** para continuar. Vou aguardar novas musicas."
FAILED = f"Nao consegui buscar musicas de **{ARTIST}**. Vou aguardar novas musicas."


def _artist(video_id: str, artist: str = ARTIST) -> Track:
    return Track(
        url=f"https://www.youtube.com/watch?v={video_id}",
        title=f"{artist} - {video_id}",
        duration=200,
        origin=TrackOrigin.ARTIST,
        provider="youtube",
        video_id=video_id,
        artist_query=artist,
    )


class FakeArtistProvider:
    """Provider injetado em ``player.artist_provider``; ``gate`` segura a busca."""

    def __init__(self, result: object, *, gate: asyncio.Event | None = None) -> None:
        self.result = result
        self.gate = gate
        self.calls: list[tuple[str, frozenset[str], str | None]] = []
        # Guardado à parte para não mudar o formato das tuplas em ``calls``.
        self.played_songs_calls: list[frozenset[str]] = []

    async def fetch_qualified(
        self,
        artist_name: str,
        history: frozenset[str],
        current_id: str | None,
        *,
        played_songs: frozenset[str] = frozenset(),
    ) -> object:
        self.calls.append((artist_name, history, current_id))
        self.played_songs_calls.append(played_songs)
        if self.gate is not None:
            await self.gate.wait()
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


async def _artist_player(fake_guild, fake_text_channel, provider, *, history=(), run_loop=False):
    player, cog = await _new_player(
        fake_guild, fake_text_channel, IntegrationRepository(), run_loop=run_loop
    )
    player.artist_provider = provider
    player.state.artist_mode_enabled = True
    player.state.artist_name = ARTIST
    player.state.artist_history = set(history)
    return player, cog


def _patch_playback(monkeypatch) -> None:
    monkeypatch.setattr(
        "cogs.music._extract",
        lambda *_args: {"title": "Faixa", "duration": 200, "url": "https://stream.invalid/audio"},
    )
    monkeypatch.setattr("cogs.music.discord.FFmpegPCMAudio", lambda *_args, **_kwargs: object())
    monkeypatch.setattr("cogs.music.WatchedAudio", FakeWatchedAudio)


async def _request(player) -> ArtistDecision:
    action, decision = await player.select_next_action()
    assert action == "recommendation" and isinstance(decision, ArtistDecision)
    assert await player.maybe_request_recommendation(decision) is True
    return decision


async def test_success_registers_pending_artist_track(fake_guild, fake_text_channel):
    track = _artist("art1")
    provider = FakeArtistProvider(ArtistResult(track, history_reset=False))
    player, _ = await _artist_player(fake_guild, fake_text_channel, provider, history={"old1"})

    decision = await _request(player)
    await player.recommendation_task

    assert provider.calls == [(ARTIST, frozenset({"old1"}), None)]
    assert player._pending_automatic == (decision, track)
    assert player.state.artist_history == {"old1"}
    assert player.recommendation_task is None
    assert list(player.explicit_queue) == []
    assert await player.select_next_action() == ("automatic", (decision, track))


async def test_success_plays_artist_track_through_player_loop(fake_guild, fake_text_channel, monkeypatch):
    track = _artist("art1")
    provider = FakeArtistProvider(ArtistResult(track, history_reset=False))
    player, _ = await _artist_player(fake_guild, fake_text_channel, provider, run_loop=True)
    _patch_playback(monkeypatch)

    try:
        await _wait_for(lambda: len(fake_guild.voice_client.play_calls) == 1)

        assert player.current is track
        assert player.state.artist_history == {"art1"}
        assert list(player.explicit_queue) == []
        assert len(provider.calls) == 1
    finally:
        await player.destroy(None)
        await asyncio.gather(player._task, return_exceptions=True)


async def test_history_reset_clears_artist_history_on_accept(fake_guild, fake_text_channel):
    track = _artist("art1")
    provider = FakeArtistProvider(ArtistResult(track, history_reset=True))
    player, _ = await _artist_player(fake_guild, fake_text_channel, provider, history={"art1", "art2"})

    decision = await _request(player)
    await player.recommendation_task

    assert player.state.artist_history == set()
    assert player._pending_automatic == (decision, track)


async def test_accept_rejects_candidates_from_other_origin_name_or_history(fake_guild, fake_text_channel):
    provider = FakeArtistProvider(None, gate=asyncio.Event())
    player, _ = await _artist_player(fake_guild, fake_text_channel, provider, history={"seen1"})
    decision = await _request(player)

    rejected = [
        _automatic("auto1"),
        _explicit("expl1"),
        _artist("other1", artist="Outro artista"),
        replace(_artist("noyt1"), provider="unknown"),
        _artist("seen1"),
    ]
    for candidate in rejected:
        assert await player.accept_recommendation(decision, candidate) is False
    assert player._pending_automatic is None
    assert player.state.artist_history == {"seen1"}

    accepted = _artist("new1")
    assert await player.accept_recommendation(decision, accepted) is True
    assert player._pending_automatic == (decision, accepted)

    provider.gate.set()
    await asyncio.gather(player.recommendation_task, return_exceptions=True)


async def _enqueue(player) -> None:
    await player.enqueue_explicit([_explicit("pedido1")])


async def _switch_artist(player) -> None:
    await player.activate_artist_mode("Outro artista")


async def _deactivate(player) -> None:
    assert await player.deactivate_artist_mode() is True


@pytest.mark.parametrize("mutate", [_enqueue, _switch_artist, _deactivate], ids=["explicit", "outro", "desligado"])
async def test_result_is_discarded_after_state_change_during_fetch(fake_guild, fake_text_channel, mutate):
    track = _artist("art1")
    provider = FakeArtistProvider(ArtistResult(track, history_reset=True), gate=asyncio.Event())
    player, _ = await _artist_player(fake_guild, fake_text_channel, provider, history={"old1"})
    decision = await _request(player)
    task = player.recommendation_task
    await asyncio.sleep(0)  # a busca chega ao provider

    await mutate(player)
    provider.gate.set()
    await asyncio.gather(task, return_exceptions=True)

    assert player._pending_automatic is None
    assert await player.accept_recommendation(decision, track, history_reset=True) is False
    assert player._pending_automatic is None
    assert fake_text_channel.sent_messages == []
    assert player._recommendation_failure_version is None


async def test_at_most_one_artist_fetch_in_progress(fake_guild, fake_text_channel):
    provider = FakeArtistProvider(None, gate=asyncio.Event())
    player, _ = await _artist_player(fake_guild, fake_text_channel, provider)
    decision = await _request(player)
    task = player.recommendation_task
    await asyncio.sleep(0)

    assert await player.maybe_request_recommendation(decision) is False
    assert await player.maybe_request_recommendation() is False
    assert await player.select_next_action() == ("waiting", None)
    assert player.recommendation_task is task
    assert len(provider.calls) == 1

    provider.result = NoQualifiedRecommendation()
    provider.gate.set()
    await task


async def test_player_loop_waits_for_fetch_already_in_slot_and_plays_result(
    fake_guild, fake_text_channel, monkeypatch
):
    """maybe_request devolve False porque outra busca ocupa o slot; o loop não pode perder o wakeup."""
    track = _artist("art1")
    gate = asyncio.Event()
    provider = FakeArtistProvider(ArtistResult(track, history_reset=False), gate=gate)
    player, _ = await _artist_player(fake_guild, fake_text_channel, provider)
    _patch_playback(monkeypatch)
    assert await player.maybe_request_recommendation() is True
    decision = player._recommendation_decision
    await asyncio.sleep(0)

    original = player.select_next_action
    actions: list[str] = []

    async def scripted_select():
        if not actions:
            actions.append("recommendation")
            return "recommendation", decision
        result = await original()
        actions.append(result[0])
        return result

    player.select_next_action = scripted_select  # type: ignore[method-assign]
    loop_task = asyncio.get_running_loop().create_task(player._player_loop())
    player._task = loop_task
    try:
        for _ in range(20):
            await asyncio.sleep(0)
        assert actions == ["recommendation", "waiting"]
        assert len(provider.calls) == 1

        gate.set()
        await _wait_for(lambda: len(fake_guild.voice_client.play_calls) == 1)
        assert actions[-1] == "automatic"
        assert player.current is track
        assert len(provider.calls) == 1
    finally:
        await player.destroy(None)
        await asyncio.gather(loop_task, return_exceptions=True)


@pytest.mark.parametrize(
    ("result", "message"),
    [
        (NoQualifiedRecommendation(), NOT_FOUND),
        (RecommendationFailure("timeout"), FAILED),
        (RecommendationFailure("extractor_error"), FAILED),
        (RuntimeError("falha inesperada"), FAILED),
    ],
    ids=["sem-candidata", "timeout", "extractor", "excecao"],
)
async def test_failure_announces_marks_version_and_keeps_mode(fake_guild, fake_text_channel, result, message):
    provider = FakeArtistProvider(result)
    player, _ = await _artist_player(fake_guild, fake_text_channel, provider)

    await _request(player)
    await player.recommendation_task

    assert [m.content for m in fake_text_channel.sent_messages] == [message]
    assert player._recommendation_failure_version == player.state.playback_version
    assert player.state.artist_mode_enabled is True
    assert player.state.artist_name == ARTIST
    assert player.recommendation_task is None
    assert player._recommendation_decision is None
    assert await player.select_next_action() == ("idle", None)
    assert await player.maybe_request_recommendation() is False
    assert len(provider.calls) == 1
