"""Artists Leina Radio keeps off its showcase - Home's "Nowe w bazie" and
Odkrywaj, the places it fills with songs nobody picked: `artists.showcase_hidden`
(migration 0028), 1 = keep off. The catalog itself is never censored.

Always the owner's decision, per artist. Manage database -> "Find artists to
keep off Leina Radio's showcase" (utils/ui/showcase_review.py) offers every
artist credited on a song whose title or Latin form holds a swear word of the
owner's list (src/config/showcase_words.txt), nothing ticked. An artist left
unticked is remembered with the songs it was asked about, (artist id, song id)
pairs in data/showcase_ignore.json, so only a new matching song asks again.
Merges keep the flag (song_artists.merge_artist_synonyms()); a divided artist's
parts take it and are asked (inherit_showcase_flag()). Never public data of its
own: the phone only reads the column (MusicDatabaseApp
docs/handoffs/musicdatabase-showcase-artists.md).
"""

import re
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy.orm import selectinload

from config.constants import SHOWCASE_IGNORE_FILE, SHOWCASE_WORDS_FILE
from utils.common.json_file import read_json, write_json
from utils.common.normalizer import normalize
from utils.database.datatables import AdditionalSongArtist, Artist, Song
from utils.database.song_artists import song_all_artists

_IGNORE_PATH = SHOWCASE_IGNORE_FILE
_WORDS_PATH = Path(__file__).resolve().parents[2] / "config" / SHOWCASE_WORDS_FILE
# The word list's sections, by the start of their heading
_SECTIONS = {"anywhere": "anywhere", "start": "start", "whole": "whole"}
_WORD_RE = re.compile(r"[^\W_]+")
_MASKABLE_WORD_RE = re.compile(r"[\w*]+")
# A word with letters masked: "f*ck", "d***", "pe******" - a letter, then an
# asterisk, then a letter or another asterisk ("song*" is a footnote)
_MASKED_RE = re.compile(r"[^\W\d_]\*(?:[^\W\d_]|\*)")


def load_words(path: Path | None = None) -> dict[str, tuple[str, ...]]:
    """The owner's list as {"anywhere" | "start" | "whole": words}, each
    normalized; a missing file gives empty sections."""
    sections = {kind: [] for kind in _SECTIONS.values()}
    try:
        lines = (path or _WORDS_PATH).read_text(encoding="utf-8").splitlines()
    except OSError:
        return {kind: () for kind in sections}
    current = None
    for line in (line.strip() for line in lines):
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            heading = line.strip("[]").strip().casefold()
            current = next((kind for start, kind in _SECTIONS.items() if heading.startswith(start)), None)
        elif current and (word := normalize(line)):
            sections[current].append(word)
    return {kind: tuple(words) for kind, words in sections.items()}


def swear_words(text: str | None, words: dict[str, tuple[str, ...]]) -> list[str]:
    """The words of `text` the list matches, as normalized, masked ones too."""
    folded = normalize(text, remove_punctuation=False)
    found = [word for word in _MASKABLE_WORD_RE.findall(folded) if _MASKED_RE.search(word)]
    for word in _WORD_RE.findall(folded):
        if (word in words["whole"] or any(word.startswith(w) for w in words["start"])
                or any(w in word for w in words["anywhere"])):
            found.append(word)
    return list(dict.fromkeys(found))


@dataclass
class ShowcaseCandidate:
    artist: Artist
    songs: list[Song] = field(default_factory=list)  # the matching songs not asked about yet
    words: list[str] = field(default_factory=list)


def find_showcase_candidates(session, words: dict | None = None) -> list[ShowcaseCandidate]:
    """Every artist not kept off yet credited (main or featured) on a song
    whose title or Latin form holds a listed word, with those songs - leaving
    out the songs the owner already declined for that artist. By artist name."""
    words = words or load_words()
    declined = load_declined()
    by_artist: dict[int, ShowcaseCandidate] = {}
    songs = session.query(Song).options(
        selectinload(Song.artist),
        selectinload(Song.additional_artist_links).selectinload(AdditionalSongArtist.artist)).all()
    for song in songs:
        found = swear_words(song.title, words) + swear_words(song.title_latin, words)
        if not found:
            continue
        for artist in song_all_artists(song):
            if artist.showcase_hidden or (artist.id, song.id) in declined:
                continue
            candidate = by_artist.setdefault(artist.id, ShowcaseCandidate(artist))
            if song not in candidate.songs:
                candidate.songs.append(song)
                candidate.words.extend(w for w in found if w not in candidate.words)
    return sorted(by_artist.values(), key=lambda c: normalize(c.artist.name))


def load_declined() -> set[tuple[int, int]]:
    """(artist id, song id) pairs the owner left unticked."""
    return {(pair[0], pair[1]) for pair in read_json(_IGNORE_PATH, [], "showcase ignore list")
            if isinstance(pair, list) and len(pair) == 2 and all(isinstance(i, int) for i in pair)}


def remember_declined(candidates: list[ShowcaseCandidate]) -> int:
    """Remembers each candidate with the songs it was asked about; returns
    how many pairs are new."""
    old = load_declined()
    pairs = old | {(c.artist.id, song.id) for c in candidates for song in c.songs}
    write_json(_IGNORE_PATH, sorted([list(pair) for pair in pairs]))
    return len(pairs) - len(old)


def set_showcase_hidden(artists, hidden: bool) -> list[Artist]:
    """Marks / unmarks `artists`; returns those that changed. Caller commits."""
    changed = [artist for artist in artists if bool(artist.showcase_hidden) != hidden]
    for artist in changed:
        artist.showcase_hidden = int(hidden)
    return changed


def hidden_artists(session) -> list[Artist]:
    return sorted(session.query(Artist).filter(Artist.showcase_hidden == 1).all(),
                  key=lambda artist: normalize(artist.name))


def inherit_showcase_flag(source: Artist, parts) -> list[Artist]:
    """A divided or split artist kept off: its parts not kept off yet take
    the flag (its songs were off the showcase), returned for the owner to be
    asked about each. Nothing when `source` isn't kept off. Caller commits."""
    if not source.showcase_hidden:
        return []
    return set_showcase_hidden([part for part in dict.fromkeys(parts) if part is not source], True)
