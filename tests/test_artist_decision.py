"""Testes de exemplo da decisão do Modo Artista na seleção da próxima faixa."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from types import SimpleNamespace

from cogs.music import (
    ArtistDecision,
    MusicPlayer,
    RecommendationDecision,
    Track,
    TrackOrigin,
    YouTubeSource,
)
from conftest import FakeGuild, FakeTextChannel, FakeVoiceClient


class _Cog:
    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self.bot = SimpleNamespace(loop=loop)

    def persist_states(self) -> bool:
        return True


_SOURCE = YouTubeSource(video_id="source1", webpage_url="https://www.youtube.com/watch?v=source1")


def _explicit(video_id: str) -> Track:
    return Track(
        url=f"https://www.youtube.com/watch?v={video_id}",
        title=f"Faixa {video_id}",
        duration=180,
        origin=TrackOrigin.EXPLICIT,
        provider="youtube",
        video_id=video_id,
    )


async def _player(*, artist: str | None = "Gusttavo Lima", autoplay: bool = True) -> MusicPlayer:
    """Player conectado, sem faixa atual, com o loop de reprodução parado."""
    player = MusicPlayer(
        _Cog(asyncio.get_running_loop()), FakeGuild(voice_client=FakeVoiceClient()), FakeTextChannel()
    )
    player._task.cancel()
    await asyncio.gather(player._task, return_exceptions=True)
    player.state.autoplay_enabled = autoplay
    player.state.recommendation_source = _SOURCE
    if artist is not None:
        player.state.artist_mode_enabled = True
        player.state.artist_name = artist
    return player


async def test_active_mode_selects_artist_decision_not_recommendation():
    player = await _player()

    action, payload = await player.select_next_action()

    assert action == "recommendation"
    assert payload == ArtistDecision(
        artist_name="Gusttavo Lima", loop_mode="off", playback_version=player.state.playback_version
    )
    assert not isinstance(payload, RecommendationDecision)


async def test_active_mode_with_autoplay_off_still_selects_artist_decision():
    player = await _player(autoplay=False)

    action, payload = await player.select_next_action()

    assert action == "recommendation"
    assert isinstance(payload, ArtistDecision)


async def test_loop_mode_other_than_off_blocks_artist_decision():
    for mode in ("musica", "fila"):
        player = await _player()
        player.loop_mode = mode

        assert await player.select_next_action() == ("idle", None)
        assert player._new_artist_decision_locked() is None


async def test_explicit_queue_has_priority_over_artist_mode():
    player = await _player()
    queued = _explicit("queued1")
    player.explicit_queue.append(queued)

    assert player._new_artist_decision_locked() is None
    assert await player.select_next_action() == ("explicit", queued)


async def test_failure_version_blocks_new_artist_decision():
    player = await _player()
    player._recommendation_failure_version = player.state.playback_version

    assert await player.select_next_action() == ("idle", None)

    player.state.playback_version += 1
    action, payload = await player.select_next_action()
    assert action == "recommendation"
    assert isinstance(payload, ArtistDecision)


async def test_inactive_mode_selects_recommendation_decision_as_before():
    player = await _player(artist=None)
    player.state.artist_name = "Ultimo artista"  # Last_Artist_Name não liga o modo

    action, payload = await player.select_next_action()

    assert action == "recommendation"
    assert payload == RecommendationDecision(
        source=_SOURCE,
        autoplay_enabled=True,
        explicit_queue_empty=True,
        loop_mode="off",
        playback_version=player.state.playback_version,
    )
    assert player._new_artist_decision_locked() is None


async def test_decision_valid_rejects_recommendation_decision_while_artist_mode_active():
    player = await _player(artist=None)
    decision = player._new_recommendation_decision_locked()
    assert decision is not None and player._decision_valid_locked(decision)

    player.state.artist_mode_enabled = True
    player.state.artist_name = "Gusttavo Lima"

    assert player._decision_valid_locked(decision) is False
    assert await player.maybe_request_recommendation(decision) is False
    assert player.recommendation_task is None


async def test_decision_valid_checks_artist_name_and_version():
    player = await _player()
    decision = player._new_artist_decision_locked()
    assert decision is not None
    assert player._decision_valid_locked(decision) is True

    assert player._decision_valid_locked(replace(decision, artist_name="Outro artista")) is False
    assert player._decision_valid_locked(replace(decision, playback_version=decision.playback_version + 1)) is False

    player.state.artist_mode_enabled = False
    assert player._decision_valid_locked(decision) is False


class _PendingArtistProvider:
    """Busca do artista que nunca termina durante o teste."""

    def __init__(self) -> None:
        self.calls = 0

    async def fetch_qualified(self, *_args, **_kwargs):
        self.calls += 1
        await asyncio.Event().wait()


async def test_player_loop_waits_instead_of_spinning_on_artist_decision():
    """Com a busca do artista em andamento, o loop aguarda wakeup em vez de reselecionar."""
    player = await _player()
    provider = _PendingArtistProvider()
    player.artist_provider = provider
    calls = 0
    original = player.select_next_action

    async def counting_select():
        nonlocal calls
        calls += 1
        return await original()

    player.select_next_action = counting_select  # type: ignore[method-assign]
    task = asyncio.get_running_loop().create_task(player._player_loop())
    try:
        for _ in range(50):
            await asyncio.sleep(0)
        # "recommendation" inicia a busca; a seleção seguinte devolve "waiting" e o
        # loop passa a aguardar o wakeup.
        assert calls == 2
        assert not task.done()
        assert player.recommendation_task is not None
        assert provider.calls == 1
    finally:
        task.cancel()
        fetch = player.recommendation_task
        if fetch is not None:
            fetch.cancel()
        await asyncio.gather(task, *([fetch] if fetch is not None else []), return_exceptions=True)
