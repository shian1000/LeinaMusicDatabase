"""Whether a title says the song is a version of another - live, a remix, an
acoustic take - as text only; utils/database/versions.py owns the database.
"Boję się (Live)", "Recover (Cid Rim Remix)", "Matylda (na żywo, akustycznie)",
"Engel (extended version)". A marker that only says which release the recording
is on ("Radio Edit", "Album Version", "Studio Version", "Remastered") isn't a version: the same
recording."""
import re
from dataclasses import dataclass

from config.constants import (
    SINGLES_ALBUM,
    VERSION_ACOUSTIC,
    VERSION_DEMO,
    VERSION_EDIT,
    VERSION_EXTENDED,
    VERSION_INSTRUMENTAL,
    VERSION_KARAOKE,
    VERSION_KIND_LABELS,
    VERSION_LIVE,
    VERSION_OTHER,
    VERSION_REMIX,
    VERSIONS_NEEDING_OWN_RELEASE,
)
from utils.common.normalizer import normalize
from utils.common.title_patterns import YOUTUBE_BRACKETED

_BRACKET_RE = re.compile(r"\s*" + YOUTUBE_BRACKETED)
# A spaced dash; what follows the last ones may be a marker (" - Live at Wembley"). Uploaders
# also set one off with halfwidth "ﾉ": "the less i know the better ﾉ slowed + reverb ﾉ"
_SPACED_DASH_RE = re.compile(r"\s+[-–—ﾉ]\s+|,\s+(?=live session\s*$)", re.IGNORECASE)
_NO_BRACKETS_RE = re.compile(r"^[^()\[\]【】（）［］]+$")
# Unbracketed and undashed, only a remix credited "by" someone: "Nice Day remix by Chris Cox".
# Not "<title> <name> remix": "Hip Hop remix", "HELIKOPTER Remix" can't be told from a title
_REMIX_BY_RE = re.compile(r"\s+((?:remix|rmx) by \S[^()\[\]【】（）［］]*)$", re.IGNORECASE)

# The words in their normalize()d form (diacritics folded, Cyrillic kept): "akustinė
# versija" is "akustine versija". Besides Polish and English, the languages of the catalog:
# Lithuanian, Ukrainian / Russian / Belarusian, Serbian / Croatian, Czech / Slovak, Hungarian, German,
# Spanish / Portuguese / Italian. Measured on the catalog before adding (2026-12-03): each
# caught only real markers ("(gyvai)", "(наживо на розмінованому полі)", "(Srpska verzija)").
# The Belarusian "канцэрт" (2026-12-29) wasn't measured.
# Not "živě" ("zive"): Slovak "živé" is any "alive".
# A plain "version": which one is a guess (song_kinds.sure_version())
PLAIN_VERSION_WORDS = (r"version|ver|versio|versione|versao|wersj\w*|versij\w*|verzij\w*|verze|verzia|verzio"
                       r"|fassung|верси\w*|версі\w*")
# An arrangement is another recording, though of no kind of its own: "(Harp Arrangement)",
# "(T. Stirnos aranžuotė)" (song_kinds.sure_version() keeps it apart from the original)
ARRANGEMENT_WORDS = r"arrangement|aranz\w*|аранж\w*"
# A take left off the record, as Leina Radio reads it too: "(Outtake)", "(Get Back Sessions
# Outtake)", "(Rough Mix)", "(Rough)" - not "sessions" alone, nor "(Diamond in the Rough)"
OUTTAKE_WORDS = r"outtakes?|roughs|rough (?:mix|mixes|cut|take|version)|(?<!. )rough(?!.)"
# The recording itself played through an effect: "(8D Audio & Rain Sounds)"
EFFECT_WORDS = r"8d"
# First match wins: "na żywo, akustycznie" is live, "Extended Orchestral Version" extended
_KIND_WORDS = (
    (VERSION_OTHER, OUTTAKE_WORDS),
    # A contest's or a radio's performance: "Eurovision Song Contest 2011", "BBC Session"
    # ("Eurovision Version" is its studio edit: a version, not live)
    (VERSION_LIVE, r"live|na zywo|koncert\w*|concert|eurovision song contest|eurovision \d{4}|sessions?"
                   r"|gyvai|uzivo|nazivo|en vivo|ao vivo|dal vivo|наживо|вживую|живьем|концерт\w*|канцэрт\w*|уживо"),
    (VERSION_ACOUSTIC, r"acoustic|akustycz\w*|akusti\w*|acustic\w*|acoustique|акусти\w*|unplugged"),
    # before instrumental: "Karaoke Instrumental" is sung along to
    (VERSION_KARAOKE, r"karaoke"),
    (VERSION_INSTRUMENTAL, r"instrumental|instrumentalna"),
    (VERSION_DEMO, r"demo"),
    # "slowed + reverb", "sped up", "nightcore": the recording itself changed, like a remix
    (VERSION_REMIX, r"remix|rmx|rework|bootleg|mashup|mix|dub|dubwise|slowed|sped up|nightcore"
                    # "(Deepshader's Reconstruction)", "(High Tone)" (pitched up), Night Tempo's
                    # remixes "(... 100% Pure Remastered)" (0 other titles of 49,457, 2026-12-31)
                    r"|reconstruction|high tone|pure remastered"),
    (VERSION_EXTENDED, r"extended|long version|long mix"),
    (VERSION_EDIT, r"edit"),
    (VERSION_OTHER, rf"{PLAIN_VERSION_WORDS}|{ARRANGEMENT_WORDS}|{EFFECT_WORDS}"),
)
_KIND_RES = [(kind, re.compile(rf"(?:^| )(?:{words})(?: |$)")) for kind, words in _KIND_WORDS]
# Which release, not which recording; "Studio Version" is the original recording, and so is a
# clean / censored / explicit one ("Last Resort (Squeaky Clean Version)", 2026-12-19). A "Studio
# Mix" is another mix, a remix ("I Want Love (Studio Mix)", 281 s, of the 166 s soundtrack track,
# 2026-12-20); "Album / Radio / Single / Original Mix" stay the release's own. "Director's Edit
# Version" is the TV cut the soundtrack has ("The Cruel Angel's Thesis", 2026-12-22)
_SAME_RECORDING_RE = re.compile(
    r"^(?:\d{4} )?(?:radio|album|single|original|(?:squeaky )?clean|explicit|explicit album|censored|uncensored"
    r"|mono|stereo|lp|ep|directors edit|original club(?= mix$)|studio(?! mix))"
    r"(?: (?:edit|version|mix|cut))?$"
    # A country's release: "(UK Radio Edit)" - not a "UK Mix", nor a word that
    # is a language too ("German Single Version" may be sung in it)
    r"|^(?:uk|us|usa|u s|u k|eu|euro|european|american|british|australian|canadian)"
    r" (?:radio|album|single) (?:edit|version)$|(?<!pure )remaster")
# Brackets other readings own: a cover credit, a featured artist
_OTHER_CREDIT_RE = re.compile(r"(?:^| )(?:cover|covered|feat|ft|featuring|with)(?: |$)")

# What a reading depends on: Find versions looks at songs it passed over again when it
# changes (done_checks.forget_when_changed())
READING_RULES = (_KIND_WORDS, _SAME_RECORDING_RE.pattern, _OTHER_CREDIT_RE.pattern)

@dataclass(frozen=True)
class VersionReading:
    """`title` without the marker; `kind` one of constants.VERSION_KINDS;
    `label` the marker as written, None when it only names the kind ("live")."""
    title: str
    kind: str
    label: str | None = None


def version_kind_of(marker: str) -> str | None:
    """The kind of version a marker ("Live Session", "Cid Rim Remix") names,
    None when it names none or only a release ("Radio Edit")."""
    key = normalize(marker)
    if not key or _SAME_RECORDING_RE.search(key) or _OTHER_CREDIT_RE.search(key):
        return None
    return next((kind for kind, words in _KIND_RES if words.search(key)), None)


def names_same_recording(marker: str) -> bool:
    """Does a marker only name a release of the same recording ("Radio Edit", "2011 Remaster")?"""
    return bool(_SAME_RECORDING_RE.search(normalize(marker)))


def _reading(title: str, start: int, end: int, marker: str) -> VersionReading | None:
    kind = version_kind_of(marker)
    rest = re.sub(r"\s{2,}", " ", f"{title[:start]} {title[end:]}").strip(" -–—.,ﾉ")
    if kind is None or not rest:
        return None
    label = marker.strip()
    return VersionReading(rest, kind, None if normalize(label) == normalize(VERSION_KIND_LABELS[kind]) else label)


def read_version(title: str | None) -> VersionReading | None:
    """What `title` says about being a version: its last bracket naming one
    ("Song (Live) (Remastered)" is live), else a spaced-dash suffix ("Song -
    Acoustic Version"), the shortest naming one: "I Love Belarus - Eurovision
    Song Contest 2011 - BBC One" is live, "Eurovision Song Contest 2011 - BBC
    One" its label; else a trailing "remix by X"; None when it says nothing."""
    if not title:
        return None
    for bracket in reversed(list(_BRACKET_RE.finditer(title))):
        if reading := _reading(title, bracket.start(), bracket.end(), bracket[1]):
            return reading
    for dash in reversed(list(_SPACED_DASH_RE.finditer(title))):
        marker = title[dash.end():].strip(" ﾉ")
        if not _NO_BRACKETS_RE.match(marker):
            break
        key = normalize(marker)
        if key in ("rough", "roughs"):
            break  # GFRIEND's song "Rough": the word alone is a marker only in a bracket
        if reading := _reading(title, dash.start(), len(title), marker):
            return reading
        if _SAME_RECORDING_RE.search(key) or _OTHER_CREDIT_RE.search(key):
            break  # "... - Radio Version" names the release: nothing further left is a marker
    if remix := _REMIX_BY_RE.search(title):
        return _reading(title, remix.start(), len(title), remix[1])
    return None


def without_version_label(title: str, label: str | None) -> str:
    """`title` without the version label it ends with or has in a bracket,
    whatever the words mean: "Get Back (Deepshader's Reconstruction)" with
    that label is "Get Back". `title` itself when that would leave nothing."""
    key = normalize(label or "")
    if not key:
        return title
    bracket = next((b for b in reversed(list(_BRACKET_RE.finditer(title))) if normalize(b[1]) == key), None)
    rest = (f"{title[:bracket.start()]} {title[bracket.end():]}" if bracket
            else re.sub(rf"(?:\s+[-–—ﾉ])?\s+{re.escape(label.strip())}\s*$", "", title, flags=re.IGNORECASE))
    return re.sub(r"\s{2,}", " ", rest).strip() or title


def names_version_kind(text: str | None, kind: str | None) -> bool:
    """Does `text` (a whole video or file title, as it came) name a `kind`
    version anywhere, bracket or not: "svadbas - volim te live AV" names a
    live one, "... (miód w uszach Edit)" an edit."""
    if not text or not kind:
        return False
    key = normalize(text)
    return any(words.search(key) for each, words in _KIND_RES if each == kind)


# A concert recording's upload titled with the concert's full date instead of "live":
# "Myslovitz - Wszystkie Narkotyki Świata - NOWOŚĆ 2021 - Forty Kleparz 04.07.2021"
# (a fan's channel, offered first for the studio song, 2026-12-15). Only for video
# titles (video_version()): read_version() reads the catalog's, which this isn't measured on
_CONCERT_DATE_RE = re.compile(
    r"(?<![\d.:/-])(?:\d{1,2}[./-]\d{1,2}[./-](?:19|20)\d{2}|(?:19|20)\d{2}[./-]\d{1,2}[./-]\d{1,2})(?![\d.:/-]?\d)")


def video_version(title: str | None) -> VersionReading | None:
    """read_version() of a YouTube video's title, which also reads a full
    date after the song's name ("... - Forty Kleparz 04.07.2021") as a live
    recording, the date its label."""
    if reading := read_version(title):
        return reading
    date = _CONCERT_DATE_RE.search(title or "")
    rest = title[:date.start()].strip(" -–—|,(") if date else ""
    return VersionReading(rest, VERSION_LIVE, date[0]) if rest else None


def video_names_version(text: str | None, kind: str | None) -> bool:
    """Does a YouTube video's title (and tags) name a `kind` version anywhere -
    names_version_kind(), or a concert's date for a live one (video_version())?"""
    if names_version_kind(text, kind):
        return True
    reading = video_version(text) if kind == VERSION_LIVE else None
    return reading is not None and reading.kind == kind


def version_marker(song) -> str | None:
    """"(Live)", "(Cid Rim Remix)": how a version is marked after its title,
    None for a song that isn't one."""
    kind = getattr(song, "version_kind", None)
    if not kind:
        return None
    return f"({getattr(song, 'version_label', None) or VERSION_KIND_LABELS.get(kind, kind)})"


def title_with_version(song) -> str:
    """"Boję się (Live)": a version's title as shown, written to a file and
    compared when matching; read_version() reads it back. Any other song's
    title as it is."""
    marker = version_marker(song)
    return f"{song.title} {marker}" if marker else song.title


# A release titled only as a live recording: "Live at Leeds", "Live in Gdańsk", "Koncert w
# Jarocinie", "Stones Live" - read_version() needs a bracket or a dash. Not any "Live ..."
# ("Live Through This", "Live and Let Die" are studio records), only one saying where.
_RELEASE_TITLE_RES = {
    VERSION_LIVE: re.compile(r"^(?:live|na zywo|koncert\w*|concert) (?:at|in|from|on|aus|au|w|we|z|ze|na|u|v)(?: |$)"
                             r"|(?:^| )(?:live|na zywo)$"),
    # "MTV Unplugged", "The Acoustic Album": the word anywhere
    VERSION_ACOUSTIC: dict(_KIND_RES)[VERSION_ACOUSTIC],
}


def reads_as_version(title: str | None, kind: str) -> bool:
    """Does a release's or recording's title say it is a `kind` version - by
    its marker ("The Last Time (Live at the Beacon Theatre)", "Hits - Live")
    or, for a release, by what it is titled ("Live at Leeds")?"""
    if not title:
        return False
    reading = read_version(title)
    if reading is not None and reading.kind == kind:
        return True
    pattern = _RELEASE_TITLE_RES.get(kind)
    return bool(pattern and pattern.search(normalize(title)))


def version_needing_own_release(song) -> str | None:
    """The song's version kind when a lookup by its artist and title can't
    tell it from the original (constants.VERSIONS_NEEDING_OWN_RELEASE), else None."""
    kind = getattr(song, "version_kind", None)
    return kind if kind in VERSIONS_NEEDING_OWN_RELEASE else None


def lookup_fits_version(song, titles, release_kind: str | None = None, matched_artist: str | None = None) -> bool:
    """May an album or year an artist-and-title lookup found be saved on
    `song` without asking? Always for a song that isn't such a version
    (version_needing_own_release()) nor a cover; for a version, only when the
    release found is that kind of version too: one of `titles` (the release's,
    the matched recording's) reads so, or the source says (`release_kind`, e.g.
    MusicBrainz's "Live" release group). For a cover (covered_artist_id /
    covered_title) only when the source names the release's artist
    (`matched_artist`, checked by the lookup to be the song's own performer),
    or it is the "Singles" fallback, no release. Else the owner reviews the
    value, but a version's album is passed over unasked - a live take
    otherwise gets the studio single's album and year,
    "Sati Akura - Gurenge (LiSA cover)" got LiSA's EP and its 2019 (2026-12-18)."""
    if (getattr(song, "covered_artist_id", None) or getattr(song, "covered_title", None)) \
            and not matched_artist and SINGLES_ALBUM not in titles:
        return False
    kind = version_needing_own_release(song)
    return kind is None or release_kind == kind or any(reads_as_version(title, kind) for title in titles)


def own_release_kind(song) -> str | None:
    """What a song whose found release lookup_fits_version() may hold is, for
    the messages and the review: its version kind, "cover", or None."""
    if kind := version_needing_own_release(song):
        return kind
    return "cover" if getattr(song, "covered_artist_id", None) or getattr(song, "covered_title", None) else None
