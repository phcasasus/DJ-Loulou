"""Testes de exemplo das funções puras de seleção do Modo Artista."""

from __future__ import annotations

import random

import pytest

from cogs.music import (
    TrackOrigin,
    artist_candidate_matches,
    normalize_name,
    qualified_artist_track,
    select_artist_candidate,
)

ARTIST = "Gusttavo Lima"


def _entry(video_id: str = "abc123DEF45", **overrides) -> dict:
    entry = {
        "id": video_id,
        "title": "Gusttavo Lima - Balada",
        "channel": "Som Livre",
        "duration": 210,
    }
    entry.update(overrides)
    return entry


# --- artist_candidate_matches ------------------------------------------------


@pytest.mark.parametrize("field", ["artist", "creator", "channel", "uploader", "title"])
def test_matches_on_each_string_field(field):
    entry = {field: "Ao vivo com GUSTTÁVO   lima"}
    assert artist_candidate_matches(entry, normalize_name(ARTIST))


def test_matches_artists_list_and_ignores_non_strings():
    assert artist_candidate_matches({"artists": [None, 3, "Gusttavo Lima"]}, normalize_name(ARTIST))
    assert not artist_candidate_matches({"artists": [None, 3, "Outro"]}, normalize_name(ARTIST))


def test_no_match_without_name_in_fields():
    entry = {"title": "Outra música", "channel": "Som Livre", "description": "Gusttavo Lima"}
    assert not artist_candidate_matches(entry, normalize_name(ARTIST))


def test_empty_normalized_artist_never_matches():
    assert not artist_candidate_matches({"title": "qualquer coisa"}, "")


# --- qualified_artist_track --------------------------------------------------


def test_builds_artist_track_with_canonical_url():
    track = qualified_artist_track(
        _entry(url="https://rr1---sn.googlevideo.com/stream", webpage_url="https://x.test/"), ARTIST
    )
    assert track is not None
    assert track.url == "https://www.youtube.com/watch?v=abc123DEF45"
    assert track.provider == "youtube"
    assert track.video_id == "abc123DEF45"
    assert track.origin is TrackOrigin.ARTIST
    assert track.artist_query == ARTIST
    assert track.requested_by_id is None and track.requested_by_name is None
    assert track.duration == 210
    assert track.title == "Gusttavo Lima - Balada"
    assert track.is_live is False


def test_accepts_video_id_key():
    entry = _entry()
    entry["video_id"] = entry.pop("id")
    assert qualified_artist_track(entry, ARTIST).video_id == "abc123DEF45"


@pytest.mark.parametrize("video_id", [None, "", "  ", "id com espaço", "a/b", 123])
def test_rejects_invalid_ids(video_id):
    assert qualified_artist_track(_entry(video_id=video_id), ARTIST) is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"is_live": True},
        {"live_status": "is_live"},
        {"live_status": "is_upcoming"},
        {"live_status": "post_live"},
    ],
)
def test_rejects_live_entries(overrides):
    assert qualified_artist_track(_entry(**overrides), ARTIST) is None


def test_accepts_not_live_status():
    assert qualified_artist_track(_entry(live_status="not_live", is_live=False), ARTIST) is not None


@pytest.mark.parametrize(
    "duration", [None, True, False, -1, 601, 600.5, float("nan"), float("inf"), "200"]
)
def test_rejects_unknown_or_out_of_range_duration(duration):
    assert qualified_artist_track(_entry(duration=duration), ARTIST) is None


@pytest.mark.parametrize("duration, expected", [(0, 0), (600, 600), (212.9, 212), (600.0, 600)])
def test_accepts_duration_limits_and_finite_floats(duration, expected):
    assert qualified_artist_track(_entry(duration=duration), ARTIST).duration == expected


@pytest.mark.parametrize("title", [None, "", "   "])
def test_rejects_missing_title(title):
    assert qualified_artist_track(_entry(title=title, channel=ARTIST), ARTIST) is None


def test_rejects_when_name_does_not_match():
    entry = _entry(title="Outra música", channel="Som Livre")
    assert qualified_artist_track(entry, ARTIST) is None


def test_name_comparison_ignores_case_accents_and_spaces():
    entry = _entry(title="Show", channel="GUSTTÁVO   LIMA oficial")
    assert qualified_artist_track(entry, "gusttavo lima") is not None


def test_rejects_unvalidated_artist_name():
    assert qualified_artist_track(_entry(), "  Gusttavo Lima ") is None
    assert qualified_artist_track(_entry(), "") is None


# --- select_artist_candidate -------------------------------------------------


def test_selects_only_from_available_candidates():
    entries = [_entry("aaa"), _entry("bbb"), _entry("ccc")]
    for seed in range(20):
        track, reset = select_artist_candidate(
            entries, ARTIST, frozenset({"aaa"}), "bbb", random.Random(seed)
        )
        assert track.video_id == "ccc"
        assert reset is False


def test_random_choice_varies_between_available_candidates():
    entries = [_entry("aaa"), _entry("bbb"), _entry("ccc")]
    chosen = {
        select_artist_candidate(entries, ARTIST, frozenset(), None, random.Random(seed))[0].video_id
        for seed in range(50)
    }
    assert chosen == {"aaa", "bbb", "ccc"}


def test_history_reset_when_all_qualified_are_in_history():
    entries = [_entry("aaa"), _entry("bbb"), _entry("ccc")]
    track, reset = select_artist_candidate(
        entries, ARTIST, frozenset({"aaa", "bbb", "ccc"}), "ccc", random.Random(1)
    )
    assert reset is True
    assert track.video_id in {"aaa", "bbb"}


def test_current_id_is_never_selected_even_on_reset():
    entries = [_entry("aaa")]
    assert select_artist_candidate(entries, ARTIST, frozenset({"aaa"}), "aaa", random.Random(0)) == (
        None,
        False,
    )


def test_duplicate_ids_count_once():
    entries = [_entry("aaa"), _entry("aaa", title="Gusttavo Lima - outra versão"), _entry("bbb")]

    class RecordingRandom(random.Random):
        def choice(self, seq):
            self.seen = list(seq)
            return seq[0]

    rng = RecordingRandom(0)
    track, reset = select_artist_candidate(entries, ARTIST, frozenset(), None, rng)
    assert [t.video_id for t in rng.seen] == ["aaa", "bbb"]
    assert track.title == "Gusttavo Lima - Balada"
    assert reset is False


def test_returns_none_without_qualified_candidates():
    entries = [_entry("aaa", duration=None), _entry("bbb", title="Outro artista", channel="X"), "lixo"]
    assert select_artist_candidate(entries, ARTIST, frozenset(), None, random.Random(0)) == (
        None,
        False,
    )
    assert select_artist_candidate([], ARTIST, frozenset(), None, random.Random(0)) == (None, False)
