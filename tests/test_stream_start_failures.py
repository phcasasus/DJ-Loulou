"""Testes de exemplo das falhas de início do stream (bugfix track-start-skip).

Cobrem a corrida entre uma nova Attempt e um skip/stop feito enquanto a extração
dessa Attempt ainda roda (Requirement 3.4), o watchdog de início com e sem pausa
(2.2) e a sequência de faixas automáticas sem áudio (2.5).
"""

from __future__ import annotations

import asyncio
import threading
from collections import deque
from typing import Any

import pytest

import cogs.music as music
from cogs.music import ArtistResult, MusicPlayer, Track
from test_music_autoplay_integration import IntegrationRepository, _new_player
from test_stream_start_preservation import (
    ManualStartAudio,
    _artist,
    _explicit,
    _failure_messages,
    _hold_after_finish,
    _now_playing,
    _shutdown,
    _until,
)


START_FAILURE_STREAK = music.START_FAILURE_STREAK_MAX


class _BlockingSecondExtract:
    """``_extract`` fake que bloqueia a 2ª chamada até o teste liberar.

    Roda em ``asyncio.to_thread``, então o bloqueio usa ``threading.Event``.
    """

    def __init__(self) -> None:
        self.calls = 0
        self.second_entered = threading.Event()
        self.release = threading.Event()

    def __call__(self, _options: dict[str, Any], url: str) -> dict[str, Any]:
        self.calls += 1
        if self.calls == 2:
            self.second_entered.set()
            self.release.wait(timeout=10)
        return {"title": "Faixa", "duration": 180, "url": f"https://stream.invalid/{self.calls}"}


@pytest.fixture
def fake_audio(monkeypatch):
    monkeypatch.setattr(music.discord, "FFmpegPCMAudio", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(music, "STREAM_RETRY_DELAY", 0, raising=False)


@pytest.mark.parametrize("operation", ["skip", "stop"])
async def test_interruption_during_retry_extraction_does_not_play(
    fake_guild, fake_text_channel, monkeypatch, fake_audio, operation: str
):
    """Validates: Requirements 3.4"""
    vc = fake_guild.voice_client
    extract = _BlockingSecondExtract()
    monkeypatch.setattr(music, "_extract", extract)
    monkeypatch.setattr(music, "WatchedAudio", ManualStartAudio)

    player, _ = await _new_player(fake_guild, fake_text_channel, IntegrationRepository())
    player.state.autoplay_enabled = False
    track = _explicit()
    player.explicit_queue.append(track)
    finished = _hold_after_finish(player)
    player._task = asyncio.create_task(player._player_loop())
    try:
        await _until(lambda: len(vc.play_calls) == 1)
        vc.finish()  # 1ª Attempt: o FFmpeg encerra sem entregar áudio

        await asyncio.to_thread(extract.second_entered.wait, 5)
        assert extract.second_entered.is_set()
        if operation == "skip":
            await player.skip()
        else:
            await player.stop()
        extract.release.set()

        await _until(lambda: bool(finished))
        await asyncio.sleep(0.1)

        assert extract.calls == 2
        assert len(vc.play_calls) == 1
        assert vc.is_playing() is False
        assert _failure_messages(fake_text_channel) == []
        assert _now_playing(fake_text_channel) == []
        assert [finished_track for finished_track, _ in finished] == [track]
        assert player.current is None
        assert player._last_finished is None
    finally:
        extract.release.set()
        await _shutdown(player)


class _CountingExtract:
    """Conta chamadas de ``_extract`` e devolve um link novo por chamada.

    O link carrega o ``video_id`` para que a fonte fake decida se entrega áudio.
    """

    def __init__(self, titles: dict[str, str] | None = None) -> None:
        self.titles = titles or {}
        self.calls: list[str] = []

    def __call__(self, _options: dict[str, Any], url: str) -> dict[str, Any]:
        self.calls.append(url)
        video_id = url.rsplit("=", 1)[-1]
        return {
            "title": self.titles.get(url, "Faixa"),
            "duration": 180,
            "url": f"https://stream.invalid/{video_id}/{len(self.calls)}",
        }


async def test_start_timeout_kills_silent_source_and_counts_as_start_failure(
    fake_guild, fake_text_channel, monkeypatch, fake_audio
):
    """Fonte muda que nunca encerra: o watchdog de início a encerra e tenta de novo.

    Validates: Requirements 2.2
    """
    vc = fake_guild.voice_client

    class SilentUntilCleanup(ManualStartAudio):
        """Nunca entrega áudio; só o ``cleanup()`` encerra o FFmpeg."""

        def cleanup(self) -> None:
            super().cleanup()
            vc.finish()

    extract = _CountingExtract()
    monkeypatch.setattr(music, "_extract", extract)
    monkeypatch.setattr(music, "WatchedAudio", SilentUntilCleanup)
    monkeypatch.setattr(music, "STALL_TIMEOUT", 0.2)

    player, _ = await _new_player(fake_guild, fake_text_channel, IntegrationRepository())
    player.state.autoplay_enabled = False
    track = _explicit()
    player.explicit_queue.append(track)
    finished = _hold_after_finish(player)
    player._task = asyncio.create_task(player._player_loop())
    try:
        await _until(lambda: bool(finished))

        assert finished == [(track, "falha_inicio")]
        assert len(extract.calls) == music.STREAM_START_RETRIES + 1
        assert len(vc.play_calls) == music.STREAM_START_RETRIES + 1
        assert all(source.cleaned for source, _ in vc.play_calls)
        assert all(source.audio_started is False for source, _ in vc.play_calls)
        assert _now_playing(fake_text_channel) == []
        assert _failure_messages(fake_text_channel) == ["Nao consegui tocar **Faixa**, pulando."]
        assert player._last_finished is None
    finally:
        await _shutdown(player)


async def test_paused_voice_client_keeps_waiting_for_first_frame(
    fake_guild, fake_text_channel, monkeypatch, fake_audio
):
    """Com o voice client pausado, nenhuma janela de ``STALL_TIMEOUT`` encerra a Attempt.

    Validates: Requirements 2.2
    """
    vc = fake_guild.voice_client
    extract = _CountingExtract()
    monkeypatch.setattr(music, "_extract", extract)
    monkeypatch.setattr(music, "WatchedAudio", ManualStartAudio)
    monkeypatch.setattr(music, "STALL_TIMEOUT", 0.1)

    player, _ = await _new_player(fake_guild, fake_text_channel, IntegrationRepository())
    player.state.autoplay_enabled = False
    track = _explicit()
    player.explicit_queue.append(track)
    finished = _hold_after_finish(player)
    player._task = asyncio.create_task(player._player_loop())
    try:
        await _until(lambda: len(vc.play_calls) == 1)
        vc.pause()
        source = vc.play_calls[0][0]

        await asyncio.sleep(0.6)  # várias janelas de STALL_TIMEOUT

        assert source.cleaned is False
        assert len(extract.calls) == 1
        assert len(vc.play_calls) == 1
        assert finished == []
        assert player.current is track
        assert _failure_messages(fake_text_channel) == []

        # Ao retomar, o First_Frame chega e a faixa é anunciada uma vez.
        vc.resume()
        source.emit_audio()
        await _until(lambda: len(_now_playing(fake_text_channel)) == 1)
        assert len(extract.calls) == 1
    finally:
        await player.destroy(None)
        await asyncio.gather(player._task, return_exceptions=True)


class _ArtistProviderWithHold:
    """Devolve faixas do Modo Artista em ordem; depois delas, bloqueia até ser cancelado."""

    def __init__(self, tracks: list[Track]) -> None:
        self.tracks = deque(tracks)
        self.calls = 0

    async def fetch_qualified(self, artist_name: str, history, current_id, **_: Any) -> object:
        self.calls += 1
        if self.tracks:
            return ArtistResult(self.tracks.popleft(), history_reset=False)
        await asyncio.Event().wait()
        raise AssertionError("inalcançável")


def _artist_tracks(count: int) -> list[Track]:
    return [_artist(f"aespa-{index}", f"aespa 에스파 'Musica {index}' MV") for index in range(1, count + 1)]


def _start_artist_player(monkeypatch, vc, playing_ids: set[str]):
    """Prepara fontes fake: só os vídeos em ``playing_ids`` entregam áudio.

    ``FFmpegPCMAudio`` fake devolve o link de stream, que carrega o ``video_id``.
    Toda Attempt encerra sozinha logo depois do ``vc.play``.
    """
    monkeypatch.setattr(music.discord, "FFmpegPCMAudio", lambda url, **_kwargs: url)

    class ScriptedAudio(ManualStartAudio):
        auto_start = True  # FakeVoiceClient.play chama emit_audio()

        def emit_audio(self) -> None:
            video_id = str(self.original).split("/")[-2]
            if video_id in playing_ids:
                super().emit_audio()
            asyncio.get_running_loop().call_soon(vc.finish)

    monkeypatch.setattr(music, "WatchedAudio", ScriptedAudio)


def _record_finishes(player: MusicPlayer) -> list[tuple[str, str]]:
    finished: list[tuple[str, str]] = []
    original = player._finish_track

    async def recording_finish(track: Track, result: str) -> None:
        finished.append((track.video_id, result))
        await original(track, result)

    player._finish_track = recording_finish  # type: ignore[method-assign]
    return finished


async def test_three_artist_exhausted_starts_stop_continuation(
    fake_guild, fake_text_channel, monkeypatch, fake_audio
):
    """Validates: Requirements 2.5"""
    vc = fake_guild.voice_client
    tracks = _artist_tracks(5)
    extract = _CountingExtract({track.url: track.title for track in tracks})
    monkeypatch.setattr(music, "_extract", extract)
    _start_artist_player(monkeypatch, vc, playing_ids=set())

    player, _ = await _new_player(fake_guild, fake_text_channel, IntegrationRepository())
    player.state.autoplay_enabled = False
    provider = _ArtistProviderWithHold(tracks)
    player.artist_provider = provider
    await player.activate_artist_mode("aespa")
    finished = _record_finishes(player)
    player._task = asyncio.create_task(player._player_loop())
    try:
        await _until(lambda: len(finished) == START_FAILURE_STREAK)
        await asyncio.sleep(0.3)  # tempo de sobra para uma 4ª busca, se houvesse

        assert finished == [(f"aespa-{index}", "falha_inicio") for index in range(1, 4)]
        assert provider.calls == START_FAILURE_STREAK
        assert len(extract.calls) == START_FAILURE_STREAK * (music.STREAM_START_RETRIES + 1)
        assert player._recommendation_failure_version == player.state.playback_version
        assert player._start_failure_streak is None
        assert player.current is None
        assert len(_failure_messages(fake_text_channel)) == START_FAILURE_STREAK
        assert _now_playing(fake_text_channel) == []
    finally:
        await player.destroy(None)
        await asyncio.gather(player._task, return_exceptions=True)


async def test_artist_track_with_audio_resets_start_failure_streak(
    fake_guild, fake_text_channel, monkeypatch, fake_audio
):
    """Falha, falha, toca, falha, falha: o contador recomeça e a continuação segue.

    Validates: Requirements 2.5
    """
    vc = fake_guild.voice_client
    tracks = _artist_tracks(5)
    extract = _CountingExtract({track.url: track.title for track in tracks})
    monkeypatch.setattr(music, "_extract", extract)
    _start_artist_player(monkeypatch, vc, playing_ids={"aespa-3"})

    player, _ = await _new_player(fake_guild, fake_text_channel, IntegrationRepository())
    player.state.autoplay_enabled = False
    provider = _ArtistProviderWithHold(tracks)
    player.artist_provider = provider
    await player.activate_artist_mode("aespa")
    finished = _record_finishes(player)
    player._task = asyncio.create_task(player._player_loop())
    try:
        # A 6ª busca só acontece se a quinta faixa não parou a continuação.
        await _until(lambda: len(finished) == 5 and provider.calls == 6)

        assert finished == [
            ("aespa-1", "falha_inicio"),
            ("aespa-2", "falha_inicio"),
            ("aespa-3", "fim"),
            ("aespa-4", "falha_inicio"),
            ("aespa-5", "falha_inicio"),
        ]
        assert player._recommendation_failure_version is None
        assert player._start_failure_streak == (player.state.playback_version, 2)
        assert len(_now_playing(fake_text_channel)) == 1
        assert len(_failure_messages(fake_text_channel)) == 4
    finally:
        await player.destroy(None)
        await asyncio.gather(player._task, return_exceptions=True)
