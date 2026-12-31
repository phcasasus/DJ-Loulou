"""Testes baseados em propriedades do Modo Artista restrito a músicas (bugfix artist-music-only).

Nenhum teste acessa a rede: o ``ArtistProvider`` recebe um extractor falso síncrono
que responde à busca com entradas geradas e à verificação
(``https://www.youtube.com/watch?v=<id>``) com a info completa gerada para o ID.

As estratégias misturam Music_Song_Results (só ID, título e URL do YouTube Music)
com entradas no formato antigo da busca de vídeos (título com o nome do artista,
canal e duração), imitando vídeos que não são música. A info completa desses
vídeos quase sempre vem sem ``artists`` do artista, que é o caso do defeito.

Propriedades deste arquivo:
- Property 1: Só faixas verificadas pelo artista são devolvidas (exploração, tarefa 1.1)
- Property 2: Verificação em ordem e com limite (tarefa 3.5)
- Property 3: Consulta do YouTube Music trata o nome como texto (exploração, tarefa 1.2)
- Property 4: Ordem de preferência preservada (preservação, tarefa 2.1)
"""

from __future__ import annotations

import asyncio
import copy
import math
import random
import re
import string
import threading
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlparse

from hypothesis import example, given, settings, strategies as st

from cogs.music import (
    ArtistProvider,
    ARTIST_SEARCH_LIMIT,
    ARTIST_VERIFY_LIMIT,
    ArtistResult,
    NoQualifiedRecommendation,
    RecommendationFailure,
    Track,
    TrackOrigin,
    normalize_name,
    qualified_artist_track,
    rank_artist_candidates,
    select_artist_candidate,
    song_key,
    music_song_candidate,
    validate_artist_name,
)
from test_property_artist_song_key import (
    _DISJOINT_KEY,
    ArtistCatalog,
    SelectionScenario,
    preservation_scenarios,
)


# --- Oráculo independente do critério 2.2 -----------------------------------

VERIFY_FIELDS = ("artists", "artist", "creators")
REJECTED_LIVE_STATUS = frozenset({"is_live", "is_upcoming", "post_live"})
MAX_DURATION = 600
WATCH_URL_RE = re.compile(r"^https://www\.youtube\.com/watch\?v=([A-Za-z0-9_-]+)$")


def full_info_approved(info: object, video_id: str, artist_name: str) -> bool:
    """True se a info completa prova uma Verified_Artist_Track (critério 2.2).

    Só ``artists``, ``artist`` e ``creators`` contam como prova do artista; título,
    canal e uploader nunca bastam.
    """
    if not isinstance(info, dict):
        return False
    info_id = info.get("id")
    if info_id is not None and info_id != video_id:
        return False
    wanted = normalize_name(artist_name)
    if not wanted:
        return False
    credited = False
    for key in VERIFY_FIELDS:
        value = info.get(key)
        values = value if isinstance(value, (list, tuple)) else (value,)
        if any(isinstance(item, str) and wanted in normalize_name(item) for item in values):
            credited = True
            break
    if not credited:
        return False
    if info.get("is_live") or info.get("live_status") in REJECTED_LIVE_STATUS:
        return False
    duration = info.get("duration")
    if isinstance(duration, bool) or not isinstance(duration, (int, float)):
        return False
    if isinstance(duration, float) and not math.isfinite(duration):
        return False
    return 0 <= duration <= MAX_DURATION


# --- Cenário e extractor falso ----------------------------------------------


@dataclass(frozen=True)
class FullInfo:
    """Resposta da extração completa de um ID: uma info ou uma exceção."""

    payload: dict | None = None
    error: type[Exception] | None = None


@dataclass(frozen=True)
class ArtistScenario:
    artist: str
    entries: tuple[dict, ...]
    infos: dict[str, FullInfo]
    history: frozenset[str]
    current_id: str | None
    played_songs: frozenset[str]
    seed: int


class FakeArtistExtractor:
    """Extractor síncrono que registra todas as chamadas (busca e verificações)."""

    def __init__(self, scenario: ArtistScenario) -> None:
        self._scenario = scenario
        self._lock = threading.Lock()
        self.calls: list[tuple[dict, str]] = []
        self.answered_ids: list[str] = []  # verificações que devolveram info

    def __call__(self, options: dict, query: str) -> dict:
        with self._lock:
            self.calls.append((dict(options), query))
        match = WATCH_URL_RE.fullmatch(query) if isinstance(query, str) else None
        if match is None:
            return {"entries": [copy.deepcopy(entry) for entry in self._scenario.entries]}
        video_id = match.group(1)
        spec = self._scenario.infos.get(video_id)
        if spec is None:
            raise LookupError("ID fora da busca")
        if spec.error is not None:
            raise spec.error("falha simulada na extração completa")
        with self._lock:
            self.answered_ids.append(video_id)
        return copy.deepcopy(spec.payload)

    @property
    def search_calls(self) -> list[str]:
        return [query for _, query in self.calls if not WATCH_URL_RE.fullmatch(query)]

    @property
    def verification_ids(self) -> list[str]:
        ids = []
        for _, query in self.calls:
            match = WATCH_URL_RE.fullmatch(query)
            if match is not None:
                ids.append(match.group(1))
        return ids


def run_artist_scenario(
    scenario: ArtistScenario, *, timeout: float = 15
) -> tuple[ArtistResult | NoQualifiedRecommendation | RecommendationFailure, FakeArtistExtractor]:
    """Executa ``fetch_qualified`` com o extractor falso e a semente do cenário."""
    extractor = FakeArtistExtractor(scenario)
    provider = ArtistProvider(
        extractor=extractor, rng=random.Random(scenario.seed), timeout=timeout
    )
    result = asyncio.run(
        provider.fetch_qualified(
            scenario.artist,
            scenario.history,
            scenario.current_id,
            played_songs=scenario.played_songs,
        )
    )
    return result, extractor


# --- Estratégias ------------------------------------------------------------

_ID_ALPHABET = string.ascii_letters + string.digits + "_-"
VIDEO_IDS = st.text(alphabet=_ID_ALPHABET, min_size=11, max_size=11)
_WORD = st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=2, max_size=8)
SONG_NAMES = st.lists(_WORD, min_size=1, max_size=3).map(" ".join)
ARTIST_NAMES = st.one_of(
    st.sampled_from(("aespa", "Gusttavo Lima", "iron", "Beyoncé", "(G)I-DLE")),
    st.lists(_WORD, min_size=1, max_size=2).map(" ".join),
)
_OTHER_ARTIST_POOL = ("AC/DC", "Vogue", "Disney", "K-POP素顔", "Iron Maiden", "123", "Zé Neto")

# Títulos de vídeos que não são música, inspirados na busca real de "aespa".
NON_MUSIC_TITLES = (
    "Every {a} Member Explained in 8 Minutes",
    "{a} Play Never Have I Ever | Vogue",
    "[4K FANCAM] {a} '{s}' 4K LIVECAM Ver.",
    "{a} '{s}' MV",
    "{a}の素顔 {s}",
)
LIVE_STATUSES = (None, "not_live", "was_live", "is_live", "is_upcoming", "post_live")
INFO_ERRORS = (RuntimeError, OSError, ValueError)


def other_artists(artist: str) -> st.SearchStrategy[str]:
    """Nomes de outro artista que não contêm o nome normalizado do artista buscado."""
    wanted = normalize_name(artist)
    return st.one_of(st.sampled_from(_OTHER_ARTIST_POOL), _WORD).filter(
        lambda name: wanted not in normalize_name(name)
    )


@st.composite
def search_entries(draw: st.DrawFn, video_id: str, artist: str, non_music: bool) -> dict:
    """Uma entrada flat da busca: Music_Song_Result ou vídeo no formato antigo."""
    song = draw(SONG_NAMES)
    if not non_music:
        return {
            "id": video_id,
            "title": song,
            "url": f"https://music.youtube.com/watch?v={video_id}",
        }
    template = draw(st.sampled_from(NON_MUSIC_TITLES))
    channel = draw(st.one_of(st.just(artist), other_artists(artist)))
    duration = draw(st.one_of(st.integers(0, MAX_DURATION), st.integers(601, 5000)))
    return {
        "id": video_id,
        "title": template.format(a=artist, s=song),
        "channel": channel,
        "duration": duration,
        "url": f"https://www.youtube.com/watch?v={video_id}",
    }


@st.composite
def full_infos(draw: st.DrawFn, video_id: str, artist: str, title: str, non_music: bool) -> FullInfo:
    """Info completa de um ID. Vídeos que não são música quase sempre vêm sem crédito."""
    if draw(st.integers(0, 7)) == 0:
        return FullInfo(error=draw(st.sampled_from(INFO_ERRORS)))

    other = draw(other_artists(artist))
    payload: dict = {}

    id_mode = draw(st.sampled_from(("same",) * 6 + ("absent",) * 2 + ("other",)))
    if id_mode == "same":
        payload["id"] = video_id
    elif id_mode == "other":
        payload["id"] = draw(VIDEO_IDS.filter(lambda value: value != video_id))

    credit_choices = ("absent",) * 4 + ("other",) * 2 + ("right",) if non_music else (
        "absent", "other", "right", "right", "right"
    )
    credit = draw(st.sampled_from(credit_choices))
    if credit != "absent":
        credited = artist if credit == "right" else other
        credited = draw(st.sampled_from((credited, credited.upper(), f" {credited} ")))
        key = draw(st.sampled_from(VERIFY_FIELDS))
        if key == "artist":
            value: object = draw(st.sampled_from((credited, f"{other}, {credited}")))
        else:
            value = draw(st.sampled_from(([credited], [other, credited], credited)))
        payload[key] = value

    if draw(st.booleans()):
        payload["is_live"] = draw(st.booleans())
    status = draw(st.sampled_from(LIVE_STATUSES + ("<absent>",)))
    if status != "<absent>":
        payload["live_status"] = status

    duration = draw(
        st.sampled_from(("absent", "int", "int", "float", "long", "negative", "bool", "nan"))
    )
    if duration == "int":
        payload["duration"] = draw(st.integers(0, MAX_DURATION))
    elif duration == "float":
        payload["duration"] = draw(st.floats(0, MAX_DURATION, allow_nan=False))
    elif duration == "long":
        payload["duration"] = draw(st.integers(MAX_DURATION + 1, 5000))
    elif duration == "negative":
        payload["duration"] = draw(st.integers(-100, -1))
    elif duration == "bool":
        payload["duration"] = True
    elif duration == "nan":
        payload["duration"] = float("nan")

    _draw_title_and_channel(draw, payload, artist, title, other)
    return FullInfo(payload=payload)


def _draw_title_and_channel(
    draw: st.DrawFn, payload: dict, artist: str, title: str, other: str
) -> None:
    """Título e canal às vezes trazem o nome do artista, sem valer como prova."""
    payload["title"] = draw(st.sampled_from((title, f"{artist} - {title}")))
    channel = draw(st.sampled_from((artist, f"{artist} - Topic", other, "<absent>")))
    if channel != "<absent>":
        payload["channel"] = channel
        payload["uploader"] = channel


@st.composite
def approved_full_infos(draw: st.DrawFn, video_id: str, artist: str, title: str) -> FullInfo:
    """Info completa que prova a faixa do artista pelo critério 2.2, com formas variadas
    de crédito (``artists``/``artist``/``creators``, caixa, espaços, coautor), ID igual
    ou ausente, status não live e duração int ou float em 0..600."""
    other = draw(other_artists(artist))
    payload: dict = {}
    if draw(st.integers(0, 3)) > 0:
        payload["id"] = video_id

    credited = draw(st.sampled_from((artist, artist.upper(), f" {artist} ")))
    key = draw(st.sampled_from(VERIFY_FIELDS))
    if key == "artist":
        payload[key] = draw(st.sampled_from((credited, f"{other}, {credited}")))
    else:
        payload[key] = draw(st.sampled_from(([credited], [other, credited], credited)))

    if draw(st.booleans()):
        payload["is_live"] = False
    status = draw(st.sampled_from((None, "not_live", "was_live", "<absent>")))
    if status != "<absent>":
        payload["live_status"] = status

    payload["duration"] = draw(
        st.one_of(st.integers(0, MAX_DURATION), st.floats(0, MAX_DURATION, allow_nan=False))
    )
    _draw_title_and_channel(draw, payload, artist, title, other)
    assert full_info_approved(payload, video_id, artist), payload
    return FullInfo(payload=payload)


@st.composite
def artist_scenarios(draw: st.DrawFn, max_entries: int = 8) -> ArtistScenario:
    """Busca, infos completas, histórico, faixa atual, Played_Song_Keys e semente.

    Em cerca de metade dos cenários, um Music_Song_Result âncora (fora da faixa atual)
    recebe uma info completa aprovada, e outros Music_Song_Results podem receber
    também. Sem isso, o caminho aprovado quase não aparece e a Property 1 fica fraca.
    As demais entradas continuam adversariais (vídeos sem crédito, outro artista,
    live, duração inválida, exceções).
    """
    artist = draw(ARTIST_NAMES)
    plant = draw(st.booleans())
    ids = draw(
        st.lists(VIDEO_IDS, min_size=1 if plant else 0, max_size=max_entries, unique=True)
    )
    anchor = draw(st.integers(0, len(ids) - 1)) if plant else None

    entries: list[dict] = []
    infos: dict[str, FullInfo] = {}
    for index, video_id in enumerate(ids):
        is_anchor = index == anchor
        non_music = False if is_anchor else draw(st.sampled_from((True, True, False)))
        entry = draw(search_entries(video_id, artist, non_music))
        entries.append(entry)
        if is_anchor or (plant and not non_music and draw(st.booleans())):
            infos[video_id] = draw(approved_full_infos(video_id, artist, entry["title"]))
        else:
            infos[video_id] = draw(full_infos(video_id, artist, entry["title"], non_music))

    history_ids = draw(st.sets(st.sampled_from(ids))) if ids else set()
    history = frozenset(history_ids | draw(st.sets(VIDEO_IDS, max_size=2)))
    current_choices = [st.none(), VIDEO_IDS]
    current_pool = [video_id for index, video_id in enumerate(ids) if index != anchor]
    if current_pool:
        current_choices.append(st.sampled_from(current_pool))
    current_id = draw(st.one_of(current_choices))

    keys = sorted({key for entry in entries if (key := song_key(entry["title"], artist))})
    played = draw(st.sets(st.sampled_from(keys))) if keys else set()
    played |= draw(st.sets(SONG_NAMES, max_size=2))

    return ArtistScenario(
        artist=artist,
        entries=tuple(entries),
        infos=infos,
        history=history,
        current_id=current_id,
        played_songs=frozenset(played),
        seed=draw(st.integers(0, 2**32 - 1)),
    )


def _explicit_scenario(approved: tuple[bool, ...], *, errors: frozenset[int] = frozenset(), seed: int = 7) -> ArtistScenario:
    """Cenário fixo de "aespa" com Music_Song_Results; ``approved[i]`` define se a
    info completa do i-ésimo ID credita o artista. As infos reprovadas creditam
    "AC/DC" com canal "aespa", então o canal não pode bastar. Usado como ``@example``
    nas Properties 1 e 2 para garantir os caminhos aprovado, além do limite, misto
    com exceções e todas as verificações com exceção."""
    entries = []
    infos: dict[str, FullInfo] = {}
    for index, ok in enumerate(approved):
        video_id = f"vid{index:08d}"
        title = f"song {chr(ord('a') + index)}"
        entries.append(
            {"id": video_id, "title": title, "url": f"https://music.youtube.com/watch?v={video_id}"}
        )
        if index in errors:
            infos[video_id] = FullInfo(error=RuntimeError)
        else:
            credit = ["aespa"] if ok else ["AC/DC"]
            infos[video_id] = FullInfo(
                payload={"id": video_id, "title": title, "artists": credit, "duration": 200, "channel": "aespa"}
            )
    return ArtistScenario(
        artist="aespa",
        entries=tuple(entries),
        infos=infos,
        history=frozenset(),
        current_id=None,
        played_songs=frozenset(),
        seed=seed,
    )


# --- Property 1 ---------------------------------------------------------------


@settings(max_examples=100, deadline=None)
@given(scenario=artist_scenarios())
@example(scenario=_explicit_scenario((True,) * 5))
@example(scenario=_explicit_scenario((False, False, False, False, False, True)))
@example(scenario=_explicit_scenario((True, False, True, False, False, False), errors=frozenset({0, 3})))
@example(scenario=_explicit_scenario((False,) * 6, errors=frozenset(range(6))))
def test_property_only_artist_verified_tracks_are_returned(scenario: ArtistScenario) -> None:
    """Feature: artist-music-only, Property 1: Só faixas verificadas pelo artista são devolvidas.

    **Validates: Requirements 1.2, 1.3, 2.2, 3.4**
    """
    result, extractor = run_artist_scenario(scenario)

    assert isinstance(result, (ArtistResult, NoQualifiedRecommendation, RecommendationFailure))
    if not isinstance(result, ArtistResult):
        return

    track = result.track
    video_id = track.video_id
    spec = scenario.infos.get(video_id)
    assert spec is not None and spec.error is None, (
        f"faixa {video_id!r} devolvida sem info completa disponível"
    )
    assert full_info_approved(spec.payload, video_id, scenario.artist), (
        f"faixa {track.title!r} devolvida, mas a info completa não prova o artista "
        f"{scenario.artist!r}: {spec.payload!r}"
    )
    assert video_id in extractor.answered_ids, (
        f"faixa {video_id!r} devolvida sem verificação; chamadas: "
        f"{[query for _, query in extractor.calls]!r}"
    )
    assert track.url == f"https://www.youtube.com/watch?v={video_id}"
    assert track.origin is TrackOrigin.ARTIST
    assert track.artist_query == scenario.artist
    assert track.requested_by_id is None
    assert track.requested_by_name is None


# --- Property 2 ---------------------------------------------------------------


@settings(max_examples=100, deadline=None)
@given(scenario=artist_scenarios())
@example(scenario=_explicit_scenario((True,) * 5))
@example(scenario=_explicit_scenario((False, False, False, False, False, True)))
@example(scenario=_explicit_scenario((True, False, True, False, False, False), errors=frozenset({0, 3})))
@example(scenario=_explicit_scenario((False,) * 6, errors=frozenset(range(6))))
def test_property2_verification_order_and_limit(scenario: ArtistScenario) -> None:
    """Feature: artist-music-only, Property 2: Verificação em ordem e com limite.

    **Validates: Requirements 2.3, 2.4, 3.3**
    """
    result, extractor = run_artist_scenario(scenario)

    # Ordem esperada: ranking completo (sem limite) com o mesmo qualificador e a
    # mesma semente, sobre as mesmas entradas que o provider considera.
    ranking, expected_reset = rank_artist_candidates(
        list(scenario.entries)[:ARTIST_SEARCH_LIMIT],
        scenario.artist,
        scenario.history,
        scenario.current_id,
        random.Random(scenario.seed),
        scenario.played_songs,
        qualify=music_song_candidate,
    )
    expected_order = [track.video_id for track in ranking]

    assert len(extractor.search_calls) == 1, f"buscas: {extractor.search_calls!r}"
    # A busca é a primeira chamada; as verificações vêm depois.
    assert not WATCH_URL_RE.fullmatch(extractor.calls[0][1])

    if not ranking:
        assert isinstance(result, NoQualifiedRecommendation), result
        assert extractor.verification_ids == []
        return

    # Posição da primeira aprovada pelo oráculo independente, dentro do limite.
    window = expected_order[:ARTIST_VERIFY_LIMIT]
    approved_at: int | None = None
    for index, video_id in enumerate(window):
        spec = scenario.infos.get(video_id)
        if spec is not None and spec.error is None and full_info_approved(
            spec.payload, video_id, scenario.artist
        ):
            approved_at = index
            break

    tried = window if approved_at is None else window[: approved_at + 1]
    assert len(extractor.verification_ids) <= ARTIST_VERIFY_LIMIT
    assert extractor.verification_ids == tried, (
        f"verificações {extractor.verification_ids!r}, esperado {tried!r} "
        f"(ranking {expected_order!r})"
    )
    for _, query in extractor.calls[1:]:
        assert WATCH_URL_RE.fullmatch(query), f"chamada inesperada após a busca: {query!r}"

    if approved_at is not None:
        assert isinstance(result, ArtistResult), result
        assert result.track.video_id == window[approved_at]
        assert result.history_reset is expected_reset
        return

    answered = any(scenario.infos[video_id].error is None for video_id in tried)
    if answered:
        assert isinstance(result, NoQualifiedRecommendation), result
    else:
        assert result == RecommendationFailure("extractor_error"), result


# --- Property 3 ---------------------------------------------------------------

# Amostras explícitas com caracteres que quebram uma consulta montada sem codificação.
TRICKY_ARTIST_NAMES = (
    "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
    "ytsearch5:aespa",
    "Simon & Garfunkel",
    "#1 Hits?",
    "a+b=c; d%20e",
    "Beyoncé",
    "Zé Neto & Cristiano",
    "에스파",
    "아이유 (IU)",
    "K-POP素顔",
)
# Sem surrogates (Cs) e sem caracteres de controle (Cc).
_NAME_CHARS = st.characters(blacklist_categories=("Cs", "Cc"))
_TRICKY_PIECES = st.sampled_from(
    TRICKY_ARTIST_NAMES + ("&", "#", "?", "=", "+", "%", "/", ":", "é", "ã", "ç", "한", "글")
)


@st.composite
def _mixed_artist_names(draw: st.DrawFn) -> str:
    pieces = draw(st.lists(st.one_of(_TRICKY_PIECES, st.text(_NAME_CHARS, max_size=10)), max_size=6))
    return "".join(pieces)[:100]


VALID_ARTIST_NAMES = st.one_of(
    st.sampled_from(TRICKY_ARTIST_NAMES),
    st.text(_NAME_CHARS, min_size=1, max_size=100),
    _mixed_artist_names(),
).filter(lambda raw: validate_artist_name(raw) == raw)


@settings(max_examples=100, deadline=None)
@given(name=VALID_ARTIST_NAMES)
def test_property_music_query_treats_name_as_text(name: str) -> None:
    """Feature: artist-music-only, Property 3: Consulta do YouTube Music trata o nome como texto.

    **Validates: Requirements 2.1, 3.5**
    """
    query = ArtistProvider()._query_for(name)

    parsed = urlparse(query)
    assert parsed.scheme == "https", f"consulta {query!r} não usa https"
    assert parsed.netloc == "music.youtube.com", f"consulta {query!r} fora do YouTube Music"
    assert parsed.path == "/search", f"consulta {query!r} não usa /search"
    assert parsed.fragment == "songs", f"consulta {query!r} não aponta para a seção de músicas"
    params = parse_qs(parsed.query, keep_blank_values=True)
    assert params.get("q") == [name], f"consulta {query!r} não preserva o nome {name!r}: {params!r}"


# --- Property 4 ---------------------------------------------------------------


def reference_select_artist_candidate(
    entries: list[dict],
    artist_name: str,
    history: frozenset[str],
    current_id: str | None,
    rng: random.Random,
    played_songs: frozenset[str] = frozenset(),
) -> tuple[Track | None, bool]:
    """Cópia de ``select_artist_candidate`` anterior ao bugfix artist-music-only
    (com Song_Key e a lista ``fresh``). Não alterar: é a referência da Property 4."""
    qualified: list[Track] = []
    seen: set[str] = set()
    for entry in entries or ():
        track = qualified_artist_track(entry, artist_name)
        if track is None or track.video_id in seen or track.video_id == current_id:
            continue
        seen.add(track.video_id)
        qualified.append(track)
    available = [track for track in qualified if track.video_id not in history]
    fresh = [
        track
        for track in available
        if (key := song_key(track.title, artist_name)) is None or key not in played_songs
    ]
    if fresh:
        return rng.choice(fresh), False
    if available:
        return rng.choice(available), False
    if qualified:
        return rng.choice(qualified), True
    return None, False


def overlapping_played_songs(catalog: ArtistCatalog) -> st.SearchStrategy[frozenset[str]]:
    """Played_Song_Keys com subconjunto arbitrário das Song_Keys do catálogo mais ruído."""
    known = st.sets(st.sampled_from(catalog.song_keys)) if catalog.song_keys else st.just(set())
    noise = st.sets(_DISJOINT_KEY, max_size=3)
    return st.tuples(known, noise).map(lambda pair: frozenset(pair[0] | pair[1]))


@settings(max_examples=200, deadline=None)
@given(case=preservation_scenarios(played_strategy=overlapping_played_songs))
def test_property4_preference_order_preserved(case: tuple[list[dict], SelectionScenario]) -> None:
    """Feature: artist-music-only, Property 4: Ordem de preferência preservada.

    **Validates: Requirements 3.1, 3.2**
    """
    entries, scenario = case
    artist = scenario.catalog.artist

    expected_track, expected_reset = reference_select_artist_candidate(
        entries,
        artist,
        scenario.history,
        scenario.current_id,
        random.Random(scenario.seed),
        played_songs=scenario.played,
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

    # Ranking completo (limit=None) com o qualificador padrão e a mesma semente.
    ranking, ranking_reset = rank_artist_candidates(
        entries,
        artist,
        scenario.history,
        scenario.current_id,
        random.Random(scenario.seed),
        played_songs=scenario.played,
        qualify=qualified_artist_track,
    )
    assert ranking_reset is expected_reset
    assert (ranking[0] if ranking else None) == expected_track

    # Elegíveis calculados de forma independente.
    qualified: list[Track] = []
    seen: set[str] = set()
    for entry in entries:
        candidate = qualified_artist_track(entry, artist)
        if candidate is None or candidate.video_id in seen or candidate.video_id == scenario.current_id:
            continue
        seen.add(candidate.video_id)
        qualified.append(candidate)
    available = [t for t in qualified if t.video_id not in scenario.history]
    eligible = available if available else qualified

    ranking_ids = [t.video_id for t in ranking]
    assert len(ranking_ids) == len(set(ranking_ids)), f"ranking com repetição: {ranking_ids!r}"
    assert set(ranking_ids) == {t.video_id for t in eligible}

    # Reset só quando não há qualificada fora do histórico e há qualificadas.
    assert ranking_reset is (not available and bool(qualified))

    if not ranking_reset:
        def is_fresh(t: Track) -> bool:
            key = song_key(t.title, artist)
            return key is None or key not in scenario.played

        flags = [is_fresh(t) for t in ranking]
        first_rest = flags.index(False) if False in flags else len(flags)
        assert all(not f for f in flags[first_rest:]), (
            f"Song_Key nova depois de uma já tocada: {list(zip(ranking_ids, flags))!r}"
        )

    # O prefixo do ranking limitado é o prefixo do ranking completo (sustenta a Property 2).
    for k in range(1, 5):
        limited, limited_reset = rank_artist_candidates(
            entries,
            artist,
            scenario.history,
            scenario.current_id,
            random.Random(scenario.seed),
            played_songs=scenario.played,
            qualify=qualified_artist_track,
            limit=k,
        )
        assert limited_reset is ranking_reset
        assert limited == ranking[:k]