"""Whether a title says the song is a cover and of whom, as text only - no
database, utils/database/covers.py owns that. "Creep (Radiohead cover)", "Gaz
(cover Bunker 84)", "Chop Suey (System of a Down) Jazz Cover", and "Look At Me
Now (Cover by Karmin)", where the name is the performer and the stored artist
the one covered."""
import re
from collections.abc import Callable
from dataclasses import dataclass

from utils.common.normalizer import normalize
from utils.common.title_patterns import YOUTUBE_BRACKETED
from utils.common.version_names import title_with_version

_COVER = r"(?<!\w)(?:cover|кавер)(?!\w)"
_COVER_RE = re.compile(_COVER, re.IGNORECASE)
# "Twinz (Deep Cover '98)" is that song's name
_NOT_A_COVER_RE = re.compile(r"(?<!\w)(?:deep|under|take)\s+cover(?!\w)|(?<!\w)cover\s+(?:me|up)(?!\w)", re.IGNORECASE)
_BRACKET_RE = re.compile(YOUTUBE_BRACKETED)
# "Cover My Face": the word in the middle of the title's words is a verb
_COVER_IN_WORDS_RE = re.compile(rf"{_COVER}\s+(?!of\b|by\b)\w", re.IGNORECASE)
_COVERED_BY_RE = re.compile(r"^\s*cover(?:ed)?\s+by\s+(.+?)\s*$", re.IGNORECASE)
_COVER_FIRST_RE = re.compile(rf"^\s*{_COVER}\s+(?:of\s+)?(.+?)\s*$", re.IGNORECASE)
_NAME_THEN_COVER_RE = re.compile(rf"^(.*?)\s*{_COVER}(.*)$", re.IGNORECASE | re.DOTALL)
_TRAILING_COVER_RE = re.compile(rf"^(.*?)[\s\-–—|:]*{_COVER}[\s.]*$", re.IGNORECASE | re.DOTALL)
_NAME_SEPARATOR_RE = re.compile(r"\s+[-–—]\s+")
# Words saying how it's played, not whose it is
_STYLE_WORDS = frozenset({
    "acoustic", "akustycznie", "band", "bardcore", "bluegrass", "epic", "guitar", "instrumental", "jazz", "live", "metal",
    "orchestral", "piano", "rock", "song", "synthwave", "ukrainian", "violin", "vintage", "vocal", "80s", "90s",
    "medieval",
})
_EDGES = " -–—|:;,./~•·"
# A possessive ending the name before "cover" / "song": "(David Bowie's cover)",
# "(cover of David Bowie's song)" - a letter before it, not "The B-52's"
_POSSESSIVE_RE = re.compile(r"(?<=[^\W\d_])['’`]s$", re.IGNORECASE)


@dataclass(frozen=True)
class CoverReading:
    """`title`: without the credit, when the credit was understood; else the
    title unchanged. `covered`: the name given as the original artist, None
    when the title only says it's a cover. `performer`: the name given as who
    plays it, when that isn't the entry's artist ("Cover by Karmin")."""
    title: str
    covered: str | None = None
    performer: str | None = None
    credit_read: bool = False


def _drop_last_style_words(words: list[str]) -> None:
    """In place, with the separators between them. "style" itself only after
    such a word: "Medieval Style", not "Gangnam Style"."""
    keys = [word.strip(_EDGES).lower() for word in words]
    while keys and (not keys[-1] or keys[-1] in _STYLE_WORDS
                    or keys[-1] == "style" and keys[-2:-1] and keys[-2] in _STYLE_WORDS):
        keys.pop()
    del words[len(keys):]


def _without_style(text: str) -> str:
    words = text.split()
    _drop_last_style_words(words)
    while words and words[0].strip(_EDGES).lower() in _STYLE_WORDS:
        words.pop(0)
    return " ".join(words).strip(_EDGES)


def _same_person(name: str | None, artist: str | None) -> bool:
    """"Anna" of "annapantsu", "Gingertail" of "Alina Gingertail"."""
    first, second = normalize(name or ""), normalize(artist or "")
    return bool(first and second) and (first in second or second in first)


def _cut(title: str, start: int, end: int) -> str:
    return re.sub(r"\s{2,}", " ", f"{title[:start]} {title[end:]}").strip(_EDGES)


def _without_possessive(name: str | None, known_artist: Callable[[str], str | None] | None) -> str | None:
    """`name` without a possessive "'s" / "’s" ending it (2026-11-18: "Heroes
    (David Bowie's cover)" made an artist "David Bowie's"); kept after a digit
    ("The B-52's") or when `known_artist` knows the whole name."""
    if not name or not _POSSESSIVE_RE.search(name) or (known_artist and known_artist(name)):
        return name
    return _POSSESSIVE_RE.sub("", name).strip(_EDGES) or name


def _name_of_bracket(inside: str, known_artist=None) -> tuple[str | None, bool]:
    """The covered artist a bracket holding "cover" names, and whether the
    bracket was understood at all (False: something else follows the word)."""
    if (first := _COVER_FIRST_RE.match(inside)) and not _NAME_THEN_COVER_RE.match(inside)[1].strip(_EDGES):
        return (_without_possessive(_without_style(first[1]), known_artist) or None), True
    match = _NAME_THEN_COVER_RE.match(inside)
    if _without_style(match[2]):
        return None, False
    # "Bonnie Tyler - Holding out for a hero cover song": the name comes first
    name = _without_possessive(_without_style(_NAME_SEPARATOR_RE.split(match[1])[0]), known_artist)
    return (name or None), True


def _read_bracket(title: str, bracket: re.Match, artist: str | None, known_artist=None) -> CoverReading | None:
    inside = bracket[1]
    if by := _COVERED_BY_RE.match(inside):
        rest = _cut(title, *bracket.span())
        named = list(_BRACKET_RE.finditer(rest))
        # "Gravity (Sara Bareilles) 【covered by Anna】"
        if named and named[-1].end() == len(rest):
            return CoverReading(_cut(rest, *named[-1].span()), named[-1][1].strip(),
                                None if _same_person(by[1], artist) else by[1], True)
        if _same_person(by[1], artist):
            return CoverReading(rest, None, None, True)
        return CoverReading(rest, artist, by[1], True)
    if not _COVER_RE.search(inside) or _NOT_A_COVER_RE.search(inside):
        return None
    name, understood = _name_of_bracket(inside, known_artist)
    if not understood:
        return CoverReading(title)
    rest = _cut(title, *bracket.span())
    if not rest:
        return CoverReading(title)
    # "Dirge for the Planet (Gingertail Cover)" by Alina Gingertail names who plays it
    if name and _same_person(name, artist):
        return CoverReading(rest, None, None, True)
    return CoverReading(rest, name, None, True)


def read_cover(artist: str | None, title: str | None,
               known_artist: Callable[[str], str | None] | None = None) -> CoverReading | None:
    """What `title` says about being a cover, None when it says nothing.
    `known_artist` (a name -> the artist's stored name, or None) lets a credit
    with no bracket be told from the title: "Crazy in Love Beyonce Cover",
    and keeps a known name ending in "'s" whole (_without_possessive())."""
    if not title or not _COVER_RE.search(title.replace("covered by", "cover").replace("Covered by", "cover")):
        return None
    if _NOT_A_COVER_RE.search(title):
        return None
    for bracket in _BRACKET_RE.finditer(title):
        if reading := _read_bracket(title, bracket, artist, known_artist):
            return reading
    trailing = _TRAILING_COVER_RE.match(title)
    if not trailing:
        return None if _COVER_IN_WORDS_RE.search(_BRACKET_RE.sub(" ", title)) else CoverReading(title)
    before = trailing[1].rstrip(_EDGES)
    words = before.split()
    _drop_last_style_words(words)
    bare = " ".join(words)
    # "Chop Suey (System of a Down) Jazz Cover"
    named = list(_BRACKET_RE.finditer(bare))
    if named and named[-1].end() == len(bare):
        rest = _cut(bare, *named[-1].span())
        return CoverReading(rest, named[-1][1].strip(), None, True) if rest else CoverReading(title)
    if known_artist:
        for start in range(1, len(words)):
            if name := known_artist(" ".join(words[start:])):
                if _same_person(name, artist):
                    break
                return CoverReading(" ".join(words[:start]).strip(_EDGES), name, None, True)
    # "Plastic Love Cover": nothing but the word; anything else may be a name
    if bare and bare == before or len(words) != len(before.split()):
        return CoverReading(bare.strip(_EDGES) if known_artist else title, None, None, bool(known_artist))
    return CoverReading(title)


def covered_artist_name(song) -> str | None:
    """The name of the artist `song` is a cover of, or None."""
    return getattr(getattr(song, "covered_artist", None), "name", None)


def cover_credit(name: str) -> str:
    return f"({name} cover)"


def title_with_cover(song) -> str:
    """"Crazy in Love (Beyoncé cover)": how a cover's title is shown and
    written to a file, which read_cover() reads back. The original's title
    stands in only when there's no artist: "(Bella Ciao cover)". A version's
    marker comes first ("Creep (Live) (Radiohead cover)", version_names)."""
    title = title_with_version(song)
    name = covered_artist_name(song) or getattr(song, "covered_title", None)
    return f"{title} {cover_credit(name)}" if name else title
