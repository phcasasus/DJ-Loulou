"""Testes baseados em propriedades da Song_Key no Modo Artista.

As estratégias geram entradas no formato do ``extract_flat`` do yt-dlp com várias
versões (MV, Performance Video, stage, lyric...) da mesma música. A Song_Key
esperada de cada entrada é conhecida por construção: o nome da música ``s`` é
gerado com um alfabeto restrito e aplicado a um modelo de título, então a chave
esperada é ``normalize_name(s)``. Assim os testes não dependem de ``song_key``.

Propriedades deste arquivo:
- Property 2: Modo Artista prefere músicas não tocadas (exploração, tarefa 2.2)
- Property 3: Fallback para outra versão sem reiniciar o histórico (tarefa 5.5)
- Property 4: Seleção sem conflito de Song_Key é igual à atual (preservação, tarefa 3.1)
- Property 5: Song_Key ignora as marcações de versão (tarefa 5.2)
"""

from __future__ import annotations

import random
from dataclasses import dataclass

from hypothesis import given, settings, strategies as st

from cogs.music import (
    Track,
    normalize_name,
    qualified_artist_track,
    select_artist_candidate,
    song_key,
)


# --- Modelos de título (Property 5 do design) --------------------------------

# Cada modelo recebe o artista ``a``, a música ``s`` e dois textos extras ``x`` e ``y``.
TITLE_TEMPLATES: tuple[str, ...] = (
    "{a} '{s}' MV",
    "{a} 에스파 '{s}' Performance Video",
    "{a} - {s}({x})({y})",
    "{s} - {a} (Official Audio)",
    "{a} {s} Official Music Video",
    "{a} '{s} ({x})' Lyric Video",
)

# Textos fixos dos modelos; o nome do artista não pode aparecer neles.
TEMPLATE_LITERALS: tuple[str, ...] = (
    "mv",
    "에스파",
    "performance video",
    "official audio",
    "official music video",
    "lyric video",
)

# Textos que vão entre parênteses nos modelos com ``{x}`` e ``{y}``.
EXTRA_TEXTS: tuple[str, ...] = (
    "Feat. G-DRAGON",
    "Feat.G-DRAGON",
    "2026 뮤직뱅크 글로벌 페스티벌",
    "Whole Different Animal",
    "Official MV",
    "Live",
    "Color Coded Lyrics",
    "Eng Sub",
    "4K",
)

# Palavras que não podem compor nomes de música nem de artista: marcadores de
# versão (candidatos a SONG_VERSION_MARKERS) e prefixos de participação.
FORBIDDEN_WORDS = frozenset(
    {
        "mv", "m", "v", "official", "music", "video", "performance", "lyric", "lyrics",
        "audio", "visualizer", "live", "stage", "dance", "practice", "teaser", "trailer",
        "feat", "ft", "featuring", "with", "prod", "remix", "ver", "version", "cover",
        "color", "coded", "eng", "sub", "hd", "mtv", "clip", "full", "special",
    }
)

_WORD = st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=2, max_size=8).filter(
    lambda word: word not in FORBIDDEN_WORDS
)
_PHRASE = st.lists(_WORD, min_size=1, max_size=3).map(" ".join)
_CASE = st.sampled_from((str, str.upper, str.title))
_SEED = st.integers(min_value=0, max_value=2**32 - 1)

_ID_FORMAT = "vid{:08d}"  # 11 caracteres válidos de ID do YouTube


def _artist_is_safe(artist: str) -> bool:
    key = normalize_name(artist)
    if any(key in normalize_name(text) for text in TEMPLATE_LITERALS + EXTRA_TEXTS):
        return False
    return len(key) >= 3


@st.composite
def artist_names(draw) -> str:
    """Nome de artista válido que não aparece nos textos fixos dos modelos."""
    name = draw(_PHRASE.filter(_artist_is_safe))
    return draw(_CASE)(name)


def song_names(artist: str) -> st.SearchStrategy[str]:
    """Nome de música (minúsculo, espaços simples) que não contém o artista."""
    artist_key = normalize_name(artist)
    return _PHRASE.filter(lambda song: artist_key not in song)


@st.composite
def versioned_titles(draw, artist: str, song: str) -> str:
    """Título de vídeo com o artista e a música ``song`` em um dos modelos."""
    template = draw(st.sampled_from(TITLE_TEMPLATES))
    artist_key = normalize_name(artist)
    extras = st.sampled_from(
        [text for text in EXTRA_TEXTS if artist_key not in normalize_name(text)]
    )
    return template.format(
        a=artist,
        s=draw(_CASE)(song),
        x=draw(extras),
        y=draw(extras),
    )


@dataclass(frozen=True)
class ArtistCatalog:
    """Resultado de uma busca do artista com a Song_Key esperada de cada vídeo."""

    artist: str
    entries: list[dict]
    keys_by_id: dict[str, str]

    @property
    def ids(self) -> list[str]:
        return [entry["id"] for entry in self.entries]

    @property
    def song_keys(self) -> list[str]:
        return sorted(set(self.keys_by_id.values()))


@st.composite
def artist_catalogs(draw, min_songs: int = 1, max_songs: int = 4, max_versions: int = 3) -> ArtistCatalog:
    """Entradas qualificadas no formato do ``extract_flat``, com 1..max_versions
    vídeos por música, IDs únicos e ordem embaralhada."""
    artist = draw(artist_names())
    songs = draw(
        st.lists(song_names(artist), min_size=min_songs, max_size=max_songs, unique=True)
    )
    pending: list[tuple[str, str]] = []
    for song in songs:
        versions = draw(st.integers(min_value=1, max_value=max_versions))
        for _ in range(versions):
            pending.append((song, draw(versioned_titles(artist, song))))
    pending = draw(st.permutations(pending))

    entries: list[dict] = []
    keys_by_id: dict[str, str] = {}
    for index, (song, title) in enumerate(pending):
        video_id = _ID_FORMAT.format(index)
        entries.append(
            {
                "id": video_id,
                "title": title,
                "channel": draw(st.sampled_from((artist, "Some Channel", "KBS Kpop"))),
                "duration": draw(st.integers(min_value=1, max_value=600)),
            }
        )
        keys_by_id[video_id] = normalize_name(song)
    return ArtistCatalog(artist=artist, entries=entries, keys_by_id=keys_by_id)


@dataclass(frozen=True)
class SelectionScenario:
    catalog: ArtistCatalog
    history: frozenset[str]
    current_id: str | None
    played: frozenset[str]
    seed: int


def _current_id_choices(ids: list[str]) -> st.SearchStrategy[str | None]:
    options: list[str | None] = [None, "otherVideo1"]
    options.extend(ids)
    return st.sampled_from(options)


@st.composite
def fresh_song_scenarios(draw) -> SelectionScenario:
    """Cenários com pelo menos uma candidata fresca: ID fora do histórico,
    diferente de ``current_id`` e com Song_Key fora de Played_Song_Keys."""
    catalog = draw(artist_catalogs(min_songs=2))
    ids = catalog.ids
    fresh_id = draw(st.sampled_from(ids))
    fresh_key = catalog.keys_by_id[fresh_id]

    other_keys = [key for key in catalog.song_keys if key != fresh_key]
    played = frozenset(draw(st.lists(st.sampled_from(other_keys), unique=True))) if other_keys else frozenset()
    other_ids = [video_id for video_id in ids if video_id != fresh_id]
    history = frozenset(draw(st.lists(st.sampled_from(other_ids), unique=True))) if other_ids else frozenset()
    current_id = draw(_current_id_choices(other_ids))
    return SelectionScenario(
        catalog=catalog,
        history=history,
        current_id=current_id,
        played=played,
        seed=draw(_SEED),
    )


def _assert_all_qualified(catalog: ArtistCatalog) -> None:
    for entry in catalog.entries:
        assert qualified_artist_track(entry, catalog.artist) is not None, entry


# --- Property 2 --------------------------------------------------------------


@settings(max_examples=100, deadline=None)
@given(scenario=fresh_song_scenarios())
def test_property2_artist_mode_prefers_unplayed_songs(scenario: SelectionScenario):
    """Feature: track-start-skip, Property 2: Modo Artista prefere músicas não tocadas.

    **Validates: Requirements 1.5, 2.6**
    """
    catalog = scenario.catalog
    _assert_all_qualified(catalog)

    track, history_reset = select_artist_candidate(
        catalog.entries,
        catalog.artist,
        scenario.history,
        scenario.current_id,
        random.Random(scenario.seed),
        played_songs=scenario.played,
    )

    assert track is not None
    assert history_reset is False
    assert track.video_id not in scenario.history
    assert track.video_id != scenario.current_id
    assert catalog.keys_by_id[track.video_id] not in scenario.played


# --- Property 3 --------------------------------------------------------------


@st.composite
def played_fallback_scenarios(draw) -> tuple[list[dict], SelectionScenario, frozenset[str]]:
    """Cenários em que existe candidata com ID fora do histórico e toda candidata
    assim tem Song_Key em Played_Song_Keys.

    Devolve (entradas, cenário, IDs disponíveis). Os IDs fora do subconjunto
    disponível vão para o histórico, exceto no máximo um, que pode ser o
    ``current_id``.
    """
    catalog = draw(artist_catalogs())
    ids = catalog.ids
    available = frozenset(
        draw(st.lists(st.sampled_from(ids), min_size=1, unique=True))
    )
    others = [video_id for video_id in ids if video_id not in available]

    current_id = draw(_current_id_choices(others))
    extra_history = frozenset(
        draw(st.lists(st.sampled_from(("oldVideo001", "oldVideo002")), unique=True))
    )
    history = frozenset(video_id for video_id in others if video_id != current_id)
    history |= extra_history

    available_keys = {catalog.keys_by_id[video_id] for video_id in available}
    other_keys = sorted({catalog.keys_by_id[video_id] for video_id in others} - available_keys)
    extra_keys = (
        frozenset(draw(st.lists(st.sampled_from(other_keys), unique=True)))
        if other_keys
        else frozenset()
    )
    scenario = SelectionScenario(
        catalog=catalog,
        history=history,
        current_id=current_id,
        played=frozenset(available_keys) | extra_keys,
        seed=draw(_SEED),
    )
    return draw(_noisy_entries(catalog)), scenario, available


@settings(max_examples=200, deadline=None)
@given(case=played_fallback_scenarios())
def test_property3_fallback_to_other_version_without_history_reset(
    case: tuple[list[dict], SelectionScenario, frozenset[str]],
):
    """Feature: track-start-skip, Property 3: Fallback para outra versão sem reiniciar o histórico.

    **Validates: Requirements 2.7**
    """
    entries, scenario, available = case
    catalog = scenario.catalog
    _assert_all_qualified(catalog)
    # Pré-condição: toda candidata fora do histórico tem Song_Key já tocada.
    assert all(catalog.keys_by_id[video_id] in scenario.played for video_id in available)

    track, history_reset = select_artist_candidate(
        entries,
        catalog.artist,
        scenario.history,
        scenario.current_id,
        random.Random(scenario.seed),
        played_songs=scenario.played,
    )

    assert track is not None
    assert history_reset is False
    assert track.video_id not in scenario.history
    assert track.video_id != scenario.current_id
    assert track.video_id in available


# --- Property 4 --------------------------------------------------------------


def reference_select_artist_candidate(
    entries: list[dict],
    artist_name: str,
    history: frozenset[str],
    current_id: str | None,
    rng: random.Random,
) -> tuple[Track | None, bool]:
    """Cópia da implementação de ``select_artist_candidate`` anterior à correção
    (sem Song_Key). Não alterar: é a referência de comportamento da Property 4."""
    qualified: list[Track] = []
    seen: set[str] = set()
    for entry in entries or ():
        track = qualified_artist_track(entry, artist_name)
        if track is None or track.video_id in seen or track.video_id == current_id:
            continue
        seen.add(track.video_id)
        qualified.append(track)
    available = [track for track in qualified if track.video_id not in history]
    if available:
        return rng.choice(available), False
    if qualified:
        return rng.choice(qualified), True
    return None, False


# Os nomes de música gerados só usam letras a-z, então uma chave com dígito
# nunca coincide com a Song_Key de uma candidata.
_DISJOINT_KEY = st.builds(
    lambda word, number: f"{word} {number}",
    _WORD,
    st.integers(min_value=0, max_value=999),
)


def disjoint_played_songs(catalog: ArtistCatalog) -> st.SearchStrategy[frozenset[str]]:
    """Played_Song_Keys sem interseção com as Song_Keys das candidatas (pode ser vazio)."""
    return st.frozensets(_DISJOINT_KEY, max_size=4).map(
        lambda keys: frozenset(keys - set(catalog.song_keys))
    )


@st.composite
def _noisy_entries(draw, catalog: ArtistCatalog) -> list[dict]:
    """Entradas do catálogo com ruído opcional: IDs duplicados e candidatas não
    qualificadas (live, sem duração), para cobrir os filtros de ``qualified``."""
    entries = list(catalog.entries)
    for _ in range(draw(st.integers(min_value=0, max_value=2))):
        entries.append(dict(draw(st.sampled_from(catalog.entries))))
    for index in range(draw(st.integers(min_value=0, max_value=2))):
        base = draw(st.sampled_from(catalog.entries))
        broken = dict(base, id=f"bad{index:08d}")
        if draw(st.booleans()):
            broken["is_live"] = True
        else:
            broken["duration"] = None
        entries.append(broken)
    return draw(st.permutations(entries))


@st.composite
def preservation_scenarios(draw, played_strategy=None) -> tuple[list[dict], SelectionScenario]:
    """Cenários com qualquer histórico, incluindo com frequência históricos que
    cobrem todos os IDs (reset) e o caso sem nenhuma candidata disponível."""
    catalog = draw(artist_catalogs())
    ids = catalog.ids
    history_mode = draw(st.sampled_from(("subset", "all", "all_plus_extra", "empty")))
    if history_mode == "subset":
        history = frozenset(draw(st.lists(st.sampled_from(ids), unique=True)))
    elif history_mode == "all":
        history = frozenset(ids)
    elif history_mode == "all_plus_extra":
        history = frozenset(ids) | {"oldVideo001", "oldVideo002"}
    else:
        history = frozenset()
    played = draw(played_strategy(catalog)) if played_strategy else frozenset()
    scenario = SelectionScenario(
        catalog=catalog,
        history=history,
        current_id=draw(_current_id_choices(ids)),
        played=played,
        seed=draw(_SEED),
    )
    return draw(_noisy_entries(catalog)), scenario


@settings(max_examples=200, deadline=None)
@given(case=preservation_scenarios(played_strategy=disjoint_played_songs))
def test_property4_selection_without_song_key_conflict_matches_current(
    case: tuple[list[dict], SelectionScenario],
):
    """Feature: track-start-skip, Property 4: Seleção sem conflito de Song_Key é igual à atual.

    **Validates: Requirements 3.6, 3.7**
    """
    entries, scenario = case
    artist = scenario.catalog.artist
    assert not scenario.played & set(scenario.catalog.song_keys)

    expected_track, expected_reset = reference_select_artist_candidate(
        entries, artist, scenario.history, scenario.current_id, random.Random(scenario.seed)
    )
    track, history_reset = select_artist_candidate(
        entries,
        artist,
        scenario.history,
        scenario.current_id,
        random.Random(scenario.seed),
        played_songs=scenario.played,
    )

    assert history_reset is expected_reset
    assert track == expected_track
    if track is not None:
        assert track.video_id == expected_track.video_id


# --- Property 5 --------------------------------------------------------------


@st.composite
def song_title_cases(draw) -> tuple[str, str, str]:
    """(artista, música, título) com a música aplicada a um dos modelos do design."""
    artist = draw(artist_names())
    song = draw(song_names(artist))
    return artist, song, draw(versioned_titles(artist, song))


@settings(max_examples=200, deadline=None)
@given(case=song_title_cases())
def test_property5_song_key_ignores_version_markers(case: tuple[str, str, str]):
    """Feature: track-start-skip, Property 5: Song_Key ignora as marcações de versão.

    **Validates: Requirements 1.5, 2.6**
    """
    artist, song, title = case

    expected = song_key(song, artist)

    assert expected is not None
    assert song_key(title, artist) == expected
    # O nome gerado já está no formato de normalize_name e não tem marcadores,
    # então a chave da música sozinha é o próprio nome normalizado.
    assert expected == normalize_name(song)
