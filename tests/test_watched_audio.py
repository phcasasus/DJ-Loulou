"""Testes do aviso de primeiro audio (First_Frame) no WatchedAudio real."""

import discord

from cogs.music import WatchedAudio

FRAME = b"\x01\x00" * 1920  # um quadro PCM de 20 ms (3840 bytes)


class ScriptedSource(discord.AudioSource):
    """Fonte que devolve, em ordem, os quadros recebidos e depois bytes vazios."""

    def __init__(self, frames):
        self.frames = list(frames)

    def read(self) -> bytes:
        return self.frames.pop(0) if self.frames else b""

    def is_opus(self) -> bool:
        return False


def test_sem_callback_continua_funcionando():
    audio = WatchedAudio(ScriptedSource([FRAME]), 0.5)
    assert audio.audio_started is False
    assert audio.read()
    assert audio.audio_started is True


def test_leitura_vazia_nao_marca_inicio_nem_chama_callback():
    calls = []
    audio = WatchedAudio(ScriptedSource([b"", b""]), 0.5, on_first_audio=lambda: calls.append(1))
    assert audio.read() == b""
    assert audio.read() == b""
    assert audio.audio_started is False
    assert calls == []


def test_callback_chamado_uma_vez_no_primeiro_quadro():
    calls = []
    audio = WatchedAudio(
        ScriptedSource([b"", FRAME, FRAME, FRAME]), 0.5, on_first_audio=lambda: calls.append(1)
    )
    audio.read()
    assert calls == []
    for _ in range(3):
        assert audio.read()
    assert audio.audio_started is True
    assert calls == [1]


def test_erro_no_callback_nao_interrompe_a_leitura(caplog):
    calls = []

    def boom():
        calls.append(1)
        raise RuntimeError("falhou")

    audio = WatchedAudio(ScriptedSource([FRAME, FRAME]), 0.5, on_first_audio=boom)
    assert audio.read()
    assert audio.read()
    assert audio.audio_started is True
    assert calls == [1]
    assert "primeiro audio" in caplog.text
