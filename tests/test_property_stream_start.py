"""Testes de propriedade para a falha de início do stream (bugfix track-start-skip).

O player roda o ``_player_loop`` real com dublês de voz, FFmpeg e yt-dlp. Um
condutor encerra cada Attempt sem áudio (sem ``emit_audio()``) ou com áudio
(``emit_audio()`` e depois o fim), simulando o HTTP 403 do YouTube na abertura.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings, strategies as st

import cogs.music as music
from cogs.music import MusicPlayer, Track, TrackOrigin, short_title
from conftest import FakeGuild, FakeMessage, FakeTextChannel, FakeVoiceClient
from test_music_autoplay_integration import FakeWatchedAudio


_ORIGIN = st.sampled_from((TrackOrigin.EXPLICIT, TrackOrigin.AUTOMATIC, TrackOrigin.ARTIST))
_LOOP_MODE = st.sampled_from(("off", "musica", "fila"))
_VIDEO_ID = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789_-", min_size=1, max_size=11)

MAX_ATTEMPTS = 3  # 1 tentativa + STREAM_START_RETRIES (2)
CASE_TIMEOUT = 5.0  # segundos; impede que o teste trave no código atual


class ManualStartAudio(FakeWatchedAudio):
    """Fonte que só entrega o First_Frame quando o condutor chama ``emit_audio()``."""

    auto_start = False


class RecordingTextChannel(FakeTextChannel):
    """Registra se a Attempt mais recente já tinha áudio no momento de cada envio."""

    def __init__(self, voice_client: FakeVoiceClient) -> None:
        super().__init__()
        self.voice_client = voice_client
        self.audio_at_send: list[bool] = []

    async def send(self, content: str | None = None, **kwargs: Any) -> FakeMessage:
        calls = self.voice_client.play_calls
        self.audio_at_send.append(bool(calls) and bool(getattr(calls[-1][0], "audio_started", False)))
        return await super().send(content, **kwargs)


class _Cog:
    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self.bot = SimpleNamespace(loop=loop)
        self.players: dict[int, MusicPlayer] = {}
        self.ffmpeg = "ffmpeg"

    def persist_states(self) -> bool:
        return True


@dataclass
class _Outcome:
    extract_calls: int
    play_calls: int
    now_playing_audio: list[bool]
    failure_messages: list[str]
    results: list[str]
    last_finished: Track | None
    queue: list[Track] = field(default_factory=list)


def _make_track(origin: TrackOrigin, video_id: str) -> Track:
    return Track(
        url=f"https://www.youtube.com/watch?v={video_id}",
        title=f"Faixa {video_id}",
        duration=180,
        requested_by_id=1 if origin is TrackOrigin.EXPLICIT else None,
        requested_by_name="Ana" if origin is TrackOrigin.EXPLICIT else None,
        origin=origin,
        provider="youtube",
        video_id=video_id,
        artist_query="aespa" if origin is TrackOrigin.ARTIST else None,
    )


async def _drive_attempts(vc: FakeVoiceClient, silent_attempts: int, done: asyncio.Event) -> None:
    """As primeiras ``silent_attempts`` Attempts encerram sem áudio; as demais tocam e terminam."""
    handled = 0
    while not done.is_set():
        if len(vc.play_calls) > handled:
            source, _after = vc.play_calls[handled]
            attempt = handled
            handled += 1
            await asyncio.sleep(0)
            if attempt >= silent_attempts:
                source.emit_audio()
                for _ in range(3):
                    await asyncio.sleep(0)
            vc.finish()
        await asyncio.sleep(0.001)


async def _run_case(
    track: Track, loop_mode: str, silent_attempts: int, mp: pytest.MonkeyPatch
) -> _Outcome:
    vc = FakeVoiceClient()
    guild = FakeGuild(voice_client=vc)
    channel = RecordingTextChannel(vc)
    cog = _Cog(asyncio.get_running_loop())
    extract_calls = 0

    def fake_extract(_options: dict[str, Any], _url: str) -> dict[str, Any]:
        nonlocal extract_calls
        extract_calls += 1
        # Cada extração devolve um link de stream novo, como um yt-dlp real.
        return {
            "title": track.title,
            "duration": 180,
            "url": f"https://stream.invalid/{track.video_id}/{extract_calls}",
        }

    mp.setattr(music, "_extract", fake_extract)

    player = MusicPlayer(cog, guild, channel)
    cog.players[guild.id] = player
    player.loop_mode = loop_mode
    player.explicit_queue.append(track)

    done = asyncio.Event()
    results: list[str] = []
    original_finish = player._finish_track

    async def finish_and_hold(finished: Track, result: str) -> None:
        await original_finish(finished, result)
        results.append(result)
        done.set()
        # Segura o loop para que repetição "musica"/"fila" não inicie outra faixa.
        await asyncio.Event().wait()

    player._finish_track = finish_and_hold  # type: ignore[method-assign]
    driver = asyncio.create_task(_drive_attempts(vc, silent_attempts, done))
    try:
        try:
            await asyncio.wait_for(done.wait(), CASE_TIMEOUT)
        except TimeoutError:
            pytest.fail(
                f"A faixa não terminou em {CASE_TIMEOUT}s "
                f"(extract={extract_calls}, play={len(vc.play_calls)})"
            )
        sends = list(zip(channel.sent_messages, channel.audio_at_send))
        return _Outcome(
            extract_calls=extract_calls,
            play_calls=len(vc.play_calls),
            now_playing_audio=[
                had_audio
                for message, had_audio in sends
                if message.embed is not None and getattr(message.embed, "title", None) == "Tocando agora"
            ],
            failure_messages=[
                message.content
                for message, _ in sends
                if message.content and message.content.startswith("Nao consegui tocar")
            ],
            results=results,
            last_finished=player._last_finished,
            queue=list(player.explicit_queue),
        )
    finally:
        done.set()
        driver.cancel()
        player._task.cancel()
        await asyncio.gather(driver, player._task, return_exceptions=True)


# Feature: track-start-skip, Property 1: Falha de início gera nova tentativa e anúncio só com áudio
@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    silent_attempts=st.integers(min_value=0, max_value=MAX_ATTEMPTS),
    origin=_ORIGIN,
    loop_mode=_LOOP_MODE,
    video_id=_VIDEO_ID,
)
def test_start_failure_retries_and_announces_only_with_audio(
    silent_attempts: int, origin: TrackOrigin, loop_mode: str, video_id: str
):
    """**Validates: Requirements 1.1, 1.2, 1.3, 1.4, 2.1, 2.3, 2.4**"""
    track = _make_track(origin, video_id)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(music, "STREAM_RETRY_DELAY", 0, raising=False)
        mp.setattr(music, "STALL_TIMEOUT", 1)
        mp.setattr(music, "WatchedAudio", ManualStartAudio)
        mp.setattr(music.discord, "FFmpegPCMAudio", lambda *_args, **_kwargs: object())
        outcome = asyncio.run(_run_case(track, loop_mode, silent_attempts, mp))

    expected_attempts = min(silent_attempts + 1, MAX_ATTEMPTS)
    assert outcome.extract_calls == expected_attempts, (
        f"_extract chamado {outcome.extract_calls}x, esperado {expected_attempts}x"
    )
    assert outcome.play_calls == expected_attempts, (
        f"vc.play chamado {outcome.play_calls}x, esperado {expected_attempts}x"
    )
    assert all(outcome.now_playing_audio), "'Tocando agora' enviado antes do First_Frame"
    assert outcome.results and len(outcome.results) == 1

    if silent_attempts < MAX_ATTEMPTS:
        assert len(outcome.now_playing_audio) == 1, (
            f"{len(outcome.now_playing_audio)} anúncios 'Tocando agora', esperado 1"
        )
        assert outcome.failure_messages == []
        assert outcome.results == ["fim"]
        assert outcome.last_finished is track
    else:
        assert outcome.now_playing_audio == [], (
            f"{len(outcome.now_playing_audio)} anúncios 'Tocando agora' sem áudio, esperado 0"
        )
        assert outcome.failure_messages == [
            f"Nao consegui tocar **{short_title(track.title)}**, pulando."
        ]
        assert outcome.results == ["falha_inicio"]
        assert outcome.last_finished is None
        assert track not in outcome.queue


# Feature: track-start-skip, Property 6: Faixas que tocam seguem o fluxo atual
@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(origin=_ORIGIN, loop_mode=_LOOP_MODE, video_id=_VIDEO_ID)
def test_track_that_plays_follows_current_flow(origin: TrackOrigin, loop_mode: str, video_id: str):
    """**Validates: Requirements 3.1**"""
    track = _make_track(origin, video_id)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(music, "STREAM_RETRY_DELAY", 0, raising=False)
        mp.setattr(music, "STALL_TIMEOUT", 1)
        mp.setattr(music, "WatchedAudio", ManualStartAudio)
        mp.setattr(music.discord, "FFmpegPCMAudio", lambda *_args, **_kwargs: object())
        outcome = asyncio.run(_run_case(track, loop_mode, 0, mp))

    assert outcome.extract_calls == 1, f"_extract chamado {outcome.extract_calls}x, esperado 1x"
    assert outcome.play_calls == 1, f"vc.play chamado {outcome.play_calls}x, esperado 1x"
    # No código atual o anúncio sai antes do First_Frame; só a contagem é verificada.
    assert len(outcome.now_playing_audio) == 1, (
        f"{len(outcome.now_playing_audio)} anúncios 'Tocando agora', esperado 1"
    )
    assert outcome.failure_messages == []
    assert outcome.results == ["fim"]
    assert outcome.last_finished is track
    if origin is TrackOrigin.EXPLICIT and loop_mode == "fila":
        assert len(outcome.queue) == 1 and outcome.queue[0] is track
    else:
        assert outcome.queue == []
