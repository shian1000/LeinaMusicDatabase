"""
Which song of the database a request may be although its names don't match
one: shown first in the owner's review, never taken unasked - except
song_in_database(), the sure match that settles a request
(inbox_song_requests.py).
"""

import re
from pathlib import Path

from config.constants import (
    ARTIST_JOINING_WORDS,
    DUPLICATE_VERSION_WORDS,
    GENERIC_TOPIC_CHANNELS,
    SONG_REQUEST_DOUBTED_LENGTH_DIFF_S,
    SONG_REQUEST_GLUED_ARTIST_MIN_CHARS,
    SONG_REQUEST_JOINED_TITLE_MIN_CHARS,
    SONG_REQUEST_LIBRARY_FILE_MAX_LENGTH_DIFF_S,
    SONG_REQUEST_LIBRARY_FILE_MIN_CHARS,
    SONG_REQUEST_LONE_TITLE_ARTIST_MIN_CHARS,
    SONG_REQUEST_RESEMBLING_TITLE_MIN_RATIO,
    SONG_REQUEST_SAME_LENGTH_DIFF_S,
    SONG_REQUEST_SAME_LENGTH_TITLE_MIN_CHARS,
    SONG_REQUEST_SELF_TITLED_MIN_SIMILARITY,
    SPELLING_CHECK_THRESHOLD,
    UPLOAD_TAIL_WORDS,
)
from utils.common.artist_credits import propose_artist_split, strip_feat_credits
from utils.common.debug import flog
from utils.common.normalizer import fold_diacritics, name_key, normalize
from utils.common.project_names import song_project_name
from utils.common.text_utils import (
    name_numbers,
    remove_brackets,
    scaled_similarity_threshold,
    similarity,
    strip_track_number_prefix,
)
from utils.common.script_utils import matching_key
from utils.common.title_patterns import BRACKETED as TITLE_BRACKETED
from utils.common.title_patterns import FEAT_WORD, YEAR
from utils.common.version_names import names_same_recording, names_version_kind, read_version
from utils.database.additional_videos import song_for_video
from utils.database.datatables import Song, YoutubeVideoDuration
from utils.database.latin_names import artist_own_names, artist_synonyms
from utils.database.song_request_case import (
    SOURCE_SPOTIFY,
    SongRequestCase,
    description_credits,
    fetched_video_infos,
    is_generic_channel_artist,
    is_generic_title,
    known_video_infos,
    song_artist_name,
    video_channel,
    video_info,
)
from utils.database.song_request_readings import (
    BRACKETED,
    CLIP_WORDS,
    COMPILATION_ARTIST_RE,
    SUGGESTED_FROM_DESCRIPTION,
    TITLE_ARTIST_SEPARATOR,
    on_own_channel,
    credits_only,
    described_name,
    describes_song,
    known_exactly,
    known_side_by_side,
    split_outside_brackets,
    title_without_request_junk,
)


def song_in_database(session, case: SongRequestCase, matcher, files: "LibraryFiles") -> Song | None:
    """The song the request surely is: by its video, else by its names. One
    its names reach only loosely (_unsure_match()) isn't it by itself: it
    becomes the case's possible song, not pre-selected, for the owner."""
    from utils.database.latin_names import song_titles

    for video_id in case.youtube_video_ids:
        song = song_for_video(session, video_id)
        if song is not None:
            return song
    song, reading = _song_by_names(case, matcher) or (None, None)
    if song is None or _names_another_version(case, song):
        return None
    doubt = _unsure_match(session, case, reading, song, files)
    # Found by its title and the work alone, a bracket the song hasn't may be another
    # recording: "Persona 5 OST" / "Beneath the Mask (rain)" isn't Lyn's (2026-12-29)
    if doubt is None and (said := _saying_brackets(reading.title, set(_plain_words(" ".join(song_titles(song)))))) \
            and matcher.match_work(reading) is song:
        doubt = f'the request says "({said[0].strip()})"'
    if doubt is None:
        return song
    case.possible = song, f'{song_artist_name(song)}\'s "{song.title}" - found by the request\'s names'
    case.possible_doubt = doubt or None
    return None


def _unsure_match(session, case: SongRequestCase, reading, song: Song, files: "LibraryFiles") -> str | None:
    """Why `song`, found by the names of `reading` (the case's metadata() as
    matched), may be another recording, so the owner is asked; None when
    nothing says so. The matcher drops every bracket and looks a joined
    artist up by its first name, which suits a file, not a request settled
    for good (2026-12-24: The Ball & Chain's "When we split up" became their
    street take "When We Split Up (Vilnius Temperature (-9 °C)", "MIUOSH,
    SMOLIK, NOSPR - Wizje feat. Piotr Rogucki" Miuosh's "Wizje" with others):
    - only the song's title has a bracket saying something (_unasked_bracket());
    - the request credits an artist the song doesn't (_uncredited_artist()) -
      "" (offered first, not settled) when only its video's description does,
      which lists co-writers too ("Resist and Disorder", 2026-12-26);
    - the names aren't the very same and the request's length is far from
      every known one of the song (_length_far_off()). Never the length alone:
      a clip or a radio edit is the same song."""
    if (bracket := _unasked_bracket(case, reading, song)) is not None:
        return f'only its title says "({bracket})"'
    if (name := _uncredited_artist(reading, song)) is not None:
        if case.suggested_from == SUGGESTED_FROM_DESCRIPTION:
            return ""
        return f'the request also credits "{name}"'
    from utils.database.latin_names import song_titles
    from utils.discoveries.import_engine import _artist_names
    same_names = (normalize(reading.title or "") in {normalize(t) for t in song_titles(song)}
                  and normalize(reading.artist or "") in {normalize(n) for n in _artist_names(song, split_parts=False)})
    return None if same_names else _length_far_off(session, case, song, files)


_BRACKET_TEXT_RE = re.compile(TITLE_BRACKETED)
_YEAR_ONLY_RE = re.compile(rf"^\W*{YEAR}\W*$")


def _unasked_bracket(case: SongRequestCase, reading, song: Song) -> str | None:
    """What a bracket of `song`'s title says that the request doesn't, when
    the request has the title only without it; None for upload junk, a
    guest, a year or the release ("(Radio Edit)")."""
    from utils.database.latin_names import song_titles
    from utils.discoveries.import_engine import _title_core

    asked = set(_plain_words(" ".join(filter(None, (case.latest.artist, case.latest.title, reading.artist, reading.title)))))
    found = None
    for title in song_titles(song):
        if _title_core(title) != _title_core(reading.title):
            continue
        saying = _saying_brackets(title, asked)
        if not saying:
            return None
        found = found or saying[0].strip()
    return found


def _saying_brackets(title: str | None, known: set) -> list[str]:
    """`title`'s bracket texts with a word not in `known`, less upload junk,
    guests, years and releases ("(Radio Edit)")."""
    from utils.youtube.import_from_playlist import _junk_annotation_only

    return [b for b in _BRACKET_TEXT_RE.findall(title or "")
            if not names_same_recording(b) and not _YEAR_ONLY_RE.match(b) and strip_feat_credits(f"x ({b})") != "x"
            and not _junk_annotation_only(f"({b})") and not set(_plain_words(b)) <= known]


def _uncredited_artist(reading, song: Song) -> str | None:
    """An artist `reading` credits (each of a joined name, the title's
    guests) that `song` doesn't, by any of its artists' names; None when it
    has them all."""
    from utils.discoveries.import_engine import _artist_names

    def same(a, b):  # "Rogucki" / "Piotr Rogucki", "Adderly" / "Adderley"
        return related_keys(a, b, ending=True) or similarity(a, b) >= scaled_similarity_threshold(a, b, SPELLING_CHECK_THRESHOLD)

    credited = {matching_key(n) for n in _artist_names(song)}
    split = propose_artist_split(reading.artist or "")
    if matching_key(reading.artist or "") in credited:
        split = None
    in_title = f" {matching_key(song.title)} "
    return next((name for name in [*(split.names if split else ()), *reading.feat_artists]
                 if (key := matching_key(name)) and f" {key} " not in in_title
                 and not any(same(key, known) for known in credited)), None)


def _length_far_off(session, case: SongRequestCase, song: Song, files: "LibraryFiles",
                    at_least_s: int | None = None) -> str | None:
    """How far the request's length is from the nearest known one of `song`
    (its videos', its library files'), when it is far for a clip or an edit
    of one recording: SONG_REQUEST_FAR_LENGTH_RATIO of the longer or more, or
    more than `at_least_s`."""
    from utils.database.video_durations import lengths_far_apart, nearest_length

    near = nearest_length(session, song, case.duration_s, files.lengths(song.id))
    if near is None or (abs(near - case.duration_s) <= at_least_s if at_least_s
                        else not lengths_far_apart(near, case.duration_s)):
        return None
    return f"the request lasts {case.duration_s} s, the song {near} s"


def _names_another_version(case: SongRequestCase, song: Song):
    """The version (read_version()) the request's title (as asked or read)
    names when the song found by its names isn't one, else None. Matching
    keeps a plain "<word> Version" with the originals (song_kinds.sure_version():
    "Best Version Ever" may be a title), so "While My Guitar Gently Weeps
    [Love Version]" found the 1968 song and got its video (2026-12-03) - such
    a request goes to the owner instead."""
    if getattr(song, "version_kind", None) or read_version(song.title):
        return None
    return next(_named_versions(song, [case.latest.title, *(s[1] for s in case.suggestions)]), None)


def _named_versions(song: Song, titles):
    """The versions `titles` name, as read_version() readings."""
    from utils.database.song_kinds import sure_version

    stored = normalize(song.title or "")
    for title in titles:
        if reading := read_version(title):
            yield reading
            continue
        # A marker run on after the song's title ("... Like Mine 1976 Extended
        # Meow Mix", 2026-12-18), which read_version() can't cut
        asked = normalize(title or "")
        if stored and asked.startswith(stored + " ") \
                and (reading := read_version(f"{song.title} ({asked[len(stored):].strip()})")) \
                and sure_version(reading):
            yield reading


def possible_doubt(case: SongRequestCase, song: Song, names: "ArtistNames", fetch: bool,
                   files: "LibraryFiles | None" = None) -> str | None:
    """Why the song a request may be (case.possible) isn't pre-selected: the
    request names another performer (another_artist_named()), its unknown
    artist looks like a real one (_performer_named()) or it names a version
    the song isn't - "Nullizmatyka - Chyba ją znałem [Live Session]" was
    offered the studio song first (2026-12-18), the owner added the live
    one - or, the other way, the song is a version the request doesn't name:
    "Big in Japan" was offered the "Extended 12'' Version" (2026-12-25). Last,
    it may be another recording (_another_recording()). None when nothing
    doubts it."""
    from config.constants import VERSION_LIVE
    if other := another_artist_named(case, song, names, fetch):
        return f'the request names another artist, "{other}"'
    if case.possible is not None and case.possible[1].endswith((_UPLOADER_READING, _VIDEO_TITLE_READING)) \
            and not _artists_first_name(case, song) and not _credits(song, case.latest.artist) and (performer := _performer_named(case, fetch)) is not None:
        return f'"{case.latest.artist}" may be a real performer - {performer}'
    version = _names_another_version(case, song)
    if version is None and case.possible is not None and not song.version_kind \
            and (_SURE_ARTIST_READING in case.possible[1] or _artists_first_name(case, song)):
        # Leina Radio cuts "(Live @ Odra, Wrocław)" off "Dawid Podsiadło i
        # Kaśka Sochacka - samoloty (Live ...)": its video's title has it
        version = next((v for info in ([video_info(case)] if fetch else fetched_video_infos(case))
                        if (v := read_version((info or {}).get("title")))), None)
    if version is None and song.version_kind and not any(
            v.kind == song.version_kind for v in _named_versions(song, _version_texts(case))):
        return f'the song is a version, "{song.version_label or song.version_kind}", which the request doesn\'t name'
    if version is not None:
        kind = "live version" if version.kind == VERSION_LIVE else f"version ({version.kind})"
        return (f'the request names a {kind}, "{version.label or version.kind}"; this is the '
                + ("studio song" if version.kind == VERSION_LIVE else "original"))
    return _another_recording(case, song, files)


def _another_recording(case: SongRequestCase, song: Song, files: "LibraryFiles | None") -> str | None:
    """Why the request may be another recording than `song`, though no version
    is named: the song is a project's the request doesn't name (#3825, "Jak
    dobrze" of Męskie Granie, was offered first for the studio one,
    2026-12-26) or, given `files`, its length is more than
    SONG_REQUEST_DOUBTED_LENGTH_DIFF_S from every known one of the song."""
    texts = [normalize(t or "") for t in (case.latest.artist, *_version_texts(case))]
    project = song_project_name(song)
    if project and not any(normalize(project) in text for text in texts):
        return f'the song is a recording of "{project}", which the request doesn\'t name'
    return _length_far_off(files.session, case, song, files, SONG_REQUEST_DOUBTED_LENGTH_DIFF_S) if files else None


def _version_texts(case: SongRequestCase) -> list:
    """The titles that may name the request's version: as asked, as read and
    its video's already fetched."""
    return [case.latest.title, *(title for _, title in case.suggestions),
            *((info or {}).get("title") for info in fetched_video_infos(case))]


def _artists_first_name(case: SongRequestCase, song: Song) -> bool:
    """Whether the artist asked for, one the database doesn't know, is the
    first word(s) of the name of `song`'s, found by its title (as an
    uploader's request, _UPLOADER_READING), the very one asked for: "Ania" /
    "Nigdy więcej nie tańcz ze mną" is Ania Dąbrowska's (2026-12-23) - never
    "Queen" with Queen in the database."""
    from utils.database.latin_names import song_titles

    asked = normalize(case.latest.artist or "")
    return (bool(asked) and case.possible is not None and case.possible[1].endswith(_UPLOADER_READING)
            and normalize(case.metadata().title or "") in {normalize(t) for t in song_titles(song)}
            and any(normalize(n or "").startswith(asked + " ")
                    for n in (song.artist.name, song.artist.name_latin, *artist_synonyms(song.artist))))


def _song_by_names(case: SongRequestCase, matcher) -> tuple | None:
    """(song, the reading of the request that found it), or None."""
    from utils.discoveries.import_engine import dashed_title

    metadata = case.metadata()
    # Names saying only what the upload is ("Official Soundtrack") are no song's when the video tells
    unnamed = bool(case.youtube_video_ids)
    readings = [case.metadata(*suggestion) for suggestion in case.suggestions
                if not (unnamed and is_generic_title(suggestion[1]))]
    for reading in readings:
        song = matcher.match(reading)
        if song is not None:
            return song, reading
    if is_generic_channel_artist(metadata.artist) or not metadata.artist \
            or (unnamed and is_generic_title(case.latest.title)):
        return _without_request_junk(readings, matcher)
    readings.append(metadata)
    song = matcher.match(metadata)
    # The phone cut the artist off a video title at its first dash, so a
    # second one may start a description: "K. Pronko" / "Jestes Lekiem Na
    # Cale Zlo - a great Polish song" - or the title itself, which the matcher
    # tried ("Thriller - Wanna Be Startin' Somethin'"). Not when it names a
    # version ("- Live"), a project or a cover, which the title alone would lose
    dashed = dashed_title(metadata.title)
    if song is None and dashed and dashed[2] and not (metadata.project or metadata.is_cover):
        song = matcher.match(metadata.copy_with(title=dashed[0]))
    if song is None:
        # Known artists written side by side, "Fisz Emade": the song of one
        # of them - when only one has it
        found = {s.id: s for a in known_side_by_side(metadata.artist, matcher) or ()
                 if (s := matcher.match(metadata.copy_with(artist=a.name)))}
        song = next(iter(found.values())) if len(found) == 1 else None
    return (song, metadata) if song is not None else _without_request_junk(readings, matcher)


def _without_request_junk(readings: list, matcher) -> tuple | None:
    """_song_by_names() of the first of `readings` that is a song with its
    title's request junk cut (title_without_request_junk()) - tried last,
    after the names as read."""
    for reading in readings:
        cut = title_without_request_junk(reading.title, reading.artist)
        if cut != reading.title and (song := matcher.match(reading.copy_with(title=cut))) is not None:
            return song, reading.copy_with(title=cut)
    return None


class TitleIndex:
    """Every song by its titles (latin_names.song_titles(), normalize()d),
    read at the first lookup - for one run's requests."""

    def __init__(self, session):
        self.session = session
        self._by_title = None
        self._by_core = None

    def songs(self, title: str | None) -> list[Song]:
        if self._by_title is None:
            self._by_title = {}
            from utils.database.latin_names import song_titles
            for song in self.session.query(Song).all():
                for key in {normalize(t) for t in song_titles(song)} - {""}:
                    self._by_title.setdefault(key, []).append(song)
        return list(self._by_title.get(normalize(title or ""), []))

    def without_brackets(self, title: str | None) -> list[Song]:
        """The songs of that title, brackets aside on both sides."""
        if self._by_core is None:
            self._by_core = {}
            for song in self.session.query(Song).all():
                self._by_core.setdefault(_core_title(song.title), []).append(song)
        return list(self._by_core.get(_core_title(title), []))

    def resembling(self, title: str) -> list[Song]:
        """The songs titled a spelling variant of `title`
        (title_spelling_variant(): "All About The Money" for "All 'Bout The
        Money"), not titled `title` itself."""
        from rapidfuzz import fuzz, process
        from utils.common.text_utils import title_spelling_variant

        self.songs(None)
        key = normalize(title)
        # rapidfuzz first: comparing every title by SequenceMatcher takes seconds
        close = process.extract(key, list(self._by_title), scorer=fuzz.ratio, limit=None,
                                score_cutoff=SONG_REQUEST_RESEMBLING_TITLE_MIN_RATIO)
        return list({song.id: song for found, _, _ in close if found != key for song in self._by_title[found]
                     if title_spelling_variant(title, song.title)}.values())


class LibraryFiles:
    """The music library's files by length (files_index.song_files_by_length()),
    read at the first lookup - for one run's requests."""

    def __init__(self, session):
        self.session = session
        self._by_length = None
        self._songs_by_length = None

    def by_length(self) -> dict:
        """files_index.song_files_by_length(), empty when it can't be read."""
        if self._by_length is None:
            from utils.database.files_index import song_files_by_length
            try:
                self._by_length = song_files_by_length()
            except Exception as exc:
                flog(f"Song requests: the library's file lengths couldn't be read: {exc!r}")
                self._by_length = {}
        return self._by_length

    def lengths(self, song_id: int) -> list[int]:
        """The lengths of the song's files."""
        return [length for length, files in self.by_length().items() if any(file[0] == song_id for file in files)]

    def as_long_as(self, duration_s: int | None) -> list[tuple]:
        """(song id, path, tag artist, tag title) of the files as long as that,
        give or take SONG_REQUEST_LIBRARY_FILE_MAX_LENGTH_DIFF_S."""
        if not duration_s:
            return []
        margin = SONG_REQUEST_LIBRARY_FILE_MAX_LENGTH_DIFF_S
        return [file for length in range(duration_s - margin, duration_s + margin + 1)
                for file in self.by_length().get(length, ())]


    def ids_as_long_as(self, duration_s: int | None) -> set[int]:
        """The songs (ids) with a file or a YouTube video as long as that,
        give or take SONG_REQUEST_SAME_LENGTH_DIFF_S."""
        if not duration_s:
            return set()
        if self._songs_by_length is None:
            self._songs_by_length = {length: {file[0] for file in files} for length, files in self.by_length().items()}
            for song_id, length in (self.session.query(Song.id, YoutubeVideoDuration.duration_s)
                                    .join(YoutubeVideoDuration, YoutubeVideoDuration.video_id == Song.youtube_video_id)):
                self._songs_by_length.setdefault(length, set()).add(song_id)
        margin = SONG_REQUEST_SAME_LENGTH_DIFF_S
        return set().union(*(self._songs_by_length.get(length, ())
                             for length in range(duration_s - margin, duration_s + margin + 1)))


def library_file_song(case: SongRequestCase, matcher, files: LibraryFiles, names: "ArtistNames",
                      fetch: bool = True) -> tuple | None:
    """(song, why) when the owner's library has a file as long as the request
    and named alike: every word of the file's name, of its tags or of the
    song's artist and title is in the request's texts (_request_texts()), or
    - the request's artist being none the database knows - the titles are the
    same without brackets, or that artist is itself the song's title ("World
    Of Sloth" / "SMT if... (PSX OST)", "Our Moment" / "Full Lyrics Video":
    a video title "<song> - <what it is from>", 2026-12-23). 2026-12-22: 17 of a playlist's 18 requests were
    songs imported from mp3s ripped from the very videos asked for (lengths
    equal to the second), 10 of them offered nothing: "Dante2Sparda" /
    "X/1999 eX dream (opening theme song)", "CalgryFlame" / "Adiemus". For a
    request naming a version only a song or a file that is one
    (_fits_version()): "Stressed Out (Tomsize Remix)" was offered the
    original, as long (2026-12-25). None for none or several songs."""
    near = files.as_long_as(case.duration_s)
    if not near:
        return None
    texts = _request_texts(case, fetch, names)
    wanted = _wanted_version(case, texts)
    asked_words = set(_plain_words(" ".join(texts)))
    asked_title = _core_title(case.latest.title)
    uploader = not case.latest.artist or matcher.artist(case.latest.artist) is None
    asked_artist = _core_title(case.latest.artist)
    by_name, by_title, by_artist = {}, {}, {}
    for song_id, path, artist, title in near:
        song = files.session.get(Song, song_id)
        if song is None or not _kind_fits(case, [song]) or (wanted is not None and not (
                _fits_version(song, wanted) or names_version_kind(f"{Path(path).stem} {title or ''}", wanted.kind))):
            continue
        for name in (Path(path).stem, f"{artist or ''} {title or ''}" if artist and title else "",
                     f"{song_artist_name(song)} {song.title}"):
            words = _plain_words(name)
            if len(set(words)) > 1 and len("".join(words)) >= SONG_REQUEST_LIBRARY_FILE_MIN_CHARS \
                    and set(words) <= asked_words:
                by_name[song.id] = song
        stored_titles = {_core_title(song.title), _core_title(title)}
        if uploader and len(asked_title.replace(" ", "")) >= 4 and asked_title in stored_titles:
            by_title[song.id] = song
        if uploader and len(asked_artist.replace(" ", "")) >= SONG_REQUEST_LIBRARY_FILE_MIN_CHARS \
                and asked_artist in stored_titles:
            by_artist[song.id] = song
    found = by_name or by_title or by_artist
    if len(found) != 1:
        return None
    song = next(iter(found.values()))
    why = f'{song_artist_name(song)}\'s "{song.title}" - your library\'s file of it is named alike and as long'
    if by_name:
        return song, why
    if by_title:
        return song, f'{why}; the request\'s artist "{case.latest.artist}" {_UPLOADER_READING}'
    return song, f'{why}; the request\'s artist "{case.latest.artist}" is its title'


def recording_as_long(case: SongRequestCase, found: tuple | None, files: LibraryFiles) -> tuple | None:
    """`found` ((song, why) a request may be), or instead of its song, a plain
    one, the one other song of that artist and title whose library file is as
    long as the request, when no file of `found`'s own is: "Yello ~ Lost
    Again" / "Extended 12", 441 s, was offered the studio song, not the
    extended version whose file lasts 440 s (2026-12-23). A version only when
    the request says a word of its marker (Metronomy's "The Bay" isn't its
    remix), and never instead of one: many a live or remix file is stored as
    the plain song (both measured over 1067 past requests)."""
    if found is None or getattr(found[0], "version_kind", None):
        return found
    near = {song_id for song_id, *_ in files.as_long_as(case.duration_s)}
    song = found[0]
    if not near or song.id in near:
        return found
    key, asked = _core_title(song.title), set(_plain_words(f"{case.latest.artist or ''} {case.latest.title or ''}"))
    others = [other for other in _kind_fits(case, [s for s in map(lambda i: files.session.get(Song, i), near) if s])
              if other.artist_id == song.artist_id and _core_title(other.title) == key
              and (not other.version_kind or asked & _marker_words(other))]
    if len(others) != 1:
        return found
    label = others[0].version_label or others[0].version_kind
    why = (f'{song_artist_name(others[0])}\'s "{others[0].title}{f" ({label})" if label else ""}" - your '
           "library's file of it is as long as the request")
    if found[1].endswith(_UPLOADER_READING):  # possible_doubt() looks for it
        why += f'; the request\'s artist "{case.latest.artist}" {_UPLOADER_READING}'
    return others[0], why


def _marker_words(song: Song) -> set[str]:
    """The words saying which version `song` is: "extended" of "extended version"."""
    return set(_plain_words(f"{song.version_kind or ''} {song.version_label or ''}")) - {"version", "mix", "other"}


_DIGITS_EDGE_RE = re.compile(r"(?<=\d)(?=[^\W\d])|(?<=[^\W\d])(?=\d)")


def _plain_words(text: str) -> list[str]:
    """`text`'s words, normalize()d, less those only joining artists; a
    number apart from the letters it's written with ("72go" is "72 - go")."""
    text = re.sub(r"[/_|]", " ", normalize(re.sub(r"[/_|]", " ", text)))
    return [w for w in _DIGITS_EDGE_RE.sub(" ", text).split() if w not in _CO_CREDIT_WORDS]


def _core_title(title: str | None) -> str:
    return normalize(remove_brackets(title or "") or title or "")


def _kind_fits(case: SongRequestCase, songs: list) -> list:
    """`songs` less the full albums unless the request looks like one (its
    title's marker or its length, song_kinds.looks_like_full_album()) -
    songs_for_entry()'s rule, for the songs a request may be: "Original
    Soundtrack" / "The Last of Us Part II", 206 s, was offered Gustavo
    Santaolalla's full album of that title, pre-selected (2026-12-17)."""
    from utils.database.song_kinds import is_full_album, looks_like_full_album
    whole = looks_like_full_album(case.latest.title, case.duration_s)
    return [s for s in songs if whole or not is_full_album(s)]


def joined_title_song(case: SongRequestCase, matcher, titles: TitleIndex) -> tuple | None:
    """(song, sure) when the request's artist - one the database doesn't
    know - and its title are the two halves of the one song of the database
    titled "<artist> - <title>" (normalized): "В Питере" / "пить" is
    Ленинград's "В Питере — пить" (Leina Radio cut the video title at its
    dash, 2026-12-02). `sure` when that title is SONG_REQUEST_JOINED_TITLE_MIN_CHARS
    long and 3 words or more (the review offers it otherwise). A title as
    long is also found, never `sure`, when the database knows such an artist
    or only accents differ: "ROSÉ" / "Colored Boy" is Paramore's
    "Rose-Colored Boy" (2027-01-01). None for none or several."""
    artist, title = case.latest.artist, case.latest.title
    if not artist or not title or is_generic_channel_artist(artist):
        return None
    joined = f"{artist} - {title}"
    key = normalize(joined)
    long_enough = len(key) >= SONG_REQUEST_JOINED_TITLE_MIN_CHARS and len(key.split()) >= 3
    exact = matcher.artist(artist) is None
    found = _kind_fits(case, titles.songs(joined)) if exact or long_enough else []
    if not found and long_enough:
        exact, found = False, _kind_fits(case, titles.songs(fold_diacritics(joined)))
    return (found[0], exact and long_enough) if len(found) == 1 else None


def overlooked_song(case: SongRequestCase, matcher, titles: TitleIndex, files: LibraryFiles) -> tuple | None:
    """(song, why) when nothing else found a song the request may be - each
    would have offered a song added again on 2027-01-01, out of 644 requests:
    - the one song of the title whose artist's name is inside the channel's,
      run together: "KoolandthegangShow" / "Summer Madness";
    - for an artist the database doesn't know, the one song of the title
      when both have something else in brackets: "Jigashi" / "[Donkey Kong 2 OST] Stickerbrush
      Symphony";
    - the one song as long (ids_as_long_as()) whose title the request's
      holds, whoever is asked for: "Kuchen1298" / "Motrhead God was never on
      your Side", "H A R U" / "Lain opening Full". Another artist's song of
      the name can be as long, so it's always doubted.
    A request naming a version is no plain song's. None for none or several."""
    artist, title = case.latest.artist, case.latest.title
    if not title or read_version(title) is not None:
        return None
    core = _core_title(title)
    same_title = [s for s in _kind_fits(case, titles.without_brackets(title)) if not s.version_kind]
    if artist and matcher.artist(artist) is None:
        # A name that is words of its own there ("Carlos Santana") is a related artist's: inbox_auto's own note
        asked, asked_words = _run_together(artist), f" {normalize(artist)} "
        found = [s for s in same_title if any(
            len(_run_together(name)) >= SONG_REQUEST_GLUED_ARTIST_MIN_CHARS and _run_together(name) in asked
            and f" {normalize(name)} " not in asked_words
            for name in filter(None, (s.artist.name, s.artist.name_latin, *artist_synonyms(s.artist))))]
        if len(found) == 1:
            return found[0], (f'{song_artist_name(found[0])}\'s "{found[0].title}" - the channel\'s name, "{artist}", '
                              "holds the artist's")
        # Only brackets on both sides hid it: a plain title was looked up already
        if (len(same_title) == 1 and len(core) >= SONG_REQUEST_JOINED_TITLE_MIN_CHARS and " " in core
                and normalize(title) != core != normalize(same_title[0].title)):
            return same_title[0], (f'the only song titled "{same_title[0].title}" - the request\'s artist "{artist}" '
                                   f'{_UPLOADER_READING}')
    as_long, words = files.ids_as_long_as(case.duration_s), core.split()
    parts = [" ".join(words[i:j]) for i in range(len(words)) for j in range(i + 2, len(words) + 1)] if as_long else []
    found = _kind_fits(case, list({
        song.id: song for part in parts if len(part.replace(" ", "")) >= SONG_REQUEST_SAME_LENGTH_TITLE_MIN_CHARS
        for song in titles.without_brackets(part) if song.id in as_long}.values()))
    if len(found) != 1:
        return None
    case.possible_doubt = "only its title and length agree, not the artist"
    return found[0], f'{song_artist_name(found[0])}\'s "{found[0].title}" - the request names its title and is as long'


def _run_together(name: str) -> str:
    return name_key(fold_diacritics(name.replace("&", " and ")))


def possible_song(case: SongRequestCase, matcher, titles: TitleIndex) -> tuple | None:
    """(song, why) a request nothing settled may be, for the review to offer
    first: its known artist's one song titled as the artist itself, the
    request's title being about as alike to that name
    (SONG_REQUEST_SELF_TITLED_MIN_SIMILARITY) - "Defekt Muzgó" / "Defekt
    mózgu" is the band's song stored as "Defekt Muzgó" (2026-12-02) -, else
    the one song of it the title names once its cover credit and a trailing
    "by <the artist>" are cut (_credited_title_song()), else the song the
    request's names read loosely are (_loosely_named_song()), else the song
    of its title an artist of a resembling name has
    (_resembling_artist_song()). None otherwise."""
    from utils.common.text_utils import similarity

    artist, title = case.latest.artist, case.latest.title
    known = known_exactly(artist, matcher) if artist and title else None
    if known is not None:
        names = {normalize(n) for n in (known.name, getattr(known, "name_latin", None), *artist_synonyms(known))
                 if n}
        if (credited := _credited_title_song(case, known, names)) is not None:
            return credited
        songs = _kind_fits(case, [s for s in getattr(known, "songs", None) or [] if normalize(s.title or "") in names])
        if len(songs) == 1 and any(similarity(normalize(title), n) >= SONG_REQUEST_SELF_TITLED_MIN_SIMILARITY
                                   for n in names):
            return songs[0], f'{known.name}\'s song titled as the artist itself - "{title}" may be its real title'
    return (_loosely_named_song(case, matcher) or performers_cover_inside(case, matcher)
            or _resembling_artist_song(case, titles) or _song_titled_as_artist(case, matcher, titles)
            or _version_of_title(case, titles)) if title else None


def _version_of_title(case: SongRequestCase, titles: TitleIndex) -> tuple | None:
    """(song, why) for the one version of the title and kind the request names
    whose label or artist has every name of the request's label: "Turn Off The
    Light (Marini Remix)", asked for under an uploader's name, is Jaques Le
    Noir's with the "Sandro Marini Remix" (2026-12-30). None for a request
    naming no version, or one with nobody's name in it."""
    asked = read_version(case.latest.title)
    names = {*normalize(asked.label or "").split()} - DUPLICATE_VERSION_WORDS if asked else None
    found = [song for song in _kind_fits(case, titles.songs(asked.title)) if song.version_kind == asked.kind
             and names <= {*normalize(f"{song.version_label or ''} {song_artist_name(song)}").split()}] if names else []
    return (found[0], f'{song_artist_name(found[0])}\'s "{found[0].title}" - the only version of the title that '
                      f'has "{asked.label}"') if len(found) == 1 else None


def _song_titled_as_artist(case: SongRequestCase, matcher, titles: TitleIndex) -> tuple | None:
    """(song, why) for a request whose title says only what the upload is
    (describes_song()'s "song", or CLIP_WORDS): the one song titled as its
    artist part, one the database knows no artist by - "Ki czort" /
    "videoklip" is Ørganek's, "\"Czeczenia\" (Chechnya)" / "Polish song about
    the war in Chechnya" Leszek Czajkowski's (2026-12-22, both offered
    nothing). None for none or several."""
    artist, title = case.latest.artist, case.latest.title
    if not artist or matcher.artist(artist) is not None \
            or (normalize(title) not in CLIP_WORDS and describes_song(title) != "song"):
        return None
    songs = _kind_fits(case, titles.songs(described_name(artist)))
    if len(songs) != 1:
        return None
    return songs[0], (f'the only song titled "{songs[0].title}" ({song_artist_name(songs[0])}) - the request\'s title '
                      f'"{title}" only says what the upload is')


def performers_cover_inside(case: SongRequestCase, matcher, by_channel: bool = False) -> tuple | None:
    """(song, why) for a request saying it is a cover, by a known artist: that
    artist's one cover whose title stands in the request's title as whole
    words and names a song by itself (is_distinctive_title()) - "GTA 4 Theme
    Song Piano Cover (Liberty City Nocturne)" is GTASeriesVideos' "GTA 4
    Theme Song", "If Pumped Up Kicks was an 80s song... (Synthwave Cover)"
    Philipp's "Pumped Up Kicks" (2026-12-19, both offered nothing). None
    otherwise; never a song that isn't a cover. `by_channel`: the performer
    is the video's channel (asked of yt-dlp for a title saying "cover"), the
    request's artist the one covered - ABBA's "Gimme Gimme Gimme Cover in
    Attic Greek (BRONZECORE)" on "the_miracle_aligner" was offered ABBA's own
    song (2026-12-22)."""
    from utils.common.cover_names import read_cover
    from utils.database.song_kinds import is_cover
    from utils.discoveries.import_engine import _title_core, is_distinctive_title

    report = case.latest
    if not report.artist or not report.title:
        return None
    performer, covered = report.artist, None
    if by_channel:
        if not re.search(r"\bcover\b", report.title, re.IGNORECASE) or (covered := matcher.artist(performer)) is None:
            return None
        performer = (video_channel(case) or "").replace("_", " ")
    elif read_cover(None, report.title) is None:
        return None
    known = matcher.artist(performer) if performer else None
    if known is None or normalize(known.name) != normalize(performer):
        return None
    asked = f" {_title_core(report.title)} "
    found = [song for song in getattr(known, "songs", None) or []
             if is_cover(song) and not getattr(song, "version_kind", None) and is_distinctive_title(song.title or "")
             and (covered is None or song.covered_artist_id == covered.id)
             and f" {_title_core(song.title)} " in asked]
    if len(found) != 1:
        return None
    return found[0], (f'{song_artist_name(found[0])}\'s cover "{found[0].title}" - its title stands in the '
                      "request's")


# "Céu (Oficial)": the artist's channel
_OFFICIAL_BRACKET_RE = re.compile(r"\s*[(\[]\s*(?:official|oficial|officiel)\s*[)\]]\s*$", re.IGNORECASE)
# Starts _surely_its_artist()'s reason (possible_doubt() looks for it)
_SURE_ARTIST_READING = "surely the artist meant: "


def _surely_its_artist(asked: str, song: Song) -> str | None:
    """Why the artist a request names surely is that of `song`, which has the
    very title asked for (2026-12-23) - else None: the name with an
    "(Oficial)" after it ("Céu (Oficial)"), or every artist of a song of
    several named in it ("Упершыню па-беларуску! Маргарыта Ляўчук feat.
    Nizkiz")."""
    from utils.database.song_artists import song_all_artists

    key, artists = normalize(asked), song_all_artists(song)
    names = [{normalize(n) for n in (a.name, getattr(a, "name_latin", None), *artist_synonyms(a)) if n} - {""}
             for a in artists]
    if (bare := normalize(_OFFICIAL_BRACKET_RE.sub("", asked))) != key and any(bare in own for own in names):
        return f'"{asked}" is {song_artist_name(song)}\'s channel'
    if len(artists) > 1 and all(any(f" {n} " in f" {key} " for n in own) for own in names):
        return f'all its artists are named in the request\'s "{asked}"'
    return None


def _resembling_artist_song(case: SongRequestCase, titles: TitleIndex) -> tuple | None:
    """(song, why) for the one song titled as the request (as the import
    reads it) whose artist (main or additional, by its name, Latin form or a
    synonym) is a name the request's artist starts with or that starts it
    (related_artist_names(): "Elijah N" / "Elijah"), one of the request's
    joined artists ("Vanic x K.Flay": Zella Day's "Make Me Fade" with
    K.Flay), or a typo apart (title_spelling_variant(): "Meja" / "Maja");
    when no song has the very title, a title a typo apart too ("All 'Bout
    The Money" / "All About The Money"). Not pre-selected (owner,
    2026-12-17: "Queen" / Queen Latifah's song is the Santana case again):
    case.possible_doubt says why it may be the song - unless the title is
    the very one and _surely_its_artist() knows the artist. A version, a full album or a
    cover is never offered for a request that isn't one (a request naming a
    version isn't looked up). 2026-12-16: all three were offered only adding
    them again. None for none or several."""
    from utils.common.artist_credits import propose_artist_split
    from utils.common.cover_names import read_cover
    from utils.common.text_utils import title_spelling_variant
    from utils.database.song_artists import song_all_artists
    from utils.database.song_kinds import is_cover, is_full_album

    asked = (case.latest.artist or "").strip()
    entry = case.metadata()
    title = entry.title or case.latest.title
    if not asked or not title or is_generic_channel_artist(asked) or read_version(title):
        return None
    cover = entry.is_cover or read_cover(None, title) is not None
    split = propose_artist_split(asked)
    parts = {normalize(n) for n in (*split.main, *split.feat)} - {normalize(asked)} if split else set()

    def how(song) -> str | None:
        """Why the song's artist may be the one the request names."""
        if is_full_album(song) or getattr(song, "version_kind", None) or is_cover(song) != cover:
            return None
        for artist in song_all_artists(song):
            for name in filter(None, (artist.name, getattr(artist, "name_latin", None), *artist_synonyms(artist))):
                if related_artist_names(asked, name):
                    return f'"{artist.name}" may be the request\'s "{asked}"'
                if normalize(name) in parts:
                    return f'it credits {artist.name}, one of the request\'s artists "{asked}"'
                if title_spelling_variant(asked, name):
                    return f'"{artist.name}" may be the request\'s "{asked}" misspelt'
        return None

    found = {song.id: (song, reading) for song in titles.songs(title) if (reading := how(song))}
    if len(found) == 1:
        [(song, _)] = found.values()
        if sure := _surely_its_artist(asked, song):
            return song, f'{song_artist_name(song)}\'s "{song.title}" - {_SURE_ARTIST_READING}{sure}'
    if not found:
        found = {song.id: (song, f"{reading}, the title spelt otherwise")
                 for song in titles.resembling(title) if (reading := how(song))}
    if len(found) != 1:
        return None
    [(song, why)] = found.values()
    # "ĄĘ" is Łona's "Ą, ę": the artist's own name and the title's very letters
    if not (_credits(song, asked) and _part_key(title).replace(" ", "") == _part_key(song.title).replace(" ", "")):
        case.possible_doubt = why
    return song, f'{song_artist_name(song)}\'s "{song.title}" - {why}'


# The artist with the song's title in quotes in a request's artist field:
# "JENNIFER PAIGE 'CRUSH'" / "Original Version" (2026-12-11)
_ARTIST_QUOTED_TITLE_RE = re.compile(r"^(?P<name>[^'‘’\"“”„«»]+?)\s+['‘’\"“”„«](?P<title>[^'‘’\"“”„«»]+)['‘’\"“”»]\s*$")
# A leading track number with only a space after it ("12 Aria Skoluby"),
# which strip_track_number_prefix() leaves ("1979" stays a title)
_LEADING_NUMBER_RE = re.compile(r"^\d{1,3}\s+(?=\D)")
# How many words a title may run on past a stored title it starts with for
# that to be maybe upload junk, not a longer title ("Love" isn't "Love Me Do")
_JUNK_TAIL_MIN_WORDS = 3


def _artist_with_quoted_title(artist: str | None, matcher) -> tuple | None:
    """(the database's artist name, title) of a request's artist field
    "<known artist> '<title>'" ("JENNIFER PAIGE 'CRUSH'"); None otherwise."""
    match = _ARTIST_QUOTED_TITLE_RE.match((artist or "").strip())
    known = known_exactly(match["name"].strip(), matcher) if match else None
    return (known.name, match["title"].strip()) if known is not None and match["title"].strip() else None


def _title_variants(title: str, asked_artist: str | None, reading_artist: str) -> list[tuple[str, str]]:
    """(title, how it was read) to look a reading's song up by, as asked
    first: the part after or before a " - " (dashed_title()), without a leading track number, each
    bracket's text ("[Kono Yubi Tomare]": a Latin title), and joined with
    the request's own artist when that is the stored title's other half
    ("L'homme armé" / "The Armed Man - Karl Jenkins": Karl Jenkins' "L'homme
    armé - The Armed Man")."""
    from utils.discoveries.import_engine import dashed_title

    variants = [(title, "")]
    if dashed := dashed_title(title):
        head, last, about_upload = dashed
        variants.append((last, f'the part after " - " ("{last}")'))
        if about_upload:
            variants.append((head, f'the part before " - " ("{head}")'))
    if (bare := _LEADING_NUMBER_RE.sub("", title)) != title and bare.strip():
        variants.append((bare.strip(), "without the track number"))
    for bracket in BRACKETED.findall(title):
        inner = bracket.strip("()[] ")
        if inner and inner != title:
            variants.append((inner, f'the bracket "{inner}" as the title'))
    if asked_artist and name_key(asked_artist) != name_key(reading_artist):
        for joined in (f"{asked_artist} - {title}", f"{title} - {asked_artist}"):
            variants.append((joined, f'the request\'s artist and title together ("{joined}")'))
    return variants


def _title_tail(title: str, song: Song) -> list[str]:
    """The words `title` runs on by past the song's title it starts with
    (LocalSongMatcher._title_prefix()'s loose reading) - none when it is that
    title, or one that only resembles it."""
    from utils.database.latin_names import song_titles
    from utils.discoveries.import_engine import _title_core

    wanted = _title_core(title)
    tails = [wanted[len(stored):].split() for stored in filter(None, map(_title_core, song_titles(song)))
             if wanted == stored or wanted.startswith(stored + " ")]
    return min(tails, key=len, default=[])


def _loosely_named_song(case: SongRequestCase, matcher) -> tuple | None:
    """(song, why) the request may be read loosely, as an import's "similar
    song" question reads it (LocalSongMatcher.match_similar() with its title
    guesses: a similar title, "Cum On Feel The Noize" / "Cum on Feel Noize",
    or one it starts with before upload junk, "Tubthumping Officiel official
    ..."; a tail with none of UPLOAD_TAIL_WORDS nor of the version's label may
    be the title's: "Звезда" for "Звезда по имени Солнце" is doubted,
    2026-12-26), by its known artist, a reading's (case.suggestions: a known
    artist named inside the title) or the artist field's own quoted title
    (_artist_with_quoted_title()), each title also read as _title_variants()
    gives it. A title naming a live performance (read_version(): "(Live
    session)", "- Eurovision 2009") is looked up without it - the same song,
    maybe another recording, only offered -, and so is one naming the song's
    own longer mix (_is_own_long_mix()); one naming any other version
    (an edit, a remix, acoustic) isn't looked up: "Superstition (Todd Terje
    Edit)" is no "Superstition". Last, for a request whose artist the
    database doesn't know (an uploader: "KianLowes"), the one song titled so
    when the title is distinctive (is_distinctive_title()) and nothing
    reads another artist out of the request. 2026-12-11: none
    of these was offered and most were added again. None otherwise."""
    from config.constants import VERSION_LIVE
    from utils.discoveries.import_engine import is_distinctive_title

    report = case.latest
    entries = []
    if report.artist and matcher.artist(report.artist) is not None:
        entries.append(case.metadata())
    entries += [case.metadata(*reading) for reading in case.suggestions if reading[0] and matcher.artist(reading[0])]
    if (quoted := _artist_with_quoted_title(report.artist, matcher)) is not None:
        entries.append(case.metadata(*quoted))
    for entry in entries:
        if not entry.title:
            continue
        version = read_version(entry.title)
        if version is not None and version.kind != VERSION_LIVE and not _is_own_long_mix(version):
            continue
        named = "a live performance" if version is not None and version.kind == VERSION_LIVE else "a longer mix"
        live = f' - the request names {named} ("{version.label or version.kind}"), maybe another ' \
               f"recording" if version is not None else ""
        title = version.title if version is not None else entry.title
        if version is not None and version.kind == VERSION_LIVE:
            # Said twice: "Wizje na Żywo (Live)" is "Wizje" (2026-12-25)
            title = _LIVE_TAIL_RE.sub("", title)
        for variant, how in _title_variants(title, report.artist, entry.artist):
            wanted = entry.copy_with(title=variant)
            song = matcher.match(wanted) or matcher.match_similar(wanted, title_guesses=True)
            tail = _title_tail(variant, song) if song is not None else []
            if song is None or 0 < len(tail) < _JUNK_TAIL_MIN_WORDS and not UPLOAD_TAIL_WORDS.issuperset(tail):
                continue
            if tail and not {*UPLOAD_TAIL_WORDS, *normalize(song.version_label or "").split()} & {*tail}:
                case.possible_doubt = f'the request\'s title goes on: "{" ".join(tail)}"'
            read = f", read as {how}" if how else ""
            return song, (f'{song_artist_name(song)}\'s "{song.title}" - the request\'s title read loosely'
                          f'{read}{live}')
    # A reading's artist (a new one: a known one was looked up above) is no uploader
    asked = case.metadata()
    if (case.suggested or not asked.title or not is_distinctive_title(asked.title) or read_version(asked.title)
            or (report.artist and matcher.artist(report.artist) is not None)):
        return None
    song = matcher.match_similar(asked.copy_with(artist=None), title_guesses=True)
    if song is None:
        return None
    return song, f'the only song titled "{song.title}" - the request\'s artist "{report.artist}" {_UPLOADER_READING}'


# "Live" itself may be the title's last word ("Long Live"), these never are
_LIVE_TAIL_RE = re.compile(r"(?<=\S)\s+(?:na [żz]ywo|en vivo|ao vivo|dal vivo)\s*$", re.IGNORECASE)
_OWN_LONG_MIX_WORDS = {"original", "extended", "long", "full", "mix", "version", "12", "inch"}


def _is_own_long_mix(version) -> bool:
    """A version_names.VersionReading naming the song's longer mix with
    nobody's name in it: "Chillin' (Original Extended Mix)", 291 s, is the
    recording stored as Modjo's "Chillin'" (2026-12-23); "(Todd Terje
    Extended Mix)" is a remixer's."""
    words = set(normalize(version.label or "").split())
    return bool(words & {"extended", "long"}) and words <= _OWN_LONG_MIX_WORDS


# The end of the reason _loosely_named_song() gives for another artist's song
# of the title an unknown artist asked for (possible_doubt() looks for it)
_UPLOADER_READING = "is none the database knows (an uploader?)"
# ... and video_titled_song(): found by the title alone too
_VIDEO_TITLE_READING = "as its video's whole title"


def _credits(song: Song, name: str | None) -> bool:
    """Whether `name` is one of the song's artists, by any name of theirs."""
    from utils.database.song_artists import song_all_artists
    return bool(normalize(name or "")) and any(normalize(name) == normalize(own) for artist in song_all_artists(song)
                                               for own in artist_own_names(artist))


def _performer_named(case: SongRequestCase, fetch: bool) -> str | None:
    """Why the request's artist, one music.db doesn't know, looks like a real
    performer rather than an uploader - its video's channel is its "- Topic"
    or "VEVO" one, the video's title starts "<artist> - ", MusicBrainz knows
    an artist of that name -, else None. `fetch` = False reads only video
    data fetched already. "Rick Astley - Never Gonna Give You Up" was offered The Black Keys'
    cover first as "the only song titled so" (2026-12-18)."""
    from utils.common.musicbrainz_artists import artist_on_musicbrainz

    key = name_key(case.latest.artist or "")
    for info in [video_info(case)] if fetch else fetched_video_infos(case):
        info = info or {}
        if on_own_channel(info, case.latest.artist):
            return f'its video is on the channel "{info.get("channel") or info.get("uploader")}"'
        if name_key((info.get("title") or "").split(" - ", 1)[0]) == key and " - " in (info.get("title") or ""):
            return "its video's title starts with the name"
    if artist_on_musicbrainz(case.latest.artist):
        return "MusicBrainz knows an artist of that name"
    return None


# Words a single-word "artist" named in a title isn't counted as another
# performer for (they're an upload's words, whatever artist bears the name)
_NAMED_ARTIST_STOP_WORDS = {"official", "video", "audio", "lyrics", "lyric", "live", "remix", "music", "topic",
                            "version", "original", "soundtrack", "radio", "cover", "intro", "outro", "edit",
                            "full", "album", "single", "remastered", "remaster", "hd", "hq", "feat", "with", "film"}
# Connecting two performers credited together ("Bing Crosby and The Andrews Sisters")
_CO_CREDIT_WORDS = {*ARTIST_JOINING_WORDS, "with", "feat", "ft", "featuring", "x", "vs"}
_NAMED_ARTIST_MAX_WORDS = 6
_SEGMENT_BREAK = "\x00"
_QUOTED_RE = re.compile(r"[\"“”„«»]+[^\"“”„«»]*[\"“”„«»]+|''[^']*''")


class ArtistNames:
    """Every artist by its normalize()d names (name, Latin form, synonyms;
    "&" also as "and"; in Latin letters, script_utils.matching_key(): "Н.Р.М."
    is "N.R.M."; a long enough name without its leading "The" -
    "KLEZMATICS" is The Klezmatics -; a joined name's parts in any order
    under _parts_key() - "MARO & NASAYA" is "NASAYA & MARO"), read at the
    first lookup - for one run's requests."""

    def __init__(self, session):
        self.session = session
        self._by_name = None

    def by_name(self) -> dict:
        if self._by_name is None:
            from utils.common.script_utils import matching_key
            from utils.database.datatables import Artist
            self._by_name = {}
            for artist in self.session.query(Artist).all():
                names = (artist.name, getattr(artist, "name_latin", None), *artist_synonyms(artist))
                for name in filter(None, names):
                    keys = {normalize(name), normalize(name.replace("&", " and "))} - {""}
                    keys |= {k[4:] for k in keys if k.startswith("the ") and len(k) - 4 >= _BARE_THE_NAME_MIN_CHARS}
                    keys |= set(filter(None, map(_parts_key, keys)))
                    keys |= {matching_key(k) for k in keys if not k.startswith("\x01")}
                    for key in keys:
                        if len(key) >= 3 and not key.isdigit() and key not in GENERIC_TOPIC_CHANNELS:
                            self._by_name.setdefault(key, []).append(artist)
        return self._by_name

    def spans(self, words: list) -> list[tuple]:
        """(start, end, artist) of every known artist's name among `words`
        (n-grams that never cross a _SEGMENT_BREAK)."""
        by_name, found = self.by_name(), []
        for start in range(len(words)):
            for end in range(start + 1, min(len(words), start + _NAMED_ARTIST_MAX_WORDS) + 1):
                if words[end - 1] == _SEGMENT_BREAK:
                    break
                key = " ".join(words[start:end])
                for artist in {a.id: a for k in (key, _parts_key(key)) if k for a in by_name.get(k, ())}.values():
                    found.append((start, end, artist))
        # Only the longest of one artist's names: "Andrews Sisters" inside "The Andrews Sisters"
        return [(s, e, a) for s, e, a in found
                if not any(o.id == a.id and s2 <= s and e <= e2 and (s2, e2) != (s, e) for s2, e2, o in found)]


# A name left after its leading "The" counts alone only this long: "The
# Klezmatics" is "KLEZMATICS", "The Band" isn't every "band"
_BARE_THE_NAME_MIN_CHARS = 6


def _parts_key(key: str) -> str | None:
    """A normalize()d joined name ("maro and nasaya") as its parts sorted,
    marked apart from plain names; None for a name of one part."""
    parts = key.split(" and ")
    return "\x01" + " and ".join(sorted(parts)) if len(parts) > 1 and all(parts) else None


def _segment_words(texts) -> list[str]:
    words = []
    for text in texts:
        if text:
            words += [*normalize(text.replace("&", " and ")).split(), _SEGMENT_BREAK]
    return words


# Where a title may start or end inside a request's or a video's title: a
# dash, a colon, a bracket (Japanese "「」" too: "嘘とカメレオン「されど奇術師は賽を振る」MV"),
# quotes, "by" / "with" / "feat." ("Paulina by No Doubt", "Renegade Styx with
# lyrics", "Fela Kuti- Zombie")
_TITLE_CHUNK_PATTERN = (r"\s+[-–—~]+\s*|\s*[-–—~]+\s+|[:|/\\()\[\]{}\"“”„«»「」『』]+|''|"
                        r"\s+(?:by|with|feat\.?|ft\.?|featuring)\s+|\s+(?:feat|ft|prod)\.")
_TITLE_CHUNK_RE = re.compile(_TITLE_CHUNK_PATTERN, re.IGNORECASE)
# ... a "/" kept too, being part of a title: Archive's "Collapse/Collide" in
# '"1984" & Archive: "Collapse/Collide"' (2026-12-17)
_TITLE_CHUNK_KEEPING_SLASH_RE = re.compile(_TITLE_CHUNK_PATTERN.replace("/", "", 1), re.IGNORECASE)
# A title quoted after a guest's credit: "DIE ANTWOORD ft. The Black Goat
# ‘ALIEN’ (Official Video)" is Die Antwoord's "Alien" (2026-12-17); single
# quotes count only here, being apostrophes elsewhere
_FEAT_QUOTED_TITLE_RE = re.compile(
    rf"(?:^|\s){FEAT_WORD}\s+[^'‘’\"“”]+?\s+['‘\"“]([^'‘’\"“”]+)['’\"”](?=\s|$|[(\[])", re.IGNORECASE)
_VERSION_CUT_WORDS = {"live", "acoustic", "unplugged", "remix", "edit", "official", "lyrics", "video", "audio"}
_EDGE_JUNK_WORDS = _NAMED_ARTIST_STOP_WORDS | {"lyrics", "official", "song", "hd", "hq", "ost", "soundtrack", "the"}


def _title_chunk_keys(texts: list[str], names: "ArtistNames") -> set[str]:
    """Every way a title may stand in the texts: a piece between separators
    (_TITLE_CHUNK_RE, also keeping a "/") or quoted after a "ft. X"
    (_FEAT_QUOTED_TITLE_RE), also with known artists' names, junk words
    (_EDGE_JUNK_WORDS) and numbers (a track number, a year) cut off either
    end - "Renegade Styx" -> "renegade". A title is one of these whole,
    never a part of a longer one ("Love" isn't "Love Me Do")."""
    by_name, keys = names.by_name(), set()
    for text in filter(None, texts):
        for chunk in (*_TITLE_CHUNK_RE.split(text), *_TITLE_CHUNK_KEEPING_SLASH_RE.split(text),
                      *_FEAT_QUOTED_TITLE_RE.findall(text)):
            todo = [tuple(normalize((chunk or "").replace("&", " and ")).split())]
            while todo:
                words = todo.pop()
                if not words or " ".join(words) in keys:
                    continue
                keys.add(" ".join(words))
                cut = next((i for i, w in enumerate(words) if i and w in _VERSION_CUT_WORDS), None)
                if cut is not None:
                    # "volim te live AV": what stands before a version's word
                    todo.append(words[:cut])
                if words[0].isdigit() or words[0] in _EDGE_JUNK_WORDS:
                    todo.append(words[1:])
                if words[-1].isdigit() or words[-1] in _EDGE_JUNK_WORDS:
                    todo.append(words[:-1])
                for n in range(1, min(len(words), _NAMED_ARTIST_MAX_WORDS) + 1):
                    if " ".join(words[:n]) in by_name:
                        todo.append(words[n:])
                    if " ".join(words[-n:]) in by_name:
                        todo.append(words[:-n])
    return keys


def _find_phrase(words: list, phrase: list, avoid: tuple) -> list[int]:
    """Where `phrase` starts among `words`, never overlapping `avoid` (start, end)."""
    n = len(phrase)
    return [i for i in range(len(words) - n + 1) if words[i:i + n] == phrase
            and (i + n <= avoid[0] or i >= avoid[1])]


def _request_texts(case: SongRequestCase, fetch: bool, names: "ArtistNames | None" = None) -> list[str]:
    """What a request says, each its own segment: its artist, its title, its
    video's title and the channel when it names the artist - an artist's own
    "- Topic" channel ("Dusk" on "Gidge - Topic"), or one named exactly as a
    known artist ("Cuphead - Die House [...]" on "The Musical Ghost") - and
    the artists and track YouTube Music credits the video with (yt-dlp's
    "artists" / "track"): "Группа крови" on the band's own channel "Группа
    КИНО" is credited to "Кино" (2026-12-18, offered nothing)."""
    report = case.latest
    texts = [report.artist, report.title]
    # Only a video an earlier step fetched: a real title needs no video data
    # (yt-dlp is slow), test_a_real_title_needs_no_video_data
    info = next(iter(fetched_video_infos(case)), None) if fetch else None
    if info is not None:
        texts.append(info.get("title"))
        texts += [*(info.get("artists") or [info.get("artist")]), info.get("track")]
        channel = (info.get("channel") or info.get("uploader") or "").replace("_", " ")
        if re.search(r"\s-\s*topic\s*$", channel, re.IGNORECASE) and not is_generic_channel_artist(channel):
            texts.append(re.sub(r"\s*-\s*topic\s*$", "", channel, flags=re.IGNORECASE))
        elif names is not None and channel and names.by_name().get(normalize(channel)):
            texts.append(channel)
    return [t for t in texts if t]


_INNER_CREDIT_RE = re.compile(r"\s*\((?:ft|feat|featuring|prod)\.?\s[^()]*\)", re.IGNORECASE)


def _wanted_version(case: SongRequestCase, texts: list[str]):
    """The version a request's texts name surely (song_kinds.sure_version()), else None."""
    from utils.database.song_kinds import sure_version
    for text in texts[1:]:
        # A credit inside the version's bracket hides it: "Die House
        # [Electro Swing Remix (ft. OR3O)]"
        reading = read_version(text) or read_version(_INNER_CREDIT_RE.sub("", text))
        if reading is not None and sure_version(reading):
            return reading
    return None


def _fits_version(song: Song, wanted) -> bool:
    """A live request may be the studio song (another recording, only
    offered); any other version only that version: "B.T.T.T.T.R.Y. (Bag
    Raiders Remix)" is no "B.T.T.T.T.R.Y."."""
    from config.constants import VERSION_LIVE
    kind = getattr(song, "version_kind", None)
    if wanted is None:
        return kind is None or kind == VERSION_LIVE
    return kind == wanted.kind or (wanted.kind == VERSION_LIVE and kind is None) \
        or normalize(wanted.label or wanted.kind) in normalize(song.title or "")


def named_artist_song(case: SongRequestCase, names: ArtistNames, titles: "TitleIndex",
                      fetch: bool = True) -> tuple | None:
    """(song, why) when the request's texts (_request_texts()) name a known
    artist and, apart from that name, one of the artist's song titles - the
    one such song (the longest title wins a tie of several only when it's
    longer). Wherever they stand: after a game's or a radio's prefix ("Mafia
    2: Held for Questioning - Farrell ''Rusty'' Draper" is Rusty Draper's
    #912), swapped, "Paulina by No Doubt", "Renegade Styx with lyrics", the
    artist in a "- Topic" channel. A request saying it is a cover may also
    be the artist's one cover of another artist it names, by any title.
    The title must be a whole piece of a text (_title_chunk_keys()). The
    version rule of _fits_version(). 2026-12-11: 61
    of a playlist's 100 songs already in the database were offered nothing,
    some with readings like "04" / "Free Yourself"."""
    from utils.database.latin_names import song_titles
    from utils.database.song_kinds import is_full_album, looks_like_full_album

    from utils.common.cover_names import read_cover
    from utils.database.song_kinds import is_cover

    texts = _request_texts(case, fetch, names)
    words = _segment_words(texts)
    wanted = _wanted_version(case, texts)
    whole_album = any(looks_like_full_album(t, case.duration_s) for t in texts[1:])
    covers = [reading for t in texts[1:] if (reading := read_cover(None, t)) is not None]
    cover = bool(covers)
    # A cover credit naming the original's artist: the performer's song of the
    # title is its cover, marked or not ("The Edge of Glory - Walk off the
    # Earth (Lady Gaga Cover) Ft. Roomie", 2026-12-17); "Nadji me (Band
    # Cover)" names none, Oktobar 1864's "Nadji me" being the original
    # ... each of a joined credit's artists: Daft Punk's own "Get Lucky" isn't
    # "Get Lucky (Daft Punk & Pharrell Williams Cover)" (2026-12-19)
    covered = {name_key(n) for r in covers if r.covered for n in (r.covered, *_joined_parts(r.covered))}
    spans = names.spans(words)
    chunks = _title_chunk_keys(texts, names)
    latin_chunks = {}
    found = {}
    first = words.index(_SEGMENT_BREAK) if case.latest.artist and _SEGMENT_BREAK in words else 0
    # Then the songs the named artists are only credited on: "Kojey" / "Water
    # with Mahalia & Swindle" is Kojey Radical's "Water" (2026-12-26)
    for credited in (False, True):
        if found:
            break
        for start, end, artist in spans:
            rest = [w for i, w in enumerate(words[:first]) if not start <= i < end]
            if end <= first and len(rest) == 1 and rest[0].isalpha() and rest[0] not in _EDGE_JUNK_WORDS:
                continue  # a first name more: "Carlos Santana" isn't Santana (related_artist_names())
            # The artist's name wherever it stands is no title: "Cave Story" in
            # "Cave Story Remastered Soundtrack"
            named = [(a, b) for a, b, other in spans if other.id == artist.id]
            others = {other.id for _, _, other in spans if other.id != artist.id}
            for song in ([link.song for link in getattr(artist, "additional_song_links", None) or []] if credited
                         else getattr(artist, "songs", None) or []):
                if (is_full_album(song) and not whole_album) or not _fits_version(song, wanted) \
                        or (cover and not is_cover(song) and (not covered or name_key(artist.name) in covered)):
                    continue
                if cover and getattr(song, "covered_artist_id", None) in others and song.id not in found:
                    # Its cover of another artist named, whatever its title: "Baldur's
                    # Gate II + Dark Alliance - Acoustic Guitar Cover (with TABs)" on
                    # Guitars & Dragons' channel is its "Acoustic Guitar Medley"
                    found[song.id] = (song, (0, False, end - start))
                for title in song_titles(song):
                    for phrase, exact in _title_phrases(title, chunks, latin_chunks):
                        for at in _find_phrase(words, phrase, (start, end)):
                            if any(a <= at and at + len(phrase) <= b for a, b in named):
                                continue
                            score = (len(phrase), exact, end - start)
                            if score > found.get(song.id, (None, ()))[1]:
                                found[song.id] = (song, score)
    if not found:
        return _soundtrack_title_song(case, names, titles, wanted)
    ranked = sorted(found.values(), key=lambda pair: pair[1], reverse=True)
    if len(ranked) > 1 and ranked[0][1][:2] == ranked[1][1][:2]:
        tied = [song for song, score in ranked if score[:2] == ranked[0][1][:2]]
        if (song := _requested_performers_cover(case, tied, names)) is None:
            return None
    else:
        song = ranked[0][0]
    return song, (f'{song_artist_name(song)}\'s "{song.title}" - both are named in the request or its video\'s '
                  "title")


def _joined_parts(name: str) -> list[str]:
    """The artists a joined credit ("Daft Punk & Pharrell Williams") names, [] for one."""
    from utils.common.artist_credits import propose_artist_split
    split = propose_artist_split(name)
    return [*split.main, *split.feat] if split else []


def _requested_performers_cover(case: SongRequestCase, tied: list, names: ArtistNames) -> Song | None:
    """Of songs named in a request equally well, the one by the artist the
    request asks for (its artist field, a known artist) when it is a cover of
    every other one's artist - the original's artist named beside the title
    ("Daft Punk | Something About Us | Pomplamoose" asked as Pomplamoose's
    "Daft Punk" is its cover #1807, not Daft Punk's song, 2026-12-19). None
    otherwise."""
    from utils.database.song_artists import song_all_artists

    asked = {a.id for a in names.by_name().get(normalize(case.latest.artist or ""), ())}
    mine = [s for s in tied if asked & {a.id for a in song_all_artists(s)}]
    if len(mine) != 1 or not getattr(mine[0], "covered_artist_id", None):
        return None
    others = [s for s in tied if s is not mine[0]]
    return mine[0] if all(mine[0].covered_artist_id in {a.id for a in song_all_artists(s)} for s in others) else None


def _title_phrases(title: str, chunks: set, latin_chunks: dict) -> list[tuple[list, bool]]:
    """(words, exact) a stored `title` may stand in a request's texts as -
    one of `chunks` (_title_chunk_keys()): without its brackets or with
    their text ("? (Fragezeichen)", "특 (S-Class)" as "특 S-Class"), each part of a
    "<title> - <other title>" ("Barikadn - Barricades" is "Barikadn"), and
    in the other alphabet (script_utils.matching_key(): "Мінск-Менск" is
    "Minsk-Mensk"). `latin_chunks`: the chunks by their matching key, filled
    at the first call of a request. `exact`: the whole title as stored."""
    from utils.common.script_utils import matching_key

    whole = normalize(title)
    keys = [normalize(remove_brackets(title) or "") or whole, whole]
    parts = split_outside_brackets(TITLE_ARTIST_SEPARATOR, title)
    keys += [normalize(remove_brackets(p) or p) for p in parts] if len(parts) > 1 else []
    phrases = []
    for key in dict.fromkeys(keys):
        if len(key) < 3 or key.isdigit():
            continue
        if key not in chunks:
            if not latin_chunks:
                latin_chunks.update({matching_key(c): c for c in chunks})
                latin_chunks.setdefault("", "")
            key = latin_chunks.get(matching_key(key)) or ""
        if key and key in chunks:
            phrases.append((key.split(), key == whole))
    return phrases


# A producer's or a guest's credit in brackets: "(prod.Robin Thicke)"
_CREDIT_BRACKET_RE = re.compile(r"[(\[](?:prod|ft|feat|featuring)\b[^)\]]*[)\]]", re.IGNORECASE)
# A game's / a show's prefix before a colon ("Mafia 2: ", "Mafia 2: (Bonus: Cut): ")
_LEADING_COLON_PREFIX_RE = re.compile(r"^[^:]{1,40}:\s+")


def another_artist_named(case: SongRequestCase, song: Song, names: ArtistNames, fetch: bool = True) -> str | None:
    """The name of a known artist other than `song`'s (main or additional)
    that the request's texts name as a performer - not inside quotes, not in
    a game's "<name>: " prefix, not a word of the song's title, not credited
    together with the song's artist ("Bing Crosby and The Andrews Sisters"),
    not the original's of a cover credit (_covered_artists_of_title()),
    not an upload word (_NAMED_ARTIST_STOP_WORDS). The review doesn't
    pre-select `song` then: "Песняры \"Пагоня\" 1993" asked as Максім
    Багдановіч's was offered his "Пагоня" first, Песняры being in the
    database (2026-12-11). None otherwise."""
    from utils.database.latin_names import song_titles
    from utils.database.song_artists import song_all_artists

    texts = []
    every = _request_texts(case, fetch, names)
    # The video's own title when there is one: the request's names are cut
    # from it, sometimes losing its quotes ("GTA 4" / "The Journey"). Never
    # the channel: a band's singer uploads its songs (Lavon Volski / Крамбамбуля)
    for text in (every[2:3] or every[:2]):
        text = _CREDIT_BRACKET_RE.sub(" ", _QUOTED_RE.sub(" ", text))
        while (cut := _LEADING_COLON_PREFIX_RE.sub("", text, count=1)) != text:
            text = cut
        texts.append(text)
    words = _segment_words(texts)
    # A cover's original artist is named as such, no other performer
    own = {a.id for a in song_all_artists(song)} | {song.artist_id, getattr(song, "covered_artist_id", None)}
    spans = names.spans(words)
    own_spans = [(start, end) for start, end, artist in spans if artist.id in own]
    title_words = set()
    for title in song_titles(song):
        phrase = normalize(remove_brackets(title) or title).split()
        for at in _find_phrase(words, phrase, (0, 0)):
            title_words.update(range(at, at + len(phrase)))
    other_titles = _slash_title_pieces(texts, song)
    descriptor = _artist_descriptor(case, song, spans, words)
    originals = _covered_artists_of_title(every, song, names) if own_spans else set()
    # "Ania", Ania Dąbrowska's first name, is "Anya" only across alphabets
    first_name = normalize(case.latest.artist or "") if _artists_first_name(case, song) else None
    for start, end, artist in spans:
        key = " ".join(words[start:end])
        if artist.id in own | originals or key == first_name or len(key) < 4 \
                or (end - start == 1 and key in _NAMED_ARTIST_STOP_WORDS) or COMPILATION_ARTIST_RE.search(key):
            continue  # a soundtrack's / a radio's name is no performer
        if title_words & set(range(start, end)) or key in other_titles or set(range(start, end)) <= descriptor:
            continue
        if any(start <= o_start and o_end <= end or o_start <= start and end <= o_end for o_start, o_end in own_spans):
            continue  # a longer / shorter name of the song's own artist
        if any(o_end + 1 == start and words[o_end] in _CO_CREDIT_WORDS
               or end + 1 == o_start and words[end] in _CO_CREDIT_WORDS for o_start, o_end in own_spans):
            continue
        return artist.name
    return None


def _covered_artists_of_title(texts: list[str], song: Song, names: ArtistNames) -> set[int]:
    """The ids of the artists a cover credit in `texts` names who have a song
    of `song`'s title themselves: the original's, no other performer, when
    `song` isn't marked as a cover - The Airborne Toxic Event's "Goodbye
    Horses (Q Lazzarus Cover)" (2026-12-23). An artist without the title may
    be the performer ("Štefan (Stephen cover)")."""
    from utils.common.cover_names import read_cover
    from utils.database.latin_names import song_titles

    stored = {normalize(t) for t in song_titles(song)} - {""}
    credited = [n for t in texts if (r := read_cover(None, t)) is not None and r.covered
                for n in (r.covered, *_joined_parts(r.covered))]
    return {a.id for n in credited for a in names.by_name().get(normalize(n), ())
            if any(stored & {normalize(t) for t in song_titles(s)} for s in a.songs)}


def _slash_title_pieces(texts: list[str], song: Song) -> set[str]:
    """The normalize()d pieces of a " / "-separated text one piece of which
    is `song`'s title: the title in other languages, never a performer -
    "Štefan / Stephen / Штефан" is Hrdza's "Štefan", "Stephen" an artist of
    the database too (2026-12-19)."""
    from utils.database.latin_names import song_titles

    stored = {normalize(remove_brackets(t) or t) for t in song_titles(song)} - {""}
    pieces = set()
    for text in texts:
        parts = [normalize(p.replace("&", " and ")) for p in re.split(r"\s+/\s+", text)]
        if len(parts) > 1 and stored & set(parts):
            pieces.update(p for p in parts if p)
    return pieces


def _artist_descriptor(case: SongRequestCase, song: Song, spans: list, words: list) -> set[int]:
    """Positions in `words` of what the request's artist field adds after
    `song`'s own artist when that is a known artist's name followed by words
    naming nobody - a series, not a performer: "Held Gothic Hip Hop" (a
    hip-hop parody of the game Gothic; "Gothic" is the game's soundtrack in
    the database, 2026-12-19). "Held Gothic" (the name alone) adds a
    performer; empty when nothing qualifies."""
    from utils.database.song_artists import song_all_artists

    asked = normalize((case.latest.artist or "").replace("&", " and ")).split()
    own_names = {normalize(n) for a in song_all_artists(song)
                 for n in (a.name, getattr(a, "name_latin", None), *artist_synonyms(a)) if n}
    head = next((n for n in range(len(asked), 0, -1) if " ".join(asked[:n]) in own_names), 0)
    rest = asked[head:] if head else []
    if len(rest) < 2:
        return set()
    # The descriptor starts with a known artist's name and runs on past it
    # with words of no name: "Gothic" + "Hip Hop"
    starts = [end - start for start, end, _ in spans if words[start:end] == rest[:end - start]]
    if not starts or max(starts) >= len(rest) \
            or any(rest[max(starts):][:end - start] == words[start:end] for start, end, _ in spans):
        return set()
    found = set()
    for at in _find_phrase(words, rest, (0, 0)):
        found.update(range(at, at + len(rest)))
    return found


def offer_named_song(case: SongRequestCase, names: ArtistNames, titles: "TitleIndex", matcher=None,
                     files: LibraryFiles | None = None) -> bool:
    """For the owner's review, right before an open case with no song it may
    be is shown (as suggest_from_channel_spelling(), never the automatic
    pass): its YouTube video's title and channel asked of yt-dlp (once per
    video per run) and named_artist_song() tried with them - "Dusk" on
    "Gidge - Topic", "Cuphead - Die House [...]" on The Musical Ghost's
    channel -, else described_song(), else library_file_song() given
    `files`. Whether it found one."""
    if not case.pending or case.possible is not None or not case.youtube_video_ids \
            or case.latest.source == SOURCE_SPOTIFY or video_info(case) is None:
        return False
    found = described_song(case, titles) or named_artist_song(case, names, titles, fetch=True)
    if found is None and files is not None:
        found = library_file_song(case, matcher, files, names)
    if found is None:
        return False
    if files is not None:
        found = recording_as_long(case, found, files)
    case.possible = found
    case.possible_doubt = possible_doubt(case, found[0], names, fetch=True, files=files)
    drop_implausible_readings(case)
    return True


def video_titled_song(case: SongRequestCase, titles: "TitleIndex") -> tuple | None:
    """(song, why) when the whole title of the request's video, brackets
    aside, is that of the one song of the database titled so, at least
    SONG_REQUEST_JOINED_TITLE_MIN_CHARS long and 3 words or more: "SNK" /
    "KOF XIV" of "KOF XIV｜Main Theme｜FOLLOW ME (Full)", cut at its first bar,
    is "KOF XIV Main Theme Follow Me" (2026-12-25). Asks nothing: only of
    videos whose data this run has. None for none or several."""
    for info in known_video_infos(case):
        key = _core_title(info.get("title"))
        # "A Man's a Man for A' That Rabbie Burns" is stored without its "A"
        songs = _kind_fits(case, titles.songs(key) or titles.songs(re.sub(r"^(?:the|an?) ", "", key)))
        if len(songs) == 1 and len(key) >= SONG_REQUEST_JOINED_TITLE_MIN_CHARS and len(key.split()) >= 3:
            return songs[0], f'the only song titled "{songs[0].title}", {_VIDEO_TITLE_READING}'
    return None


def described_song(case: SongRequestCase, titles: "TitleIndex") -> tuple | None:
    """(song, why) for a request with no artist (" - Topic") or a generic
    Topic channel's (collect_song_request_cases() read its suggestions): the one song
    titled as asked that credits every artist its video's "Provided to
    YouTube" description names on the "<title> · <artist> · <artist>" line,
    by name, synonym or surname (artist_reassignment.credited_as()):
    "Melancholia · Mazolewski · Porter" is Wojtek Mazolewski x John Porter's
    #1177 (2026-12-16: only "correct" was offered). The description is a
    yt-dlp call: only right before the case is shown (offer_named_song()),
    never in the automatic pass. None otherwise."""
    from utils.database.artist_reassignment import credited_as

    credits = description_credits(case, nameless=True)
    if not credits:
        return None
    songs = [s for s in _kind_fits(case, titles.songs(case.latest.title))
             if all(credited_as(s, name) for name in credits)]
    if len(songs) != 1:
        return None
    return songs[0], (f'{song_artist_name(songs[0])}\'s "{songs[0].title}" - its video\'s description credits '
                      f'{", ".join(credits)}')


def drop_implausible_readings(case: SongRequestCase) -> None:
    """Never offer a reading whose artist is a number ("04" / "Free
    Yourself [feat. Raff] (L Marie)") nor one titled only with credits
    (credits_only(): "Walk off the Earth" / "(Lady Gaga Cover) Ft. Roomie",
    2026-12-17); with a song the request may be
    (`possible`, not doubted) also none of that song's artist with another
    title ("Rusty Draper" / "Farrell"), nor one whose artist is only words
    of that song's title ("LATO 72" / "go - 2005 r. Autor" for "Lato 72-go",
    2026-12-23) or a single word of the request's title ("POLKA" / "Mafia 2: Vict'ry", "Journey" / "GTA
    4") - the song is offered first instead (2026-12-11)."""
    song = case.possible[0] if case.possible is not None and not case.possible_doubt else None
    title_words = set(normalize(case.latest.title or "").split())
    song_title_words = set(_plain_words(song.title or "")) if song is not None else set()
    keep = []
    for artist, title in case.suggestions:
        key = normalize(artist or "")
        if not key or key.replace(" ", "").isdigit() or credits_only(title):
            continue
        if song is not None:
            song_artist = normalize(song_artist_name(song))
            if key == song_artist and normalize(title or "") != normalize(song.title or ""):
                continue
            if key != song_artist and (" " not in key and key in title_words
                                       or set(_plain_words(key) or [key]) <= song_title_words):
                continue
        keep.append((artist, title))
    if keep != case.suggestions:
        case.suggested, case.also_suggested = (keep[0], keep[1:]) if keep else (None, [])
        if not keep:
            case.suggested_from = None


def _soundtrack_title_song(case, names: ArtistNames, titles: "TitleIndex", wanted) -> tuple | None:
    """(song, why) for a request whose artist is a soundtrack's, a game's or a
    radio's name no artist bears ("Fifa 11 Soundtrack" / "W.A.R.R.I.O.R."):
    the one song of the database titled as the request (its track number
    and brackets cut), by anyone."""
    report = case.latest
    artist = normalize(report.artist or "")
    if not report.title or not COMPILATION_ARTIST_RE.search(artist) or artist in names.by_name():
        return None
    title = remove_brackets(_LEADING_NUMBER_RE.sub("", strip_track_number_prefix(report.title))).strip()
    if len(normalize(title).replace(" ", "")) < 4:
        return None
    found = [s for s in _kind_fits(case, titles.songs(title)) if _fits_version(s, wanted)]
    if len({s.id for s in found}) != 1:
        return None
    song = found[0]
    return song, (f'the only song titled "{song.title}" ({song_artist_name(song)}) - the request\'s artist '
                  f'"{report.artist}" names a soundtrack or a radio, not a performer')


def _credited_title_song(case: SongRequestCase, known, names: set) -> tuple | None:
    """(song, why) when the request's title, read as the import reads it
    (case.metadata()), its cover credit cut (read_cover(), even one naming
    nobody: "(jazz cover)") and then a trailing "by <`known`>" (`names`: its
    normalize()d name, Latin form and synonyms), is exactly (normalized) the
    title of one of `known`'s songs: CeZik's "Ona tańczy dla mnie (jazz cover)
    by CeZik" is its #382 "Ona tańczy dla mnie", a cover of Weekend
    (2026-12-09: the review offered to add it again). A title saying it is a
    cover is only a song that is one: Shakira's own isn't a "[Medieval Style
    Cover]" of it asked under her name (2026-12-29). Else the same with the
    part numbered otherwise (_part_key()): "Oxygene, Pt. 4" is "Oxygène
    (Part 4)" before "Oxygène, Part IV" (2026-12-25). Never a version the
    request doesn't name (_fits_version()): "Sing Me to Sleep" isn't its
    remix - only an extended one, the same recording longer, is, with
    possible_doubt()'s doubt. None for none or several."""
    from config.constants import VERSION_EXTENDED
    from utils.common.cover_names import read_cover
    from utils.database.latin_names import song_titles
    from utils.database.song_kinds import is_cover

    entry = case.metadata()
    title, cover = entry.title or case.latest.title or "", entry.is_cover
    wanted = _wanted_version(case, [known.name, title])
    if (reading := read_cover(known.name, title)) is not None:
        title, cover = reading.title or title, True
    key = normalize(title)
    for name in sorted(names, key=len, reverse=True):
        if key.endswith(f" by {name}") and len(key) > len(name) + 4:
            key = key[:-len(name) - 4].strip()
            break
    if not key:
        return None
    why = f'with a cover credit or "by {known.name}" added'
    for by in (normalize, _part_key, lambda text: _part_key(text, numerals=True)):
        songs = _kind_fits(case, [s for s in getattr(known, "songs", None) or [] if (not cover or is_cover(s))
                                  and (_fits_version(s, wanted) or wanted is None and s.version_kind == VERSION_EXTENDED)
                                  and by(key) in {by(t) for t in song_titles(s)}])
        if songs:
            break
        why = "with the part written otherwise"
    if len(songs) != 1:
        return None
    return songs[0], f'{known.name}\'s song "{songs[0].title}" - the request\'s title is it {why}'


_PART_RE = re.compile(r"\b(?:pt|part)\s+(\d+|[ivx]+)\b")


def _part_key(title: str | None, numerals: bool = False) -> str:
    """normalize() with "Pt." as "Part" - with `numerals`, "Part IV" as "Part
    4" too."""
    def part(match):
        number = match[1]
        if numerals and not number.isdigit():
            number = "1" if number == "i" else (name_numbers(number.upper()) or [number])[0]
        return f"part {number}"
    return _PART_RE.sub(part, normalize(title or ""))


def related_artist_names(a: str | None, b: str | None) -> bool:
    """Whether two artist names may be one artist: equal (normalized), or one
    starting the other by whole words - "Bajaga" / "Bajaga i Instruktori"
    (2026-11-26: the automatic pass added "Moji drugovi" for both in one
    run). The shorter at least SONG_REQUEST_LONE_TITLE_ARTIST_MIN_CHARS long."""
    return related_keys(normalize(a or ""), normalize(b or ""))


def related_keys(ka: str, kb: str, ending: bool = False) -> bool:
    """related_artist_names() of two normalize()d names; `ending` also takes
    one name ending the other by whole words ("Carlos Santana" / "Santana") -
    only for a requested artist the database doesn't know (2026-12-01: the
    pass added "Carlos Santana - Bella" next to "Santana - Bella" #675; the
    owner's choice: a fallback only, an artist found the normal way is
    trusted)."""
    if not ka or not kb:
        return False
    short, long = sorted((ka, kb), key=len)
    return short == long or (len(name_key(short)) >= SONG_REQUEST_LONE_TITLE_ARTIST_MIN_CHARS
                             and (long.startswith(short + " ") or (ending and long.endswith(" " + short))))
