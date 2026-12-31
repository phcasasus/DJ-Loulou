"""Testes unitários de validação, normalização e formatação do Modo Artista."""

import pytest

from cogs.music import (
    ARTIST_BUTTON_LABEL_MAX,
    PlaybackState,
    Track,
    TrackOrigin,
    fmt_artist_button_label,
    fmt_artist_mode,
    fmt_track_origin,
    normalize_name,
    validate_artist_name,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Gusttavo Lima", "Gusttavo Lima"),
        ("  Gusttavo Lima  ", "Gusttavo Lima"),
        ("a", "a"),
        ("x" * 100, "x" * 100),
        ("  " + "x" * 100 + "  ", "x" * 100),
        ("x" * 101, None),
        ("", None),
        ("   \t ", None),
        (None, None),
    ],
)
def test_validate_artist_name(raw, expected):
    """Validates: Requirements 1.7, 1.8"""
    assert validate_artist_name(raw) == expected


def test_normalize_name_ignores_case_accents_and_repeated_spaces():
    """Validates: Requirements 4.5"""
    assert normalize_name("  Zezé   Di  CAMARGO ") == "zeze di camargo"
    assert normalize_name("Zeze\u0301 Di Camargo") == normalize_name("Zezé Di Camargo")
    assert normalize_name("STRAßE") == "strasse"
    assert normalize_name("") == ""


def test_normalize_name_is_idempotent_for_all_code_points():
    """Validates: Requirements 4.5"""
    for code in range(0x110000):
        if 0xD800 <= code <= 0xDFFF:
            continue
        once = normalize_name(chr(code))
        assert normalize_name(once) == once, hex(code)


def test_fmt_artist_mode():
    """Validates: Requirements 7.1"""
    assert fmt_artist_mode(PlaybackState()) == "desligado"
    assert fmt_artist_mode(PlaybackState(artist_name="Anitta")) == "desligado"
    assert (
        fmt_artist_mode(PlaybackState(artist_mode_enabled=True, artist_name="Anitta"))
        == "ligado: Anitta"
    )


def test_fmt_artist_button_label_off_and_short_name():
    """Validates: Requirements 10.2, 10.3"""
    assert fmt_artist_button_label(False, None) == "Modo artista: desligado"
    assert fmt_artist_button_label(False, "Anitta") == "Modo artista: desligado"
    assert fmt_artist_button_label(True, "Anitta") == "Modo artista: Anitta"


def test_fmt_artist_button_label_fits_exactly_and_truncates():
    """Validates: Requirements 10.3"""
    fits = "x" * (ARTIST_BUTTON_LABEL_MAX - len("Modo artista: "))
    assert fmt_artist_button_label(True, fits) == "Modo artista: " + fits

    label = fmt_artist_button_label(True, "y" * 100)
    assert len(label) == ARTIST_BUTTON_LABEL_MAX
    assert label.startswith("Modo artista: y")
    assert label.endswith("...")


def test_fmt_track_origin_artist_and_existing_branches():
    """Validates: Requirements 7.4"""
    artist = Track(
        url="https://www.youtube.com/watch?v=abc",
        title="Song",
        duration=200,
        origin=TrackOrigin.ARTIST,
        artist_query="Gusttavo Lima",
    )
    automatic = Track(url="u", title="t", duration=1, origin=TrackOrigin.AUTOMATIC)
    explicit = Track(url="u", title="t", duration=1, requested_by_name="Ana")

    assert fmt_track_origin(artist) == "Modo artista: Gusttavo Lima"
    assert fmt_track_origin(automatic) == "Recomendação automática"
    assert fmt_track_origin(explicit) == "solicitação de Ana"
