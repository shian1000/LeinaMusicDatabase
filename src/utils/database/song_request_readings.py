"""
What a requested song's artist and title may stand for: readings of the names
as sent and of its YouTube video's title, channel and description, as
(artist, title) suggestions (inbox_song_requests.collect_song_request_cases()).

A request may carry a YouTube video's channel as the artist and the whole
video title as the title ("familyboombox" / "Бумбокс - Твiй на 100%"; Leina
Radio's YouTube search results did that), or a label's channel ("Fueled By
Ramen" / "Travie McCoy: Billionaire ft. Bruno Mars"). When the title is
"<artist> - <title>" or "<artist>: <title>" and the request's artist is none
the database knows (or none at all), the case suggests the split
(`suggested`), the artist from the title known to the database or not; when
the request's artist is a known one, only if the title names that same
artist (a synonym, as with familyboombox). A title naming no artist with a
channel that is one of a known artist's other names ("familyboombox" /
"Ангела (feat. Крихітка)") suggests that artist as the database spells it.
A title with no separator at all that starts with artists the database
knows by exactly that name, joined by "і" / "&" / "x" / ... ("фан Тіна
кароль" / "Бумбокс і Тіна Кароль Безодня" -> "Бумбокс & Тіна Кароль" /
"Безодня") suggests that split too; an artist the database doesn't know
counts only when the channel's name holds it (here "Тіна Кароль"), and at
least one must be known - where an unknown name ends is a guess otherwise.
A request with no artist at all (a file on the phone whose tags have none,
named "Title Artist") whose title ends with an artist the database knows by
exactly that name ("Arriving somewhere but not here Porcupine Tree") suggests
that split as well - only then, since a channel's own name is the likelier
artist. A whole title that is an artist the database knows by exactly that
name (brackets aside), with an artist it doesn't know, suggests the two swapped. When the
database knows neither, the owner's review (never the automatic pass) asks MusicBrainz for those
two readings, a swap or an artist the title starts with (musicbrainz_suggestion()). A request from
Spotify gets none of those - its artist is a real credit, not a channel - only
the same names without the artists Spotify also lists that the title already
credits, a guest or the remixer (spotify_credits()); its track page goes on
the song (spotify_url) when it has none. The review offers it first, and the "already in the database" check uses it
too.

A YouTube request whose artist is a generic Topic channel ("Release" - YouTube
files an auto-generated upload there when it can't attach it to an artist's
channel) has the real artists only in the video's description, on a
"<Title> · <Artist> · <Artist 2>" line (Leina Radio sends just the bare
title). When nothing else settles such a case, the description is fetched
(yt-dlp) and each credited artist is suggested as the main one, the others
as featured in the title (`suggested`, then `also_suggested`): the one with
most songs in the database first, since the description's order isn't the
main artist first ("Śniadanie · Natalia Przybysz · Fisz Emade Tworzywo").
Each is spelt as the database spells it, and a name it doesn't know that is
known artists side by side is split into them ("Fisz Emade Tworzywo" ->
"Fisz / Emade / Tworzywo Sztuczne"). The rejected-before and "already in the
database" checks try every suggestion.

A YouTube request whose title is only an upload annotation ("Glow" /
"Lyric Video (English / French)": Leina Radio split "Glow - Lyric Video
(English / French)" as "Artist - Title", the artist being only the
channel, "Attic Ocean") gets the video's title and channel fetched (yt-dlp)
and read the way the playlist import reads them (build_metadata_from_item()),
suggesting "Attic Ocean" / "Glow". Also only when nothing else settles it.
"""

import re
from functools import cache

from config.constants import (
    ARTIST_JOINING_WORDS,
    DUPLICATE_TITLE_EXTRA_JUNK,
    DUPLICATE_VERSION_WORDS,
    RECORD_LABEL_CHANNELS,
    REQUEST_TITLE_UPPERCASE_JUNK,
    SONG_REQUEST_CHANNEL_SPELLING_MIN_LETTERS,
    SONG_REQUEST_CHANNEL_SPELLING_MIN_SIMILARITY,
    SONG_REQUEST_COLON_ARTIST_MAX_WORDS,
    SONG_REQUEST_CREDIT_SPLIT_MAX_WORDS,
    SONG_REQUEST_LONE_TITLE_ARTIST_MIN_CHARS,
    SONG_REQUEST_SURNAME_MIN_CHARS,
    SONG_REQUEST_TITLE_ARTIST_MAX_WORDS,
    SUBTITLE_LANGUAGE_WORDS,
    SUBTITLE_UPLOAD_MARKER_WORDS,
    SUBTITLE_UPLOAD_WORDS,
    TITLE_JUNK_SUFFIXES,
    UPLOAD_TAIL_WORDS,
    VERSION_REMIX,
)
from utils.common.normalizer import and_word_key, name_key, normalize
from utils.common.sanitize import strip_producer_credit, strip_trailing_junk_suffix
from utils.common.text_utils import strip_track_number_prefix
from utils.common.title_patterns import FEAT_WORD
from utils.common.version_names import read_version
from utils.database.datatables import AdditionalSongArtist, Song
from utils.database.latin_names import artist_synonyms
from utils.database.song_request_case import (
    SOURCE_SPOTIFY,
    SongRequestCase,
    cached_video_info,
    description_credits,
    is_generic_channel_artist,
    video_channel,
    video_info,
)

# Where a suggestion comes from (shown in the review)
SUGGESTED_FROM_TITLE = "the title starts with the artist"
SUGGESTED_FROM_SWAP = "the title is a known artist's name"
SUGGESTED_FROM_DESCRIPTION = "credited in the YouTube video's description"
SUGGESTED_FROM_CHANNEL = "the YouTube video's title and channel"
SUGGESTED_FROM_SPOTIFY = "Spotify's other artists are the title's guests"
SUGGESTED_FROM_CHANNEL_START = "the channel's name starts with a known artist's"
SUGGESTED_FROM_JOINED = "the request's artist and title are one title of the database"
SUGGESTED_FROM_CLEANED = "the title without what an upload adds"
SUGGESTED_FROM_CO_ARTIST = "the title starts with another known artist"
SUGGESTED_FROM_TAGGED = "the request's artist is the start of the video's title, the channel its artist"
SUGGESTED_FROM_DESCRIBED = "the title only describes the song, the artist part is its title, the channel its artist"
SUGGESTED_FROM_PIPE = "the video's title names them at its \"|\""
SUGGESTED_FROM_ARTIST_FIELD = "the request's artist is a title and its artist, its title only describes the upload"
SUGGESTED_FROM_TV_CHANNEL = "the video's title starts with the artist whose TV channel it is on"
SUGGESTED_FROM_CHANNEL_SPELLING = "the request's artist is the video's channel name spelt otherwise"
# What separates the artist from the title inside a video's title
TITLE_ARTIST_SEPARATOR = re.compile(r"\s+[-–—]\s+")
# ... or, when there's no dash, a colon right after the artist
_TITLE_ARTIST_COLON = re.compile(r":\s+")
# ... or, with neither, the words of a title starting with artists ("," apart)
TITLE_WORD = re.compile(r"[^\s,]+|,")
BRACKETED = re.compile(r"\([^)]*\)?|\[[^\]]*\]?")
_TITLE_ARTIST_JOINERS = {*ARTIST_JOINING_WORDS, "&", "x", ",", "+", "/", "vs", "vs."}
# No title ends in these: the words after them are its end, not an artist
_NEVER_LAST_WORDS = {"a", "an", "the", "of", "my", "your", "our"}
# A guest credit begun and not closed by a bracket: "Despacito ft."
_OPEN_FEAT_RE = re.compile(rf"(?:^|\s){FEAT_WORD}(?:\s|$)", re.IGNORECASE)
# How Spotify joins a track's artists
_SPOTIFY_ARTIST_SEPARATOR = ", "


def suggested_artist_title(artist: str | None, title: str | None, matcher) -> tuple | None:
    """(artist, title) when `title` is "<artist> - <title>" (or "<artist>:
    <title>", the artist part short) and `artist` is one the database doesn't
    know (a YouTube channel, a label) or the same artist as the title's:
    "familyboombox" (Бумбокс's synonym) / "Бумбокс - Твiй на 100%" ->
    ("Бумбокс", "Твiй на 100%"); "Fueled By Ramen" / "Travie McCoy:
    Billionaire ft. Bruno Mars" -> ("Travie McCoy", "Billionaire ft. Bruno
    Mars"). The title's artist is given as the database spells it when it
    knows it. A title with no artist in it keeps the title, with the artist
    as the database spells it when `artist` is one of its other names
    ("familyboombox" / "Ангела" -> ("Бумбокс", "Ангела")), unless it starts
    with known artists (_artists_at_start()), or - asked with no artist at
    all, a file on the phone named "Title Artist", or by a channel the
    database doesn't know ("sonka1965" / "Zacznij od Bacha Zbigniew
    Wodecki") - ends with one (_artist_at_end()), or is swapped with an unknown artist
    (_swapped_artist_title()). A channel named a known artist's name and a
    channel affix ("PomplamooseMusic", "OfficialClutch":
    channel_base_name()) is that artist too. A title is read without its
    edge punctuation and a record label's part ("- Eslabon Armado y Peso
    Pluma - DEL Records 2023": without_label_parts()), and split at a colon
    only when `artist` doesn't credit several artists ("Sandfall Interactive
    and Lorien Testard" / "Clair Obscur: Expedition 33" is a work's title -
    the review asks MusicBrainz instead, musicbrainz_suggestion()). None
    otherwise - a known artist's channel uploading another artist's song is
    left as asked. Never a reading whose title is only a version word
    ("Gothic" / "REMIX" out of "[REMIX] SIEKAM CEBULKĘ" / "GOTHIC REMIX",
    2026-12-02), nor one for a request whose artist starts with a junk tag
    ("[REMIX] ...": the start of a video title, read by
    tagged_channel_suggestion() instead). An artist that is a title and its
    artist is split when the title only describes the upload
    (artist_field_reading())."""
    if leading_tag(artist) is not None:
        return None
    if (split := artist_field_reading(artist, title, matcher)) is not None:
        return split
    reading = _suggested_artist_title(artist, title, matcher)
    if reading is None or is_version_only(reading[1]) or not BRACKETED.sub("", reading[0] or "").strip():
        return None
    # A side cut out of a bracket is no name: "Need for speed Underground 2
    # (Snoop dogg feat. the doors" / "Riders on the Storm)" (2026-12-09)
    if not all(_brackets_balanced(side) for side in reading):
        return None
    return None if _no_title_left(reading[1]) else reading


def artist_field_reading(artist: str | None, title: str | None, matcher) -> tuple | None:
    """(artist, title) out of a request's artist "<title> - <artist>" (or the
    other way round), when its title says only what the upload is and the
    database knows exactly one side as an artist: Leina Radio cut "Behind
    Blue Eyes - Limp Bizkit -- Tradução PT-BR e Clip." at its last dash
    (2026-12-25). None otherwise."""
    if not (_subtitle_upload_only(title or "") or normalize(title or "") in CLIP_WORDS):
        return None
    sides = _split_title(artist or "", colon=False)
    known = [known_exactly(side, matcher) for side in sides or ()]
    if sum(k is not None for k in known) != 1:
        return None
    at = 0 if known[0] is not None else 1
    return known[at].name, sides[1 - at]


# What leaves no title: punctuation, and years beside a bracket ("(Audio
# 1994)", "(audio) - 1995" split off "Đurđevdan - ..." / "Kalashnjikov - ...";
# "1979" alone is a title)
_PUNCTUATION_RE = re.compile(r"[\W_]+")
_YEAR_WORD_RE = re.compile(r"\b(?:19|20)\d\d\b")
_JUNK_ONLY_KEYS = {normalize(p) for p in TITLE_JUNK_SUFFIXES}


def _subtitle_upload_only(text: str) -> bool:
    """Whether `text` is only a subtitled / lyrics upload's words, one of
    them a marker ("English Sub & Singable Lyrics", "Eng Subs"); "Lyrics"
    alone isn't."""
    words = normalize(text).split()
    return (bool(words) and all(w in SUBTITLE_UPLOAD_WORDS for w in words)
            and any(w in SUBTITLE_UPLOAD_MARKER_WORDS for w in words))


def _no_title_left(title: str | None) -> bool:
    # Upload junk counts as none: "(Controlling Crowds) *CD Quality*", "(Live) HD",
    # "English Sub & Singable Lyrics"
    bare = _STARRED_UPLOAD_TAG_RE.sub("", BRACKETED.sub("", title or ""))
    if not _PUNCTUATION_RE.sub("", bare) or normalize(bare) in _JUNK_ONLY_KEYS or _subtitle_upload_only(bare):
        return True
    return bare != (title or "") and not _PUNCTUATION_RE.sub("", _YEAR_WORD_RE.sub("", bare))


_QUOTES = "\"“”„«»"
_QUOTED_RE = re.compile(rf"[{_QUOTES}][^{_QUOTES}]+[{_QUOTES}]$")
# An album named as a film's music, two words before "Score" ("The Score" is a song)
_SCORE_RE = re.compile(r"\S (?:\S+ score|soundtrack|ost)$")


def _suggested_artist_title(artist: str | None, title: str | None, matcher) -> tuple | None:
    title = without_label_parts(title or "")
    parts = _split_title(title, colon=not credits_several_artists(artist))
    if parts is None:
        at_start = _artists_at_start(artist, title, matcher)
        if at_start is not None:
            return at_start
        swapped = _swapped_artist_title(artist, title, matcher)
        if swapped is not None:
            return swapped
        # A channel music.db doesn't know may be an uploader's, a known
        # artist's name ending the title the likelier artist: "sonka1965" /
        # "Zacznij od Bacha Zbigniew Wodecki" (2026-12-01)
        uploader = artist and not is_generic_channel_artist(artist) and matcher.artist(artist) is None
        at_end = _artist_at_end(title, matcher, artist) if not artist or uploader else None
        if at_end is not None:
            return at_end
        co_artist = co_artist_reading(artist, title, matcher)
        if co_artist is not None:
            return co_artist
        known = (_known_by_other_name(artist, matcher) or _known_by_channel_name(artist, matcher)
                 or known_at_channel_start(artist, matcher))
        return (known.name, title) if known is not None and title else None
    in_title = matcher.artist(parts[0])
    asked = matcher.artist(artist) if artist else None
    if asked is not None and (in_title is None or asked.id != in_title.id):
        return None
    # "<title> - <known artist>": "L'homme armé" / "The Armed Man - Karl
    # Jenkins" was read as the artist "The Armed Man" (2026-12-11)
    if in_title is None and (at_end := known_exactly(parts[1], matcher)) is not None \
            and known_exactly(parts[0], matcher) is None:
        return at_end.name, parts[0]
    # The album stands last, the title before the artist: "03 I Never Woke Up In
    # Handcuffs Before" / "Hans Zimmer - Sherlock Holmes Score" (2026-12-27),
    # ""Refugee"" / "Tom Petty & The Heartbreakers - DAMN THE TORPEDOES". Not any
    # artist field: "Fifa 2000 Soundtrack" / "Gay Dad - Joy!", "KARAOKE" / "Łzy - ..."
    if (artist and asked is None and known_exactly(parts[0], matcher, key=and_word_key) is not None
            and (_SCORE_RE.search(normalize(parts[1])) or _QUOTED_RE.match(artist.strip()))):
        return in_title.name, re.sub(r"^0\d\s+", "", strip_track_number_prefix(artist.strip().strip(_QUOTES)))
    return (in_title.name if in_title is not None else parts[0]), parts[1]


# Words a title made only of them names a version, not a song ("GOTHIC
# REMIX" alone, "Live"): never a reading's title
_VERSION_ONLY_WORDS = DUPLICATE_VERSION_WORDS | {"remixed", "mixed", "cover", "covered", "reprise", "vip", "bootleg",
                                                 "mashup", "nightcore", "slowed", "reverb", "sped", "up", "official",
                                                 "original", "club", "short", "long", "full", "verzija", "wersja",
                                                 "versija", "versione", "versión", "remastered"}


def is_version_only(title: str | None) -> bool:
    """Whether `title`, brackets aside, is a version word ("REMIX", "Live",
    "Club Mix", "Edit") with at most one other word before it ("GOTHIC
    REMIX": a remix's name, not the song's) - no song's title."""
    words = normalize(BRACKETED.sub(" ", title or "")).split() or normalize(title or "").split()
    if not words:
        return False
    if all(w in _VERSION_ONLY_WORDS for w in words):
        return True
    return len(words) == 2 and words[-1] in DUPLICATE_VERSION_WORDS


# A tag in brackets heading a request's artist: "[REMIX] SIEKAM CEBULKĘ"
# (Leina Radio cut "[REMIX] SIEKAM CEBULKĘ - GOTHIC REMIX" at its dash, the
# real artist being the channel), "[OFFICIAL VIDEO] ..."
_LEADING_TAG_RE = re.compile(r"^\s*[\[(【]([^\])】]{1,30})[\])】]\s*(\S.*)$")
_TAG_WORDS = _VERSION_ONLY_WORDS | {"video", "audio", "lyrics", "lyric", "hd", "hq", "4k", "new", "premiere",
                                    "nowosc", "teledysk", "clip", "music", "mv", "visualizer", "visualiser", "explicit",
                                    "free", "download", "out", "now"}


def leading_tag(artist: str | None) -> tuple[str, str] | None:
    """(tag, the rest) when `artist` starts with a bracket of version or
    upload words only ("[REMIX] SIEKAM CEBULKĘ" -> ("REMIX", "SIEKAM
    CEBULKĘ")) - junk, never an artist's name; else None."""
    match = _LEADING_TAG_RE.match(artist or "")
    if match is None:
        return None
    words = normalize(match[1]).split()
    return (match[1].strip(), match[2].strip()) if words and all(w in _TAG_WORDS for w in words) else None


def known_at_channel_start(artist: str | None, matcher):
    """The database artist a channel's name starts with, by exactly its
    name / Latin form / synonym, followed by a channel affix or a quoted or
    bracketed title: "Miki Matsubara Official "stay with me"" -> 松原みき
    (Latin form "Miki Matsubara", 2026-12-02). None for anything else, a
    known artist's whole name or a short one."""
    words = (artist or "").split()
    for count in range(min(len(words) - 1, SONG_REQUEST_TITLE_ARTIST_MAX_WORDS), 0, -1):
        head, after = " ".join(words[:count]), words[count]
        if not (after.casefold() in ("official", "music", "vevo", "topic", "-") or after[:1] in "\"'“”„«([【"):
            continue
        if len(name_key(head)) < SONG_REQUEST_LONE_TITLE_ARTIST_MIN_CHARS:
            return None
        known = known_exactly(head, matcher)
        if known is not None:
            return known if known_exactly(artist, matcher) is None else None
    return None


# "Bregovic -Byłam Różą": a dash with no space after it (or before it)
_ATTACHED_DASH_RE = re.compile(r"^(?P<head>[^\-–—]*?\S)\s*[-–—]\s*(?P<rest>\S.*)$")


def co_artist_reading(artist: str | None, title: str, matcher) -> tuple | None:
    """("<artist> & <other>", rest) for a known artist's request whose title
    is "<other artist> -<title>" with the dash run into a word (Leina Radio
    split only at " - ") and the other artist known by exactly its name or by
    its surname alone ("Kayah" / "Bregovic -Byłam Różą" -> "Kayah & Goran
    Bregović" / "Byłam Różą", 2026-12-02; the split review makes them two
    artists). None otherwise."""
    asked = known_exactly(artist, matcher) if artist else None
    match = _ATTACHED_DASH_RE.match(title or "")
    if asked is None or match is None or TITLE_ARTIST_SEPARATOR.search(title):
        return None
    head, rest = match["head"].strip(), match["rest"].strip()
    other = known_exactly(head, matcher) or _known_by_surname(head, matcher)
    if other is None or other.id == asked.id or not BRACKETED.sub("", rest).strip():
        return None
    return f"{asked.name} & {other.name}", rest


def _known_by_surname(name: str, matcher):
    """The one database artist whose name ends with `name` as a whole last
    word, at least SONG_REQUEST_SURNAME_MIN_CHARS long ("Bregovic" -> "Goran
    Bregović"); None for none, several, or a name of more words."""
    session = getattr(matcher, "session", None)
    key = normalize(name)
    if session is None or " " in key or len(key) < SONG_REQUEST_SURNAME_MIN_CHARS:
        return None
    from utils.database.datatables import Artist
    found = [a for a in session.query(Artist).all() if normalize(a.name or "").endswith(" " + key)]
    return found[0] if len(found) == 1 else None


def spotify_credits(artist: str | None, title: str | None) -> tuple | None:
    """(artist, title) of a Spotify request without the artists its title
    already credits - a guest ("Petite Meller, Oslo Green" / "Watson (feat.
    Oslo Green)") or the remixer ("Petite Meller, Marlon Hoffstadt" / "High
    Forever - Marlon Hoffstadt Remix"): Spotify lists them among the
    artists too. The first artist always stays; None when nothing goes."""
    parts = (artist or "").split(_SPOTIFY_ARTIST_SEPARATOR)
    title_words = f" {normalize(title or '')} "
    kept = [parts[0], *(p for p in parts[1:] if f" {normalize(p)} " not in title_words)]
    return (_SPOTIFY_ARTIST_SEPARATOR.join(kept), title) if len(kept) < len(parts) else None


def _known_by_other_name(artist: str | None, matcher):
    """The database artist `artist` is a synonym or the Latin form of - not
    just its name spelt another way, and never a fuzzy guess - else None."""
    known = matcher.artist(artist) if artist else None
    if known is None or name_key(artist) == name_key(known.name):
        return None
    return known if name_key(artist) in {name_key(n) for n in artist_synonyms(known)} else None


# A channel's name around an artist's (owner's cases 2026-11-26:
# "PomplamooseMusic", "OfficialClutch") - only these affixes: "Records",
# "TV", "Band" also end real names ("... TV" only when the video's title names
# the rest: tv_channel_suggestion()). Spaced any case, or run on CamelCase
_CHANNEL_AFFIX_RES = (
    re.compile(r"^official[\s_.-]+(?P<name>\S.*)$", re.IGNORECASE),
    re.compile(r"^(?:Official|OFFICIAL)(?P<name>[A-Z0-9].*)$"),
    re.compile(r"^(?P<name>.*\S)[\s_.-]+(?:official|music|vevo)$", re.IGNORECASE),
    re.compile(r"^(?P<name>.*[a-z0-9])(?:Official|Music)$"),
    re.compile(r"^(?P<name>.*\S)(?:VEVO|Vevo)$"),
)


def channel_base_name(artist: str | None) -> str | None:
    """The name a channel's name is made of with a channel affix -
    "Official" before or after it, "Music" or "VEVO" after it, spaced or
    CamelCase ("PomplamooseMusic" -> "Pomplamoose", "OfficialClutch" ->
    "Clutch", "AdeleVEVO" -> "Adele"); None for any other name or too short
    a rest."""
    for pattern in _CHANNEL_AFFIX_RES:
        match = pattern.match((artist or "").strip())
        if match and len(name_key(match["name"])) >= SONG_REQUEST_LONE_TITLE_ARTIST_MIN_CHARS:
            return match["name"].strip(" _.-")
    return None


def on_own_channel(info: dict | None, artist: str | None) -> bool:
    """Whether a video (video_info()) is on `artist`'s "- Topic" or VEVO
    channel: the request's artist is a performer then, no uploader."""
    channel = (info or {}).get("channel") or (info or {}).get("uploader") or ""
    base = channel_base_name(channel) or re.sub(r"\s-\s*topic\s*$", "", channel, flags=re.IGNORECASE)
    return base != channel and bool(name_key(artist or "")) and name_key(base) == name_key(artist)


def _known_by_channel_name(artist: str | None, matcher):
    """The database artist named exactly as the channel `artist` without its
    affix (channel_base_name()), when `artist` itself isn't a known artist."""
    base = channel_base_name(artist)
    if base is None or known_exactly(artist, matcher) is not None:
        return None
    return known_exactly(base, matcher)


def credits_several_artists(artist: str | None) -> bool:
    """Whether a request's artist reads as a credit of several artists
    ("Sandfall Interactive and Lorien Testard", "A & B") - real artists,
    not a channel's name."""
    if not artist:
        return False
    from utils.common.artist_credits import JOINING_WORD_SEPARATOR, propose_artist_split
    proposal = propose_artist_split(JOINING_WORD_SEPARATOR.sub(" & ", artist))
    return proposal is not None and len(proposal.names) >= 2


# What a cut video title may still have at its ends: Leina Radio cut "Ella
# Baila Sola - Eslabon Armado y Peso Pluma - DEL Records 2023" at its first
# dash. No dots: "APT." ends in one
EDGE_PUNCTUATION_RE = re.compile(r"^[\s\-–—|:•·]+|[\s\-–—|:•·]+$")
# A part naming only a record label and a year, never a song: "DEL Records
# 2023" (without the year it may be one: "Broken Records")
LABEL = r"[^\s\-–—|][^\-–—|]{0,40}?\s(?:records|recordings)\s*[(\[]?(?:19|20)\d\d[)\]]?"
_TRAILING_LABEL_RE = re.compile(r"\s+[-–—|]\s+" + LABEL + r"$", re.IGNORECASE)
_LEADING_LABEL_RE = re.compile(r"^" + LABEL + r"\s+[-–—|]\s+", re.IGNORECASE)
# An upload's quality tag between stars at the end: "Bullets - Archive
# (Controlling Crowds) *CD Quality*" (2026-12-03: read as the title "(Controlling
# Crowds) *CD Quality*")
_STARRED_UPLOAD_TAG_RE = re.compile(
    r"(?:\s*\*+\s*(?:cd quality|high quality|best quality|hq|hd|4k|flac|lossless|320\s*kbps|new|official)\s*\*+)+\s*$",
    re.IGNORECASE)


def without_label_parts(title: str) -> str:
    """`title` without the punctuation at its ends, a starred quality tag
    at its end ("*CD Quality*") and a first or last
    " - " part that only names a record label and a year: "- Eslabon Armado y Peso
    Pluma - DEL Records 2023" -> "Eslabon Armado y Peso Pluma". `title`
    itself when nothing would be left."""
    cut = EDGE_PUNCTUATION_RE.sub("", _STARRED_UPLOAD_TAG_RE.sub("", title or ""))
    cut = _LEADING_LABEL_RE.sub("", _TRAILING_LABEL_RE.sub("", cut))
    cut = EDGE_PUNCTUATION_RE.sub("", cut)
    return cut or title


def _artists_at_start(artist: str | None, title: str, matcher) -> tuple | None:
    """("A & B", title) when a title with no separator starts with artists
    joined by _TITLE_ARTIST_JOINERS, at least one known to the database by
    exactly that name (the rest may be in the channel's name `artist`):
    "фан Тіна кароль" / "Бумбокс і Тіна Кароль Безодня" -> ("Бумбокс & Тіна
    Кароль", "Безодня"). None when a joiner is followed by no artist it can
    tell ("Бумбокс і Тіна Кароль Безодня" with Тіна Кароль unknown to both),
    for one short lone artist, for nothing but a bracket left as the title,
    or when `artist` is another known artist."""
    words = list(TITLE_WORD.finditer(title))
    names, known, i = [], [], 0
    while True:
        found = _artist_words(words, i, title, artist, matcher)
        if found is None:
            return None
        i, name, db_artist = found
        names.append(name)
        if db_artist is not None:
            known.append(db_artist)
        if words[i].group().lower() not in _TITLE_ARTIST_JOINERS:
            break
        i += 1
        if i >= len(words):
            return None
    if not known or (len(names) == 1 and len(name_key(names[0])) < SONG_REQUEST_LONE_TITLE_ARTIST_MIN_CHARS):
        return None
    asked = matcher.artist(artist) if artist else None
    if asked is not None and asked.id not in {a.id for a in known}:
        return None
    rest = title[words[i].start():].strip()
    # "Lykke Li (La Vie d'Adèle)" with the song's title as the artist: no title
    # left, nor in "Walk off the Earth (Lady Gaga Cover) Ft. Roomie"
    if credits_only(rest):
        return None
    return " & ".join(names), rest


def guessed_against_video(case: SongRequestCase, matcher) -> bool:
    """Whether the case's reading (suggested_artist_title()) only guesses an
    artist inside the title while its video's title says "<asked artist> - ..."
    itself: "Gladys Knight & The Pips" / "Midnight Train to Georgia" was
    offered as "The Midnight" / "Train to Georgia" first, "Basia
    Trzetrzelewska" / "Piosenka zakochanie - Opole 76" as the artist
    "Piosenka zakochanie" (2026-12-23), "Tom Grennan" / "Don't Break the
    Heart" as Heart's (2026-12-27), "Serj Tankian" / "Goodbye - Gate 21" as
    the artist "Goodbye" (2026-12-29). A guess: words at the start or the end of a
    title with no separator (not "... by X" or "... [X]", which credit X), or the part before a dash that no known artist
    is named. Not for a game's or a soundtrack's name as the artist. The
    video is asked about only when the reading is one."""
    artist, title = case.latest.artist, without_label_parts(case.latest.title or "")
    if not artist or COMPILATION_ARTIST_RE.search(normalize(artist)):
        return False
    parts = _split_title(title, colon=not credits_several_artists(artist))
    if parts is None:
        guess = case.suggested == _artists_at_start(artist, title, matcher) or (
            case.suggested == _artist_at_end(title, matcher, artist)
            and not title.endswith((")", "]")) and not case.suggested[1].lower().endswith(" by"))
    else:
        guess = case.suggested == parts and matcher.artist(parts[0]) is None
    if not guess:
        return False
    if on_own_channel(video_info(case), artist):  # "Lightning Bolt - Topic": "Dream Genie" isn't Genie's "Dream"
        return True
    named = TITLE_ARTIST_SEPARATOR.split((video_info(case) or {}).get("title") or "", maxsplit=1)
    before_quote = re.split(rf"\s[{_QUOTES}]", named[0])[0]  # '<asked artist> "<title>" - ...'
    return len(named) == 2 and name_key(artist) in (name_key(named[0]), name_key(before_quote))


def credits_only(title: str | None) -> bool:
    """Whether `title` is nothing but brackets (a cover's credit, a version)
    and a guest's credit: "(Lady Gaga Cover) Ft. Roomie" is no title."""
    from utils.common.artist_credits import strip_feat_credits
    bare = BRACKETED.sub("", title or "").strip()
    # "x " first: a title of nothing but a credit comes back unchanged
    return not bare or strip_feat_credits(f"x {bare}") == "x"


def _artist_at_end(title: str, matcher, artist: str | None = None) -> tuple | None:
    """(artist, title) when a title with no separator ends with an artist the
    database knows by exactly that name: "Arriving somewhere but not here
    Porcupine Tree" -> ("Porcupine Tree", "Arriving somewhere but not here").
    The longest such run of words, leaving a word for the title; None for a
    short lone name ("Air"), nothing but a bracket left or a title that is
    part of the request's `artist`. A name but for its "The" counts only after
    "by": "The Blarney Pilgrim" isn't The Pilgrim's. "<word> by <word>" may be
    a title ("Nordisch by Nature"): only when the artist has that song."""
    from utils.database.latin_names import song_titles

    words = list(TITLE_WORD.finditer(title))
    for i in range(max(1, len(words) - SONG_REQUEST_TITLE_ARTIST_MAX_WORDS), len(words)):
        span = title[words[i].start():]
        db_artist = known_exactly(span, matcher)
        if db_artist is None or len(name_key(span)) < SONG_REQUEST_LONE_TITLE_ARTIST_MIN_CHARS:
            continue
        rest = title[:words[i].start()].strip().rstrip(",").strip()
        if not BRACKETED.sub("", rest).strip():
            return None
        by_artist = words[i - 1].group().lower() == "by"
        if not by_artist and known_exactly(span, matcher, key=_key_with_the) is None:
            continue
        if by_artist and i == 2 and i == len(words) - 1 and normalize(words[0].group()) not in {
                normalize(t) for s in getattr(db_artist, "songs", None) or [] for t in song_titles(s)}:
            return None
        if words[i - 1].group().lower() in (_TITLE_ARTIST_JOINERS - {","}) | _NEVER_LAST_WORDS:
            # "Eslabon Armado y Peso Pluma": one of several artists, no title;
            # "Kickstart my heart" isn't Heart's "Kickstart my" (2026-12-29)
            return None
        if f" {normalize(rest)} " in f" {normalize(artist or '')} ":
            return None  # "Crash Twinsanity Soundtrack" / "Twinsanity Island": the work's name, not ISLAND's song
        if _OPEN_FEAT_RE.search(BRACKETED.sub(" ", rest)):
            return None  # "Despacito ft. Daddy Yankee": the title's guest, not its artist (2026-12-22)
        return db_artist.name, rest
    return None


def _swapped_artist_title(artist: str | None, title: str, matcher) -> tuple | None:
    """(title as the database's artist, artist) when the whole title is an
    artist the database knows by exactly that name (or known artists joined
    by "&", "y", ...: "Ella Baila Sola" / "Eslabon Armado y Peso Pluma" ->
    "Eslabon Armado & Peso Pluma") and `artist` is one it
    doesn't: "Chciałem być" / "Krzysztof Krawczyk" -> ("Krzysztof Krawczyk",
    "Chciałem być"). Brackets don't count ("Summer Vibe" / "Walk off the
    Earth (Original)"); one naming a version or a cover goes to the title,
    and so does a guest's credit: "The Edge of Glory" / "Walk off the Earth
    (Lady Gaga Cover) Ft. Roomie" -> ("Walk off the Earth", "The Edge of
    Glory (Lady Gaga Cover) ft. Roomie") (2026-12-17). None for a short lone
    name ("Air"), which too many songs are called, and for a generic Topic
    channel, which is no song title. None too when the title is a song's own:
    it names a remix or a guest in brackets ("Lucas & Steve" / "Perfect (feat.
    Haris) [LUM!X Remix]" isn't the band Perfect's), or only a leading "The"
    makes it the artist's name ("The Passenger (LaLaLa)", 2026-12-26)."""
    from utils.common.artist_credits import split_feat_credits
    from utils.common.cover_names import read_cover

    if not artist or is_generic_channel_artist(artist) or matcher.artist(artist) is not None:
        return None
    name, guests = split_feat_credits(BRACKETED.sub("", title).strip())
    if len(name_key(name)) < SONG_REQUEST_LONE_TITLE_ARTIST_MIN_CHARS:
        return None
    db_artist = known_exactly(name, matcher)
    if db_artist is not None and known_exactly(name, matcher, key=_key_with_the) is None:
        return None
    joined = [db_artist.name] if db_artist is not None else _joined_known_artists(name, matcher)
    brackets = BRACKETED.findall(title)
    version = read_version(title)
    if (not joined or version is not None and version.kind == VERSION_REMIX
            or any(_OPEN_FEAT_RE.search(b.strip("()[]")) for b in brackets)):
        return None
    kept = [b for b in brackets
            if read_version(f"{artist} {b}") or read_cover(None, f"{artist} {b}") is not None]
    return " & ".join(joined), " ".join([artist, *kept, *([f"ft. {', '.join(guests)}"] if guests else [])])


def _joined_known_artists(name: str, matcher) -> list[str] | None:
    """The database's names of the artists `name` is, joined by
    _TITLE_ARTIST_JOINERS, each known by exactly its words ("Eslabon Armado y
    Peso Pluma" -> ["Eslabon Armado", "Peso Pluma"]); None when one isn't."""
    names, part = [], []
    for word in [*TITLE_WORD.findall(name), None]:
        if word is not None and word.lower() not in _TITLE_ARTIST_JOINERS:
            part.append(word)
            continue
        known = known_exactly(" ".join(part), matcher) if part else None
        if known is None:
            return None
        names.append(known.name)
        part = []
    return names if len(names) >= 2 else None


def _artist_words(words: list, i: int, title: str, channel: str | None, matcher) -> tuple | None:
    """(index after, name, database artist or None) of the longest run of
    words from `i` that a database artist is named exactly, else that the
    channel's name holds - always leaving a word for the title."""
    spans = [title[words[i].start():words[j - 1].end()]
             for j in range(min(len(words) - 1, i + SONG_REQUEST_TITLE_ARTIST_MAX_WORDS), i, -1)
             if words[i].group().lower() not in _TITLE_ARTIST_JOINERS
             and words[j - 1].group().lower() not in _TITLE_ARTIST_JOINERS]
    for span in spans:
        db_artist = known_exactly(span, matcher)
        if db_artist is not None:
            return i + len(TITLE_WORD.findall(span)), db_artist.name, db_artist
    channel_words = f" {normalize(channel or '')} "
    for span in spans:
        if (len(name_key(span)) >= SONG_REQUEST_LONE_TITLE_ARTIST_MIN_CHARS
                and f" {normalize(span)} " in channel_words):
            return i + len(TITLE_WORD.findall(span)), span, None
    return None


def _key_with_the(name: str) -> tuple:
    """name_key(), which drops a leading "The", telling the two apart (known_exactly()'s `key`)."""
    return normalize(name).startswith("the "), name_key(name)


def known_exactly(name: str, matcher, key=name_key):
    """The database artist named `name` (or with it as a synonym / Latin
    form; compared by `key`), not a fuzzy guess nor a part of a joined name -
    else None."""
    known = matcher.artist(name)
    if known is None:
        return None
    names = [known.name, getattr(known, "name_latin", None), *artist_synonyms(known)]
    return known if key(name) in {key(n) for n in names if n} else None


_CLOSING_BRACKETS = {"(": ")", "[": "]", "{": "}"}


def _bracket_depth(text: str) -> int:
    """How many brackets ((), [], {}) are open at the end of `text`; a
    closing one without its opening one is skipped."""
    stack = []
    for char in text:
        if char in _CLOSING_BRACKETS:
            stack.append(_CLOSING_BRACKETS[char])
        elif stack and char == stack[-1]:
            stack.pop()
    return len(stack)


def _brackets_balanced(text: str | None) -> bool:
    """Whether every (), [] and {} of `text` is closed in order."""
    stack = []
    for char in text or "":
        if char in _CLOSING_BRACKETS:
            stack.append(_CLOSING_BRACKETS[char])
        elif char in ")]}":
            if not stack or stack.pop() != char:
                return False
    return not stack


def split_outside_brackets(separator: re.Pattern, title: str) -> list[str]:
    """`title` split at the first `separator` outside any bracket - a dash
    inside one never splits ("Summer Paradise (Future Funk - Vaporwave
    Mix)", "Need for speed Underground 2 (Snoop dogg feat. the doors -
    Riders on the Storm)", 2026-12-09); [title] when there's none."""
    for match in separator.finditer(title):
        if _bracket_depth(title[:match.start()]) == 0:
            return [title[:match.start()], title[match.end():]]
    return [title]


def _split_title(title: str, colon: bool = True) -> tuple[str, str] | None:
    """(artist part, title part) of a video title, by " - " first, else
    (`colon`) by ": " after at most SONG_REQUEST_COLON_ARTIST_MAX_WORDS words;
    never inside a bracket, nor into a side with unbalanced brackets, nor at a
    colon before words about the upload ("Narwhals : animated music video :
    MrWeebl", 2026-12-27)."""
    parts = split_outside_brackets(TITLE_ARTIST_SEPARATOR, title)
    if len(parts) < 2:
        if not colon:
            return None
        parts = split_outside_brackets(_TITLE_ARTIST_COLON, title)
        if len(parts) < 2 or len(parts[0].split()) > SONG_REQUEST_COLON_ARTIST_MAX_WORDS:
            return None
        after = set(normalize(parts[1].split(" : ")[0]).split())
        if after & UPLOAD_TAIL_WORDS and after <= UPLOAD_TAIL_WORDS | {"animated", "animation", "music"}:
            return None
    left, right = parts[0].strip(), parts[1].strip()
    if not (left and right and _brackets_balanced(left) and _brackets_balanced(right)):
        return None
    return left, right


# A record label's channel by its name's last words ("Nuclear Blast Records",
# "SM ENTERTAINMENT"); "Music" alone ends artists' channels too
_LABEL_CHANNEL_RE = re.compile(r"(?:^|\s)(?:records|recordings|music group|entertainment|labels?)\s*$", re.IGNORECASE)


def is_label_channel(channel: str | None, matcher=None) -> bool:
    """Whether a video's channel is a record label's (RECORD_LABEL_CHANNELS,
    or named "... Records" / "... Entertainment"), never the artist: earMUSIC
    uploaded "JENNIFER PAIGE 'CRUSH' - Original Version" (2026-12-11: offered
    as the artist "earMUSIC"). Not when the database knows an artist named so."""
    from utils.common.sanitize.text import strip_topic_channel
    name = strip_topic_channel(channel or "").strip()
    if not name or (normalize(name) not in RECORD_LABEL_CHANNELS and not _LABEL_CHANNEL_RE.search(name)):
        return False
    return matcher is None or known_exactly(name, matcher) is None


def _junk_only_request(case: SongRequestCase) -> bool:
    """Whether the case's title (or the title its suggestion split off) is
    only an upload annotation ("Lyric Video (English / French)"); the part
    after the request title's own dash too, a reading of junk only being
    no suggestion (_no_title_left())."""
    from utils.youtube.import_from_playlist import is_junk_only_title
    split = _split_title(case.latest.title or "", colon=False)
    titles = [case.latest.title, *(s[1] for s in case.suggestions), *(split[1:] if split else ())]
    return any(is_junk_only_title(t) for t in titles)


def channel_suggestion(case: SongRequestCase) -> tuple | None:
    """(artist, title) of the case's YouTube video as the playlist import
    reads its title and channel, for a request whose title is junk only -
    None otherwise, or when the video's data can't be had or gives no
    artist and title."""
    if not case.youtube_video_ids or not _junk_only_request(case):
        return None
    from utils.youtube.import_from_playlist import build_metadata_from_item, is_junk_only_title
    for video_id in case.youtube_video_ids:
        if info := cached_video_info(video_id):
            metadata = build_metadata_from_item(
                {"title": info.get("title"), "channel": info.get("channel") or info.get("uploader"),
                 "video_id": video_id})
            if metadata.artist and metadata.title and not is_junk_only_title(metadata.title):
                return metadata.artist, metadata.title
    return None


_TV_CHANNEL_RE = re.compile(r"^(?P<name>.*\S)\s+TV$", re.IGNORECASE)


def tv_channel_suggestion(case: SongRequestCase, matcher) -> tuple | None:
    """(artist, title) for a request by a channel "<artist> TV" the database
    knows no artist by, whose video's title starts with "<artist> - ":
    "Whitesnake TV" / "Here I Go Again" is Whitesnake's (2026-12-25), known
    to the database or not. None otherwise ("Rhymesayers TV")."""
    channel = _TV_CHANNEL_RE.match((case.latest.artist or "").strip())
    if channel is None or known_exactly(case.latest.artist, matcher) is not None:
        return None
    named = TITLE_ARTIST_SEPARATOR.split((video_info(case) or {}).get("title") or "", maxsplit=1)
    if len(named) < 2 or not name_key(named[0]) or name_key(named[0]) != name_key(channel["name"]):
        return None
    return _database_spelling(named[0].strip(), matcher), case.latest.title


def description_suggestions(session, credits: list[str], title: str, matcher) -> list[tuple]:
    """(artist, title) with each credited artist as the main one and the
    others featured in the title, the one with most songs in the database
    first (ties in the description's order). Names as the database spells
    them (_database_spelling())."""
    names = [_database_spelling(name, matcher) for name in credits]
    counts = [_song_count(session, matcher.artist(name)) for name in names]
    suggestions = []
    for i in sorted(range(len(names)), key=lambda i: -counts[i]):
        others = [name for j, name in enumerate(names) if j != i]
        suggestions.append((names[i], f"{title} (feat. {', '.join(others)})" if others else title))
    return suggestions


def _database_spelling(name: str, matcher) -> str:
    """`name` as the database knows it, else as the known artists it is
    side by side ("Fisz Emade Tworzywo" -> "Fisz / Emade / Tworzywo
    Sztuczne"), else as it is."""
    known = known_exactly(name, matcher)
    if known is not None:
        return known.name
    parts = known_side_by_side(name, matcher)
    return " / ".join(a.name for a in parts) if parts else name


def known_side_by_side(name: str, matcher) -> tuple | None:
    """The database artists (known_exactly()) whose names, one after
    another, are all of `name`'s words - as many as possible, so "Fisz Emade
    Tworzywo" is Fisz, Emade and Tworzywo Sztuczne even though "Fisz Emade"
    is an artist too. None when its words aren't all such names."""
    words = name.split()
    if not 2 <= len(words) <= SONG_REQUEST_CREDIT_SPLIT_MAX_WORDS:
        return None

    @cache
    def most_parts(i: int) -> tuple | None:
        if i == len(words):
            return ()
        best = None
        for j in range(i + 1, len(words) + 1):
            if (i, j) == (0, len(words)):
                continue
            artist = known_exactly(" ".join(words[i:j]), matcher)
            rest = most_parts(j) if artist is not None else None
            if rest is not None and (best is None or len(rest) + 1 > len(best)):
                best = (artist, *rest)
        return best

    return most_parts(0)


def _song_count(session, artist) -> int:
    """How many songs credit `artist` (main or additional); 0 for None."""
    if artist is None:
        return 0
    return (session.query(Song).filter(Song.artist_id == artist.id).count()
            + session.query(AdditionalSongArtist).filter(AdditionalSongArtist.artist_id == artist.id).count())


# What a requested title may carry that the stored one doesn't, cut only to
# look the song up - never stored (the cleanup keeps these: "Lyrics" may end
# a title, "prod" start a word): a producer credit with no bracket ("Czarne
# lustra prod. White House"), an upload word left at the end
# (DUPLICATE_TITLE_EXTRA_JUNK: "Bloom lyrics", REQUEST_TITLE_UPPERCASE_JUNK:
# "Wszëtce Lëdze WIDEO"), a bracket naming the song a
# cover is of ("Adam dał imiona zwierzętom (Bob Dylan's 'Man Gave Names to
# All the Animals')"), and the artist heading it before a colon. 2026-11-22:
# the three were added again or left to the owner
_UNBRACKETED_PRODUCER_CREDIT_RE = re.compile(r"\s+(?:prod\b\.?|produced\s+by\b)\s*[^\s()\[\]].*$", re.IGNORECASE)
_TRAILING_UPLOAD_WORDS_RE = re.compile(
    r"[\s\-–—|:]+(?:" + "|".join(map(re.escape, sorted(DUPLICATE_TITLE_EXTRA_JUNK, key=len, reverse=True)))
    + r")\s*$", re.IGNORECASE)
# ... in capitals after a title that isn't all in them ("MOJE WIDEO" may be one)
_TRAILING_UPPERCASE_WORD_RE = re.compile(
    r"^(?P<title>.*[^\W\d_].*?)[\s\-–—|:]+(?:" + "|".join(map(re.escape, REQUEST_TITLE_UPPERCASE_JUNK)) + r")\s*$")
_ORIGINAL_SONG_BRACKET_RE = re.compile(
    r"\s*[(\[][^()\[\]]*?\w['’]s\s+['‘’\"“”„«][^()\[\]]+['‘’\"“”»]\s*[)\]]\s*$")


def title_without_request_junk(title: str | None, artist: str | None) -> str | None:
    """`title` without what only a request's title carries
    (_UNBRACKETED_PRODUCER_CREDIT_RE and the rest) - for finding the song in
    the database, never for storing; `title` itself when nothing is cut or
    nothing would be left."""
    if not title:
        return title
    cut = title
    head, colon, rest = cut.partition(":")
    if colon and rest.strip() and artist and name_key(head) == name_key(artist):
        cut = rest.strip()
    cut = _ORIGINAL_SONG_BRACKET_RE.sub("", cut)
    cut = strip_producer_credit(_UNBRACKETED_PRODUCER_CREDIT_RE.sub("", cut))
    if (word := _TRAILING_UPPERCASE_WORD_RE.match(cut)) and not word["title"].isupper():
        cut = word["title"]
    cut = strip_trailing_junk_suffix(_TRAILING_UPLOAD_WORDS_RE.sub("", cut))
    cut = _without_subtitle_tail(cut)
    return cut.strip() or title


_TAIL_WORD_RE = re.compile(r"[^\s()\[\]\-–—|]+")
_UNCLOSED_BRACKET_TAIL_RE = re.compile(r"[(\[][^()\[\]]*$")


def _without_subtitle_tail(title: str) -> str:
    """`title` without a subtitled upload's trailing words
    (SUBTITLE_UPLOAD_WORDS, brackets or not) when they hold a marker word
    ("PL (polskie napisy)", "napisy PL") or are language words ending in a
    bracket Leina Radio cut ("PL (polskie"): "The Hammer Has Fallen PL
    (polskie" is Sabaton's "The Hammer Has Fallen" (2026-12-19). Unchanged
    when nothing would be left."""
    words = list(_TAIL_WORD_RE.finditer(title))
    start = len(words)
    while start > 0 and normalize(words[start - 1][0]) in SUBTITLE_UPLOAD_WORDS:
        start -= 1
    tail = [normalize(w[0]) for w in words[start:]]
    if not tail or start == 0:
        return title
    unclosed = _UNCLOSED_BRACKET_TAIL_RE.search(title)
    if not any(w in SUBTITLE_UPLOAD_MARKER_WORDS for w in tail) and not (
            unclosed and unclosed.start() >= words[start - 1].end()
            and all(w in SUBTITLE_LANGUAGE_WORDS for w in tail)):
        return title
    return title[:words[start].start()].rstrip(" -–—|([")


def video_readings(session, case: SongRequestCase, matcher):
    """The case's readings by its YouTube video, as (readings, where from):
    the first of these steps that gives any. Slow (yt-dlp), so only for a
    case nothing else settled."""
    if credits := description_credits(case):
        yield description_suggestions(session, credits, case.latest.title, matcher), SUGGESTED_FROM_DESCRIPTION
    elif reading := channel_suggestion(case):
        yield [(_database_spelling(reading[0], matcher), reading[1])], SUGGESTED_FROM_CHANNEL
    elif found := tagged_channel_suggestion(case, matcher) or described_channel_suggestion(case, matcher):
        yield [found[0]], found[1]
    elif reading := tv_channel_suggestion(case, matcher):
        yield [reading], SUGGESTED_FROM_TV_CHANNEL
    elif reading := pipe_title_suggestion(case, matcher):
        yield [reading], SUGGESTED_FROM_PIPE


# ==================== a known artist and their song named anywhere ====================

# A soundtrack's, a game's or a radio station's name standing as a request's
# artist ("Fifa 11 Soundtrack", "Mafia Soundtrack", "IF99", "Grand Theft Auto:
# LCS (Music from Head Radio)"): never a performer, the title may be any artist's.
# "O.S.T.", not the rapper O.S.T.R. ("o s t r")
COMPILATION_ARTIST_RE = re.compile(r"(?:^| )(?:soundtrack|soundtracks|ost|o s t(?! r(?: |$))|radio|music from|gta|"
                                    r"grand theft auto|fifa|mafia|game|games)(?: |$)")


def cleaned_reading(case: SongRequestCase) -> tuple | None:
    """(artist, title) as the import would store the request when that
    differs from the names as sent by more than case and spaces - only
    upload junk cut, nothing moved to the credits, a cover or a project:
    "Đurđevdan - (Audio 1994)" -> "Đurđevdan", "Bosanac -" -> "Bosanac"
    (2026-12-02: the review showed the junk, which the import cuts anyway).
    None otherwise, and for a request from Spotify."""
    report = case.latest
    if report.source == SOURCE_SPOTIFY or not report.artist or not report.title:
        return None
    entry = case.metadata()
    if entry.feat_artists or entry.project or entry.is_cover or not entry.artist or not entry.title:
        return None
    def same(a, b):
        return " ".join((a or "").split()).casefold() == " ".join((b or "").split()).casefold()
    if same(entry.artist, report.artist) and same(entry.title, report.title):
        return None
    # Something cut, or only a dangling dash - not a letter fixed alone ("Твiй")
    cut = any(piece.field in ("title", "artist") for piece in entry.removed)
    if not cut and not (same(entry.artist, report.artist)
                        and same(EDGE_PUNCTUATION_RE.sub("", report.title), entry.title)):
        return None
    return entry.artist, entry.title


# A note after a song's title in quotes or a bracket, saying which upload it
# is: 'American Life "Director's Cut UNCENSORED Version"' (2026-12-09)
_TRAILING_NOTE_RE = re.compile(r"\s*(?:[\"“”„«»]([^\"“”„«»]+)[\"“”„«»]|[(\[]([^()\[\]]+)[)\]])\s*$")
_NOTE_WORDS_RE = re.compile(r"(?<!\w)(?:version|cut|uncensored|censored|explicit|official|video|audio|clip|hd|hq|"
                            r"4k|remastered|remaster|lyrics?|visuali[sz]er|director'?s)(?!\w)", re.IGNORECASE)


def _without_upload_notes(title: str) -> str:
    """`title` without the quoted or bracketed upload notes it ends with
    (_NOTE_WORDS_RE) - a version a note names stays ("(Live)", "(Remix)");
    `title` itself when nothing would be left."""
    from utils.common.sanitize.text import VERSION_MARKER_RE
    while (note := _TRAILING_NOTE_RE.search(title)) and title[:note.start()].strip():
        text = note[1] or note[2]
        if not _NOTE_WORDS_RE.search(text) or VERSION_MARKER_RE.search(text):
            break
        title = title[:note.start()].rstrip()
    return title


# A soundtrack channel's credit after the game's own name for the track:
# 'GTA 2 (GTA II) - KREZ | E=MC Good Times - "Jacking In Hilltown"'
_PIPE_CREDIT_RE = re.compile(r"\|\s*(?P<artist>[^|\"“”]+?)\s+[-–—]\s+[\"“](?P<title>[^|\"“”]+)[\"”]\s*$")


def pipe_title_suggestion(case: SongRequestCase, matcher) -> tuple | None:
    """(artist, title) of a request's YouTube title "<known artist> | <rest>"
    (exactly two parts, no " - ": sanitize's split_artist_pipe()), the rest
    without its trailing upload notes: the request "𝒫𝑒𝓇𝒻𝓊𝓂𝑒 𝑀𝒶𝒹𝑜𝓃𝓃𝒶" /
    "Madonna" of 'Madonna | American Life "Director's Cut UNCENSORED
    Version"' -> ("Madonna", "American Life") - the review offered "Madonna"
    / "𝒫𝑒𝓇𝒻𝓊𝓂𝑒 𝑀𝒶𝒹𝑜𝓃𝓃𝒶", pre-selected (2026-12-09). The request's own
    title when it has a "|", else the video's (yt-dlp), fetched only when the
    request's title is a known artist's name (Leina Radio cut the rest at
    the "|"). The artist as the database spells it; None otherwise. For a
    soundtrack's or a game's name as the artist, the performer and quoted
    title its video credits after the "|" (_PIPE_CREDIT_RE), known or not:
    "GTA 2 (GTA II)" / "KREZ" is E=MC Good Times' "Jacking In Hilltown"
    (2026-12-22)."""
    from utils.common.sanitize.text import split_artist_pipe
    own = case.latest.title or ""
    if COMPILATION_ARTIST_RE.search(normalize(case.latest.artist or "")):
        info = video_info(case)
        if (credit := _PIPE_CREDIT_RE.search((info or {}).get("title") or "")) is not None:
            return _database_spelling(credit["artist"], matcher), credit["title"].strip()
    parts = split_artist_pipe(own)
    if parts is None:
        if not case.youtube_video_ids or known_exactly(BRACKETED.sub("", own).strip(), matcher) is None:
            return None
        info = video_info(case)
        parts = split_artist_pipe(info.get("title") or "") if info else None
    if parts is None or (known := known_exactly(parts[0], matcher)) is None:
        return None
    title = _without_upload_notes(parts[1])
    return None if _no_title_left(title) or is_version_only(title) else (known.name, title)


def without_channel_titled(readings: list, channel: str | None) -> list:
    """`readings` ((artist, title) each) less those titled with the video's
    channel name (normalize()d, which folds Unicode math letters: "𝒫𝑒𝓇𝒻𝓊𝓂𝑒
    𝑀𝒶𝒹𝑜𝓃𝓃𝒶" is "perfume madonna") - a swap of a channel-named request is
    no song (2026-12-09)."""
    key = normalize(channel or "")
    return [r for r in readings if not key or normalize(BRACKETED.sub("", r[1] or "")) != key]


def _channel_artist(channel: str, matcher) -> str:
    """A channel's name as the artist it stands for: without " - Topic" or a
    channel affix when the database knows the rest, as the database spells
    it."""
    from utils.common.sanitize.text import strip_topic_channel
    bare = strip_topic_channel(channel).strip()
    base = channel_base_name(bare)
    if base is not None and known_exactly(base, matcher) is not None:
        bare = base
    return _database_spelling(bare, matcher)


def _sentence_case(text: str) -> str:
    """An all-caps name as a sentence ("SIEKAM CEBULKĘ" -> "Siekam cebulkę");
    any other as it is."""
    return text[:1].upper() + text[1:].lower() if text.isupper() else text


def tagged_channel_suggestion(case: SongRequestCase, matcher) -> tuple | None:
    """((channel, "<rest> (<title>)"), SUGGESTED_FROM_TAGGED) for a YouTube
    request whose artist starts with a junk tag (leading_tag()) and whose
    title names a version: "[REMIX] SIEKAM CEBULKĘ" / "GOTHIC REMIX" on
    Kistru's channel -> "Kistru" / "Siekam cebulkę (Gothic Remix)"
    (2026-12-02). None otherwise or without the video's channel."""
    tagged = leading_tag(case.latest.artist)
    title = (case.latest.title or "").strip()
    if tagged is None or not title or not (is_version_only(title) or read_version(f"x ({title})")):
        return None
    channel = video_channel(case)
    if not channel or is_generic_channel_artist(channel) or is_label_channel(channel, matcher):
        return None
    version = title.title() if title.isupper() else title
    return (_channel_artist(channel, matcher), f"{_sentence_case(tagged[1])} ({version})"), SUGGESTED_FROM_TAGGED


# What a request's "title" says when it only describes the song: a language's
# or a nation's song / version ("Srpska verzija", "(Lithuanian Song)",
# "Bosnian Patriotic Song", "Patriotic Song")
_DESCRIBING_NOUNS = {"song", "songs", "pesma", "pjesma", "piosenka", "piesn", "daina", "dal", "lied", "chanson",
                     "cancion", "anthem", "hymn", "hymne", "himna"}
_VERSION_NOUNS = {"version", "verzija", "verzia", "verze", "wersja", "versija", "versione", "cover"}
_DESCRIBING_WORDS = {"patriotic", "folk", "traditional", "national", "old", "war", "military", "partisan",
                     "children", "childrens", "christmas", "wedding", "drinking", "rebel", "revolutionary",
                     "narodna", "ludowa", "ludowy", "stara", "patriotska", "domoljubna", "english", "original",
                     # The language's own adjective, which language_code() doesn't read ("Srpska verzija")
                     *(f"{stem}{end}" for stem in ("srpsk", "hrvatsk", "bosansk", "crnogorsk", "makedonsk",
                                                   "slovensk", "bugarsk", "polsk", "rusk", "ukrajinsk", "cesk",
                                                   "slovack", "slovensk")
                       for end in ("a", "i", "o"))}
# What a request's "title" is when it's only the word for a video clip
CLIP_WORDS = {"videoklip", "videoclip", "video klip", "video clip", "teledysk", "music video", "official video", "clip",
               "klip", "клип", "видеоклип", "кліп", "відеокліп", "spot"}


def describes_song(title: str | None) -> str | None:
    """"version" when `title` (a bracket of its own or not) only says which
    language's / nation's version it is ("Srpska verzija", "Polish
    version"), "song" when it only says what kind of song ("(Lithuanian
    Song)", "Bosnian Patriotic Song", "Patriotic Song") - else None ("Love
    Song" is a title: the word before the noun must be a language or nation,
    or a kind like "patriotic", "folk"). What it is about may follow
    ("Polish song about the war in Chechnya")."""
    from utils.common.language_names import language_code

    text = (title or "").strip()
    if text[:1] in "([" and text[-1:] in ")]":
        text = text[1:-1]
    words = normalize(text).split(" about ")[0].split()
    if not 2 <= len(words) <= 4:
        return None
    noun = "version" if words[-1] in _VERSION_NOUNS else "song" if words[-1] in _DESCRIBING_NOUNS else None
    if noun is None:
        return None
    def describing(word):
        # A language's or nation's name - not a 3-letter code ("the", "war")
        return word in _DESCRIBING_WORDS or (len(word) > 3 and language_code(word) is not None)
    if not all(describing(w) for w in words[:-1]):
        return None
    return noun


_QUOTED_TITLE_RE = re.compile(r"[\"“”„«»]([^\"“”„«»]+)[\"“”„«»]")


def described_name(artist: str) -> str:
    """The song's title in a request's artist part: what is quoted, else all without brackets."""
    quoted = _QUOTED_TITLE_RE.search(artist)
    return quoted[1].strip() if quoted else BRACKETED.sub("", artist).strip()


def described_channel_suggestion(case: SongRequestCase, matcher) -> tuple | None:
    """((channel, title), SUGGESTED_FROM_DESCRIBED) for a YouTube request
    whose title only describes the song (describes_song()), its artist part
    being the song's title: "Oi šermukšnio" / "(Lithuanian Song)" ->
    (channel, "Oi šermukšnio"); "\"Bosanska Artiljerija\" (Bosnian
    Artillery)" / "Bosnian Patriotic Song" -> (channel, "Bosanska
    Artiljerija") - the quotes and a translation in brackets go; "Barbie
    Girl" / "Srpska verzija" -> (channel, "Barbie Girl (Srpska verzija)").
    None otherwise or without the video's channel (2026-12-02)."""
    artist, title = case.latest.artist, case.latest.title
    kind = describes_song(title)
    if not artist or kind is None:
        return None
    name = described_name(artist)
    if not name:
        return None
    channel = video_channel(case)
    if not channel or is_generic_channel_artist(channel) or is_label_channel(channel, matcher):
        return None
    if kind == "version":
        name = f"{name} ({BRACKETED.sub('', title).strip() or title.strip('()[] ')})"
    return (_channel_artist(channel, matcher), name), SUGGESTED_FROM_DESCRIBED


def _letters_key(name: str | None) -> str:
    """normalize()d `name` (no accents, lower case) with letters only: what
    a stylised spelling and the real name are compared by."""
    return "".join(ch for ch in normalize(name or "") if ch.isalpha())


def channel_spelling_reading(artist: str | None, channel: str | None, matcher) -> str | None:
    """The channel's name as the artist, when the request's `artist` - one
    the database doesn't know - is only a stylised spelling of it:
    "Šventinão bankuchenão" on the channel "Šventinis bankuchenas"
    (2026-12-10; "sventinaobankuchenao" / "sventinisbankuchenas", 0.85).
    The channel is read without " - Topic" or a channel affix
    (channel_base_name(): "AdeleVEVO"), as the database spells it. None for
    an equal name (artist_is_channel()'s case, a Topic / VEVO channel of the
    artist), a generic channel, an unrelated one ("Zas" on "Dat Guy"), the
    channel of one artist of a joint credit ("Sylwia Grzeszczak i Liber" on
    "Sylwia Grzeszczak") or names too short to tell
    (SONG_REQUEST_CHANNEL_SPELLING_*)."""
    from utils.common.artist_credits import JOINING_WORD_SEPARATOR, propose_artist_split
    from utils.common.sanitize.text import strip_topic_channel
    from utils.common.text_utils import similarity

    if not artist or not channel or is_generic_channel_artist(channel) or is_generic_channel_artist(artist):
        return None
    if matcher.artist(artist) is not None:
        return None
    name = strip_topic_channel(channel).strip()
    name = channel_base_name(name) or name
    asked, named = _letters_key(artist), _letters_key(name)
    # "CAPAREZZA" on "telecaparezza": the channel's word more, not his name spelt otherwise
    if not asked or not named or asked in named or asked == _letters_key(channel):
        return None
    if min(len(asked), len(named)) < SONG_REQUEST_CHANNEL_SPELLING_MIN_LETTERS:
        return None
    alike = similarity(asked, named)
    if alike < SONG_REQUEST_CHANNEL_SPELLING_MIN_SIMILARITY:
        return None
    credit = propose_artist_split(JOINING_WORD_SEPARATOR.sub(" & ", artist))
    if credit and any(similarity(_letters_key(part), named) > alike for part in credit.names):
        return None
    spelt = _database_spelling(name, matcher)
    # A handle's glued words are no better spelling: "David A. Stewart" on
    # the channel "DaveStewartVEVO" (2026-12-25)
    if " " in artist.strip() and " " not in spelt and matcher.artist(spelt) is None:
        return None
    return spelt


def suggest_from_channel_spelling(case: SongRequestCase, matcher) -> bool:
    """For the owner's review, right before the case is shown (before
    suggest_from_musicbrainz()): an open YouTube case with nothing suggested
    whose artist is a stylised spelling of its video's channel name
    (channel_spelling_reading()) gets (channel name, title as asked) -
    shown and offered first like any reading, never used to settle it nor by
    the automatic pass. The channel is yt-dlp's (video_info(), once per
    video per run). Whether it got one."""
    report = case.latest
    if (not case.pending or case.suggested or report.source == SOURCE_SPOTIFY or not case.youtube_video_ids
            or not report.artist or not report.title):
        return False
    if matcher.artist(report.artist) is not None or is_generic_channel_artist(report.artist):
        return False  # before asking yt-dlp anything
    name = channel_spelling_reading(report.artist, video_channel(case), matcher)
    if name is None:
        return False
    case.suggested, case.suggested_from = (name, report.title), SUGGESTED_FROM_CHANNEL_SPELLING
    return True
