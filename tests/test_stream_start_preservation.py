"""Testes de exemplo de preservação do bugfix track-start-skip.

Devem passar antes e depois da correção da falha de início do stream: cobrem o
watchdog de silêncio depois do áudio (3.2), a reconexão de live (3.3), skip,
stop e destroy antes do First_Frame (3.4) e o formato do ``snapshot()`` (3.8).
A falha de ``_extract`` (3.5) já é coberta por ``tests/test_music_player_autoplay.py``.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import Any, Callable

import pytest

import cogs.music as music
from cogs.music import ArtistResult, MusicPlayer, NoQualifiedRecommendation, Track, TrackOrigin
from conftest import FakeTextChannel
from test_music_autoplay_integration import FakeWatchedAudio, IntegrationRepository, _new_player


SNAPSHOT_KEYS = {
    "voice_channel_id",
    "text_channel_id",
    "current",
    "explicit_queue",
    "autoplay_enabled",
    "recommendation_source",
    "automatic_history",
    "volume",
    "loop_mode",
    "artist_mode_enabled",
    "artist_name",
    "artist_history",
}


class ManualStartAudio(FakeWatchedAudio):
    """Fonte que só entrega o First_Frame quando o teste chama ``emit_audio()``."""

    auto_start = False


class _Recorder:
    """Conta chamadas de ``_extract`` e devolve um link de stream novo a cada uma."""

    def __init__(self, *, title: str = "Faixa", is_live: bool = False) -> None:
        self.title = title
        self.is_live = is_live
        self.calls = 0

    def __call__(self, _options: dict[str, Any], url: str) -> dict[str, Any]:
        self.calls += 1
        return {
            "title": self.title,
            "duration": None if self.is_live else 180,
            "is_live": self.is_live,
            "url": f"https://stream.invalid/{self.calls}",
        }


def _explicit(video_id: str = "pedido-01") -> Track:
    return Track(
        url=f"https://www.youtube.com/watch?v={video_id}",
        title="Faixa",
        duration=180,
        requested_by_id=1,
        requested_by_name="Ana",
        origin=TrackOrigin.EXPLICIT,
        provider="youtube",
        video_id=video_id,
    )


def _artist(video_id: str, title: str) -> Track:
    return Track(
        url=f"https://www.youtube.com/watch?v={video_id}",
        title=title,
        duration=180,
        origin=TrackOrigin.ARTIST,
        provider="youtube",
        video_id=video_id,
        artist_query="aespa",
    )


async def _until(predicate: Callable[[], bool], *, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("A condição assíncrona não foi atingida.")
        await asyncio.sleep(0.01)


def _now_playing(channel: FakeTextChannel) -> list[Any]:
    return [
        message
        for message in channel.sent_messages
        if message.embed is not None and getattr(message.embed, "title", None) == "Tocando agora"
    ]


def _failure_messages(channel: FakeTextChannel) -> list[str]:
    return [
        message.content
        for message in channel.sent_messages
        if message.content and message.content.startswith("Nao consegui tocar")
    ]


def _hold_after_finish(player: MusicPlayer) -> list[tuple[Track, str]]:
    """Registra cada ``_finish_track`` e segura o loop para não iniciar outra faixa."""
    finished: list[tuple[Track, str]] = []
    original = player._finish_track

    async def finish_and_hold(track: Track, result: str) -> None:
        await original(track, result)
        finished.append((track, result))
        await asyncio.Event().wait()

    player._finish_track = finish_and_hold  # type: ignore[method-assign]
    return finished


async def _shutdown(player: MusicPlayer) -> None:
    player._task.cancel()
    await asyncio.gather(player._task, return_exceptions=True)


@pytest.fixture
def fake_audio(monkeypatch):
    monkeypatch.setattr(music.discord, "FFmpegPCMAudio", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(music, "STREAM_RETRY_DELAY", 0, raising=False)


async def test_silence_after_audio_returns_stalled_without_new_attempt(
    fake_guild, fake_text_channel, monkeypatch, fake_audio
):
    """Validates: Requirements 3.2"""
    vc = fake_guild.voice_client

    class MuteAfterAudio(FakeWatchedAudio):
        """Entrega o First_Frame no ``play`` e fica muda; ``cleanup()`` encerra o FFmpeg."""

        def cleanup(self) -> None:
            super().cleanup()
            vc.finish()

    extract = _Recorder()
    monkeypatch.setattr(music, "_extract", extract)
    monkeypatch.setattr(music, "WatchedAudio", MuteAfterAudio)
    monkeypatch.setattr(music, "STALL_TIMEOUT", 0.2)

    player, _ = await _new_player(fake_guild, fake_text_channel, IntegrationRepository())
    player.state.autoplay_enabled = False
    track = _explicit()
    player.explicit_queue.append(track)
    finished = _hold_after_finish(player)
    player._task = asyncio.create_task(player._player_loop())
    try:
        await _until(lambda: bool(finished))
        await asyncio.sleep(0.1)

        assert finished == [(track, "travou")]
        assert extract.calls == 1
        assert len(vc.play_calls) == 1
        assert vc.play_calls[0][0].cleaned is True
        assert len(_now_playing(fake_text_channel)) == 1
        assert _failure_messages(fake_text_channel) == []
        assert player._last_finished is track
    finally:
        await _shutdown(player)


async def test_live_that_played_reconnects_without_new_announcement(
    fake_guild, fake_text_channel, monkeypatch, fake_audio
):
    """Validates: Requirements 3.3"""
    vc = fake_guild.voice_client
    extract = _Recorder(title="Live de teste", is_live=True)
    monkeypatch.setattr(music, "_extract", extract)
    monkeypatch.setattr(music, "WatchedAudio", FakeWatchedAudio)

    player, _ = await _new_player(fake_guild, fake_text_channel, IntegrationRepository())
    player.state.autoplay_enabled = False
    track = _explicit("live-01")
    player.explicit_queue.append(track)
    finished = _hold_after_finish(player)

    announce_flags: list[bool] = []
    original_play_track = player._play_track

    async def recording_play_track(played: Track, anunciar: bool, decision=None, **kwargs: Any) -> str:
        announce_flags.append(anunciar)
        return await original_play_track(played, anunciar, decision, **kwargs)

    player._play_track = recording_play_track  # type: ignore[method-assign]
    player._task = asyncio.create_task(player._player_loop())
    try:
        await _until(lambda: len(vc.play_calls) == 1 and vc.is_playing())
        assert vc.play_calls[0][0].audio_started is True
        vc.finish()  # a live entregou áudio e caiu sozinha

        # A reconexão espera 2 s antes da primeira nova tentativa.
        await _until(lambda: len(vc.play_calls) == 2 and vc.is_playing(), timeout=6.0)
        assert vc.play_calls[1][0].audio_started is True
        await player.skip()
        await _until(lambda: bool(finished))

        assert extract.calls >= 2
        assert announce_flags[0] is True
        assert announce_flags[1:] and all(flag is False for flag in announce_flags[1:])
        assert len(_now_playing(fake_text_channel)) == 1
        assert _failure_messages(fake_text_channel) == []
    finally:
        await _shutdown(player)


@pytest.mark.parametrize("operation", ["skip", "stop", "destroy"])
async def test_interruption_before_first_frame_does_not_retry(
    fake_guild, fake_text_channel, monkeypatch, fake_audio, operation: str
):
    """Validates: Requirements 3.4"""
    vc = fake_guild.voice_client
    extract = _Recorder()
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
        assert vc.play_calls[0][0].audio_started is False

        if operation == "skip":
            await player.skip()
        elif operation == "stop":
            await player.stop()
        else:
            await player.destroy(None)

        # Tempo de sobra para uma nova Attempt aparecer, se o player tentasse de novo.
        await asyncio.sleep(0.3)

        assert extract.calls == 1
        assert len(vc.play_calls) == 1
        assert _failure_messages(fake_text_channel) == []
        assert player._last_finished is None
        if operation != "destroy":
            assert [finished_track for finished_track, _ in finished] == [track]
    finally:
        await _shutdown(player)


class _SequentialArtistProvider:
    """Devolve as faixas do Modo Artista em ordem e depois nenhuma candidata."""

    def __init__(self, tracks: list[Track]) -> None:
        self.tracks = deque(tracks)

    async def fetch_qualified(self, artist_name: str, history, current_id, **_: Any) -> object:
        if self.tracks:
            return ArtistResult(self.tracks.popleft(), history_reset=False)
        return NoQualifiedRecommendation()


async def test_snapshot_keys_unchanged_after_artist_tracks(
    fake_guild, fake_text_channel, monkeypatch, fake_audio
):
    """Validates: Requirements 3.8"""
    vc = fake_guild.voice_client
    tracks = [
        _artist("aespa-nl", "aespa 에스파 'Next Level' MV"),
        _artist("aespa-wda", "aespa 에스파 'WDA (Whole Different Animal) (Feat. G-DRAGON)' MV"),
    ]
    titles = {track.url: track.title for track in tracks}
    extract_calls: list[str] = []

    def extract(_options: dict[str, Any], url: str) -> dict[str, Any]:
        extract_calls.append(url)
        return {"title": titles[url], "duration": 180, "url": f"https://stream.invalid/{len(extract_calls)}"}

    monkeypatch.setattr(music, "_extract", extract)
    monkeypatch.setattr(music, "WatchedAudio", FakeWatchedAudio)

    player, _ = await _new_player(fake_guild, fake_text_channel, IntegrationRepository())
    player.state.autoplay_enabled = False
    player.artist_provider = _SequentialArtistProvider(tracks)
    await player.activate_artist_mode("aespa")
    player._task = asyncio.create_task(player._player_loop())
    try:
        await _until(lambda: len(vc.play_calls) == 1 and player.current is tracks[0])
        vc.finish()
        await _until(lambda: len(vc.play_calls) == 2 and player.current is tracks[1])

        snapshot = player.snapshot()
        assert snapshot is not None
        assert set(snapshot) == SNAPSHOT_KEYS
        assert snapshot["artist_mode_enabled"] is True
        assert snapshot["artist_name"] == "aespa"
        assert snapshot["artist_history"] == ["aespa-nl", "aespa-wda"]
    finally:
        await player.destroy(None)
        await asyncio.gather(player._task, return_exceptions=True)
