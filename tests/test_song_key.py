"""Testes de exemplo da Song_Key (tarefa 5.1 da spec track-start-skip)."""

from __future__ import annotations

import pytest

from cogs.music import SONG_VERSION_MARKERS, normalize_name, song_key


# Títulos do print do relato (31/12/2026), artista "aespa".
@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("aespa 에스파 'Next Level' MV", "next level"),
        ("aespa 에스파 'WDA (Whole Different Animal) (Feat. G-DRAGON)' MV", "wda"),
        ("aespa - WDA(Whole Different Animal)(Feat.G-DRAGON)(2026 뮤직뱅크 글로벌 페스티벌)", "wda"),
        ("aespa 에스파 'WDA (Whole Different Animal) (Feat. G-DRAGON)' Performance Video", "wda"),
        # Título truncado: "…" e parêntese aberto sem fechamento no fim.
        ("aespa - WDA(Whole Different Animal)(Feat.G-DRAGON)(2026 뮤직뱅…", "wda"),
    ],
)
def test_song_key_of_reported_titles(title, expected):
    assert song_key(title, "aespa") == expected


def test_versions_of_wda_share_the_key_and_differ_from_next_level():
    wda_titles = [
        "aespa 에스파 'WDA (Whole Different Animal) (Feat. G-DRAGON)' MV",
        "aespa - WDA(Whole Different Animal)(Feat.G-DRAGON)(2026 뮤직뱅크 글로벌 페스티벌)",
        "aespa 에스파 'WDA (Whole Different Animal) (Feat. G-DRAGON)' Performance Video",
    ]
    keys = {song_key(title, "aespa") for title in wda_titles}
    assert keys == {"wda"}
    assert song_key("aespa 에스파 'Next Level' MV", "aespa") not in keys


@pytest.mark.parametrize(
    "title",
    [
        "Artista - Don't Stop (Official Audio)",
        "Artista 'Don't Stop' MV",
        "Don't Stop - Artista (Official Audio)",
    ],
)
def test_apostrophe_inside_word_does_not_cut_the_title(title):
    # O passo 7 mantém só caracteres de palavra e espaços; a apóstrofe sai sem
    # deixar espaço.
    assert song_key(title, "Artista") == "dont stop"


@pytest.mark.parametrize(
    "title",
    ["aespa Official MV", "aespa - Official Music Video", "Lyric Video", "aespa", ""],
)
def test_title_with_only_artist_and_markers_has_no_key(title):
    assert song_key(title, "aespa") is None


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("aespa 에스파 'Next Level' MV", "next level"),
        ("Next Level (Official Audio)", "next level"),
        ("Official MV", None),
    ],
)
def test_song_key_without_artist_name(title, expected):
    assert song_key(title, None) == expected


def test_artist_name_is_removed_only_as_whole_word():
    # "aespa" não pode ser cortado de dentro de outra palavra.
    assert song_key("aespa - Aespanol Song", "aespa") == "aespanol song"


def test_song_after_separator_and_artist_after_song():
    assert song_key("Next Level - aespa (Official Audio)", "aespa") == "next level"
    assert song_key("aespa Supernova Official Music Video", "aespa") == "supernova"


def test_unparenthesized_featuring_is_removed():
    assert song_key("aespa - WDA feat. G-DRAGON", "aespa") == "wda"


def test_markers_are_normalized():
    assert all(marker == normalize_name(marker) for marker in SONG_VERSION_MARKERS)
