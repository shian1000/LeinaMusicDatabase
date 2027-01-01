import re
import time
import unicodedata
from heapq import heappop, heappush
from utils.common.title_patterns import YEAR

from utils.database.datatables import Song, Artist
from utils.common.song_entry import NEW_ARTIST, as_entry
from utils.database.database_sessions import open_and_set_global_database_sessions

from utils.common.debug import slog, mlog
from utils.common import trace
from utils.database.database_getter import EAGER_ADDITIONAL_ARTISTS, ArtistPool, like, get_artists_from_db_session, get_songs_from_db_session
from utils.database.datatables import artist_categories
from utils.database.database_management import add_db_entry
from utils.common.text_utils import normalize, check_spelling, spelling_lookup_failed, similarity, are_artists_entries_similar, scaled_similarity_threshold, remove_brackets, strip_track_number_prefix, similarity_at_least, strip_trailing_feat, is_blacklisted_album, title_spelling_variant
from utils.common.sanitize.text import strip_trailing_junk_suffix
from utils.common.sanitize.pipeline import SOURCE_REQUEST
from utils.common.version_names import read_version, title_with_version
from utils.common.artist_credits import feat_credits, propose_artist_split, strip_feat_credits, with_credits
from utils.database.latin_names import artist_synonyms, song_titles
from utils.database.other_titles import other_titles
from utils.database.artist_splitting import artist_of_joined_synonym
from utils.database.song_artists import song_all_artists, song_main_artists
from utils.database.song_kinds import (
    is_full_album,
    set_song_kind,
    songs_for_entry,
    strip_full_album_marker,
    title_has_full_album_marker,
)
from config.constants import SINGLES_ALBUM, SONG_KIND_FULL_ALBUM
from config.constants import NAMELESS_AUTO_ACCEPT_MIN_CHARS, NAMELESS_AUTO_ACCEPT_MIN_WORDS, FILE_MATCH_SCORE_TITLE_WEIGHT, FILE_TITLE_PREFIX_MIN_LENGTH, FILE_TITLE_SIMILARITY_THRESHOLD, SPELLING_CHECK_THRESHOLD, TITLE_AMPERSAND_WORDS, UPLOAD_TAIL_WORDS
from config.constants import FILE_TITLE_CENSORED_MIN_LETTERS, FILE_TITLE_SPACELESS_MIN_CHARS
from utils.common import spellcheck_cache
from utils.common.normalizer import and_word_key, fold_diacritics, has_and_word, name_key, with_diacritics_of
from utils.common.musicbrainz_client import MBStats
from utils.ui.artist_split_review import review_artist_splits
from utils.ui.album_resolution_review import offer_album_resolution
from utils.common.output import REVIEW_WIDTH, review_header, show, styled
import questionary
from utils.ui.prompts import ask_yes_no
from sqlalchemy import func, or_
from sqlalchemy.orm import object_session, selectinload
from utils.database.additional_videos import apply_video_links, plan_video_links
from config.constants import ADDITIONAL_VIDEO_IMPORT

# OPTIMIZATION: Cache for spell check results to avoid repeated API calls
# Key: (artist, title) tuple, Value: spell_check_result dict
_SPELL_CHECK_CACHE = {}

# Sentinel stored in artist_cache while an ambiguous artist match is waiting
# for the user to review it after the batch, so repeat occurrences of the
# same artist name reuse the pending state instead of re-querying MusicBrainz
# and queueing a duplicate question.
_PENDING_ARTIST = object()


def _spell_check(artist: str, title: str) -> dict:
    """check_spelling() of the pair through this batch's cache, under the
    key find_similar_artist() / find_similar_song() use - one lookup for
    the three of them."""
    key = (artist, title or "")
    if key in _SPELL_CHECK_CACHE:
        return _SPELL_CHECK_CACHE[key]
    result = check_spelling(artist, title or "")
    # MusicBrainz not answering is asked again next time, not kept
    if not spelling_lookup_failed(result):
        _SPELL_CHECK_CACHE[key] = result
    return result


def musicbrainz_accents(metadata: dict, field: str) -> str | None:
    """The entry's title (`field` "corrected_title") or artist name
    ("corrected_artist") with the accents MusicBrainz spells it with, when
    that is all MusicBrainz changes ("Plesem sama" -> "Plešem sama"); None
    otherwise - a case change alone ("Kese etikete" / "Kese Etikete") or
    other letters keep the name as it came. For a new song or artist only;
    the lookup is the one the import makes anyway (_spell_check())."""
    metadata = as_entry(metadata)
    name = metadata.title if field == "corrected_title" else metadata.artist
    if not name or not metadata.artist or (field == "corrected_title" and metadata.title_checked):
        return None
    spelling = _spell_check(metadata.artist, metadata.title)
    accented = with_diacritics_of(name, spelling.get(field) or "") if spelling.get("found") else None
    if accented and _channel_spells_plain(metadata, accented):
        mlog(f"[Spelling] \"{name}\" kept: its YouTube channel writes it without MusicBrainz's accents "
             f"({accented!r})", trace.DETAIL)
        return None
    return accented


# video id -> its YouTube channel (None when it can't be had), for this run
_VIDEO_CHANNELS: dict = {}


def _entry_channel(metadata) -> str | None:
    """The entry's YouTube channel: as the playlist import read it, else -
    for a request, which Leina Radio sends without one - its video's
    (yt-dlp, once per video and run)."""
    if metadata.channel or metadata.source != SOURCE_REQUEST or not metadata.youtube_video_id:
        return metadata.channel
    video_id = metadata.youtube_video_id
    if video_id not in _VIDEO_CHANNELS:
        from utils.youtube.import_from_playlist import fetch_video_info  # imports this module
        info = fetch_video_info(video_id) or {}
        _VIDEO_CHANNELS[video_id] = info.get("channel") or info.get("uploader") or None
    return _VIDEO_CHANNELS[video_id]


def _channel_spells_plain(metadata, accented: str) -> bool:
    """Whether the entry's YouTube channel has `accented`'s words, whole and
    in a row, without the accents MusicBrainz added: "Kastytis Kerbedis
    Official" for MusicBrainz's "Kąstytis Kerbedis" (2026-12-01; its own data
    misspells him). The artist's own channel knows the name better. Not the
    video's title: the request's names are mostly read from it, so it would
    undo every accent ("Plesem sama")."""
    channel = _entry_channel(metadata)
    if not channel:
        return False
    channel = unicodedata.normalize("NFC", channel)
    folded = fold_diacritics(channel).casefold()
    wanted = fold_diacritics(unicodedata.normalize("NFC", accented)).casefold()
    for found in re.finditer(rf"(?<!\w){re.escape(wanted)}(?!\w)", folded):
        if with_diacritics_of(channel[found.start():found.end()], accented) is not None:
            return True  # the channel's letters lack accents MusicBrainz has
    return False

def find_similar_artist(metadata: dict) -> list:
    """
    Look up whether MusicBrainz's corrected spelling for this artist matches
    one or more artists already in the database.

    Pure lookup - does NOT ask the user. Returns the list of matching Artist
    rows (possibly empty); the caller queues the conflict and lets the user
    resolve it once the whole import batch is done, instead of interrupting
    the import for every ambiguous artist name.
    """
    metadata = as_entry(metadata)
    new_artist_name = metadata.artist
    slog(metadata)

    slog(f"Couldn't find artist {new_artist_name}, trying spellcheck")

    # OPTIMIZATION: Use title for spell check context
    spell_check_result = _spell_check(new_artist_name, metadata.title)

    slog(new_artist_name)
    slog(metadata.title)
    slog(spell_check_result)

    if not spell_check_result.get("found"):
        slog(f"No MusicBrainz match for {new_artist_name}, skipping spellcheck correction", priority=1)
        return []

    corrected_spelling = spell_check_result["corrected_artist"]
    slog(corrected_spelling)

    similarity_percent = similarity(new_artist_name, corrected_spelling)
    slog(new_artist_name)
    slog(corrected_spelling)
    slog(similarity_percent)

    if not (similarity_percent > scaled_similarity_threshold(new_artist_name, corrected_spelling, SPELLING_CHECK_THRESHOLD)):
        return []

    existing_artists = get_artists_from_db_session(artist_categories[0], corrected_spelling)
    if not existing_artists:
        return []

    similar_artists = []
    for art in existing_artists:
        if are_artists_entries_similar(art, corrected_spelling):
            slog(art)
            slog(art.name)
            slog(art.id)
            similar_artists.append(art)
        else:
            slog(f"{art} is not similar to {corrected_spelling}, skipping", priority=1)

    return similar_artists

def find_similar_song(metadata: dict, artist_obj: Artist) -> Song | None:
    """
    Check if a similar song already exists for the artist and return it.

    OPTIMIZATION: Check local database FIRST before expensive API call.
    Only call check_spelling() if no similar songs found locally.

    Returns the matching Song if one is found, otherwise None. Does NOT ask
    the user - callers are expected to queue the conflict and let the user
    resolve it once the whole import batch is done, instead of interrupting
    the import for every match.
    """
    metadata = as_entry(metadata)
    new_artist_name = metadata.artist
    new_title = metadata.title
    slog(f"Couldn't find song {new_artist_name} - {new_title}, trying spellcheck")

    # OPTIMIZATION STEP 1: Check local database for similar songs FIRST (instant).
    # Full albums only for an entry that looks like one, as in find_existing_song():
    # a track "Migration" is never offered the full album "Migration".
    existing_artists_songs = songs_for_entry(get_songs_from_db_session(artist_categories[2], artist_obj.id),
                                             new_title, metadata.duration_s, metadata.project, metadata.is_cover,
                                             bool(metadata.full_album))

    # Try to find a song spelt differently locally (no API call). Bracketed
    # annotations like "(prod. X)" or "(feat. Y)" don't count, so two songs
    # sharing a producer/feature credit aren't alike ("Adieu (prod. Rumak)" vs
    # "Nostalgia (prod. Rumak)"), nor two titles merely sharing letters
    for ex_son in existing_artists_songs:
        if title_spelling_variant(new_title, ex_son.title):
            mlog(f"[Song] \"{new_title}\" may be {ex_son.title!r} (id {ex_son.id}) spelt otherwise", trace.DETAIL)
            return ex_son

    if metadata.title_checked:
        return None  # MusicBrainz's own spelling, already compared above

    mlog(f"[Song] \"{new_artist_name}\" - \"{new_title}\": nothing similar among the artist's "
         f"{len(existing_artists_songs)} song(s), spell check on MusicBrainz", trace.DETAIL)

    # OPTIMIZATION STEP 2: Only call expensive API if no local match found
    spell_check_result = _spell_check(new_artist_name, new_title)

    slog(spell_check_result)

    if not spell_check_result.get("found"):
        slog("      [NO MB MATCH] Spell check found no match, treating as new song", priority=1)
        return None

    corrected_spelling = spell_check_result["corrected_title"]
    slog(corrected_spelling)

    similarity_percent = similarity(new_title, corrected_spelling)
    slog(similarity_percent)

    if(similarity_percent > SPELLING_CHECK_THRESHOLD):
        # Search DB again with corrected spelling - the same title, not one
        # merely containing it (a corrected "Low" isn't "Lowlands")
        cores = _title_cores(corrected_spelling, drop_the=False)
        for ex_son in existing_artists_songs:
            if _stored_core(ex_son.title, drop_the=False) in cores:
                slog(f"      [SPELLCHECK MATCH] Similar song found, deferring decision to caller", priority=1)
                return ex_son

    return None

def find_matching_artist(name: str, session=None) -> Artist | None:
    """
    Look up whether `name` matches an artist already in the database - exact
    match (case-insensitive) first, falling back to another spelling of the
    name (_spelt_alike()) among candidates of a comparable length - never a
    merely similar name, which resolve_artist() asks about.

    Pure read-only lookup - never calls out to MusicBrainz and never creates
    anything. Shared by resolve_artist() (deciding whether a parsed artist
    name already exists) and the YouTube playlist importer's artist/title
    swap detection (checking whether a parsed *title* is actually an
    existing artist's name). Looks in `session`, default the global music
    session - pass the one the found artist will be attached to.
    """
    artist, _ = _match_artist_locally(name, session)
    return artist


def same_name_artists(name: str | None, session=None) -> list[Artist]:
    """Every artist called `name` (case aside) by its name, Latin form or a
    transliteration of its name, `name`'s own Latin forms counted too - in
    id order. More than one is never picked by itself (owner, 2026-12-01: a
    request for the Lithuanian "Rondo" went to the Russian "Рондо", Latin
    form "Rondo"; "Beck" / "BECK" the same): the import asks which, and the
    automatic pass leaves the request for review."""
    if not name or not name.strip():
        return []
    from utils.database.transliterations import worked_out_forms  # imports latin_names' romanizer

    from utils.database.datatables import NameTransliteration

    music_session = session or open_and_set_global_database_sessions()[0]
    names = {n.strip().casefold() for n in (name, *worked_out_forms(name).values()) if n and n.strip()}
    # Compared here, SQLite's lower() leaving "Рондо" as it is; its length()
    # counts characters, so it narrows the rows read
    lengths = {len(n) for n in names} | {len(name.strip())}
    ids = {row_id for row_id, *own in music_session.query(Artist.id, Artist.name, Artist.name_latin).filter(
               or_(func.length(func.trim(Artist.name)).in_(lengths), func.length(func.trim(Artist.name_latin)).in_(lengths)))
           if any((n or "").strip().casefold() in names for n in own)}
    ids |= {row_id for row_id, value in music_session.query(NameTransliteration.row_id, NameTransliteration.value)
            .filter(NameTransliteration.table_name == "artists", NameTransliteration.column_name == "name",
                    func.length(func.trim(NameTransliteration.value)).in_(lengths))
            if (value or "").strip().casefold() in names}
    return music_session.query(Artist).filter(Artist.id.in_(ids)).order_by(Artist.id).all() if ids else []


def _match_artist_locally(name: str, session=None) -> tuple:
    """Does the exact/fuzzy local lookup for find_matching_artist(), also
    returning whether the broad (pre-similarity-filter) search found any
    candidates at all.

    resolve_artist() needs that second bit to preserve its original
    behavior: it only falls back to a MusicBrainz spelling-correction lookup
    when there were truly zero local candidates for the name, not when there
    were candidates that just didn't pass the similarity threshold.
    """
    if not name:
        return None, False

    music_session = session or open_and_set_global_database_sessions()[0]
    artist = ArtistPool.of(music_session).named(name)
    if artist is not None:
        return artist, True
    # "The Ball And Chain" is "The Ball & Chain" (normalize() drops the "&")
    twins = and_word_twins(music_session, name)
    if twins:
        return twins[0], True

    # The search finds artists by their synonyms too ("I nad kropką" is
    # Konkret's), so they're compared like the name.
    def known_names(artist):
        return [n for n in (artist.name, *artist_synonyms(artist)) if n]

    search = normalize(name)
    if not search:
        # Punctuation only (")" read from a broken file name): nothing to search by
        return None, False
    key = name_key(name)
    existing_artists = get_artists_from_db_session(artist_categories[0], search, session=music_session)
    if not existing_artists and search.startswith("the "):
        # The search is substring-based, so "The Caesars" never finds
        # "Caesars": only the same name without its "The" is taken then
        same = [a for a in get_artists_from_db_session(artist_categories[0], search[4:], session=music_session)
                if any(name_key(n) == key and not _initials_or_word(name, n) for n in known_names(a))]
        return (same[0], True) if same else (None, False)
    if not existing_artists:
        return None, False

    # "Caesars" is "The Caesars" (similarity rates the pair too low)
    same = [a for a in existing_artists
            if any(name_key(n) == key and not _initials_or_word(name, n) for n in known_names(a))]
    if same:
        return same[0], True

    # Pre-filter: only check artists that are somewhat similar in length -
    # avoids expensive similarity calculations on obviously different names.

    name_length = len(name)
    filtered_candidates = [
        a for a in existing_artists
        if any(abs(len(n) - name_length) <= max(name_length * 0.5, 3) for n in known_names(a))  # Allow 50% length variance
    ]
    filtered_candidates = (filtered_candidates or existing_artists)[:50]  # Cap at 50 candidates

    for similar_artist in filtered_candidates:
        for known in known_names(similar_artist):
            if _similar_name(name, known) and _spelt_alike(name, known):
                return similar_artist, True

    return None, True


def _similar_name(name: str, known: str) -> bool:
    """Alike enough to ask whether they're one artist (artists_to_ask_about());
    a name with whole words more isn't."""
    return (similarity(name, known) > scaled_similarity_threshold(name, known, SPELLING_CHECK_THRESHOLD)
            and not extends_by_words(name, known))


def _spelt_alike(name: str, known: str) -> bool:
    """Whether a similar name (_similar_name()) is only spelt otherwise, to
    be taken without asking: each word a typo apart at most
    (title_spelling_variant()), the words cut otherwise by a sign
    ("The_miracle_aligner"), or one letter missing anywhere ("DJ TI¨STO",
    "Lady aga"). "Talk Talk" is no "Small Talk" (0.74), whose artist got
    its songs (2026-12-23)."""
    from rapidfuzz.distance import OSA

    a, b = (re.sub(r"[\W_]+", "", normalize(n)) for n in (name, known))
    # Another number is another name: "Yakuza 0 OST", "Męskie Granie Orkiestra 2021"
    if _initials_or_word(name, known) or re.sub(r"\D", "", a) != re.sub(r"\D", "", b):
        return False
    if title_spelling_variant(name, known) or and_word_key(name) == and_word_key(known):
        return True
    return a == b or (len(a) != len(b) and min(len(a), len(b)) >= _MISSING_LETTER_NAME_MIN_CHARS
                      and OSA.distance(a, b) == 1)


# How many letters a name must have for _spelt_alike() to take one missing
_MISSING_LETTER_NAME_MIN_CHARS = 7
# "M.I.A.", "R.E.M", "O.S.T.R."
_DOTTED_INITIALS_RE = re.compile(r"^(?:[^\W\d_]\.\s?)+[^\W\d_]\.?$")


def _initials_or_word(a: str | None, b: str | None) -> bool:
    """Whether one name is dotted initials and the other the same letters as
    a word: "M.I.A." is no "Mia", whose artist got her mixtape (2026-12-23),
    though name_key() drops the dots. Not "REM", in capitals: "R.E.M."."""
    a, b = (a or "").strip(), (b or "").strip()
    dotted = [bool(_DOTTED_INITIALS_RE.match(n)) for n in (a, b)]
    if dotted[0] == dotted[1] or name_key(a) != name_key(b):
        return False
    word = b if dotted[0] else a
    return word.isalpha() and not word.isupper()


def extends_by_words(a: str | None, b: str | None) -> bool:
    """Whether one name is the other with whole words more at its start or
    end (normalized, so full-width letters read as plain ones): "Zbigniew
    Stonoga" / "ｚｂｉｇｎｉｅｗ　ｓｔｏｎｏｇａ　ョ壱遺" (2026-12-02: a request was
    credited to that junk-named artist without a question)."""
    short, long = sorted((normalize(a or ""), normalize(b or "")), key=len)
    if not short or short == long or not (long.startswith(short + " ") or long.endswith(" " + short)):
        return False
    return bool(set(long.removeprefix(short).removesuffix(short).split()) - {"the"})  # "The Caesars" is "Caesars"


def _junk_extension(name: str, known: str) -> bool:
    """extends_by_words(), the words more being of another alphabet than the
    name's (Latin "zbigniew stonoga" + "ョ壱遺"): no other artist's name, a
    junk-named copy of this one."""
    if not extends_by_words(name, known):
        return False
    short, long = sorted((normalize(name), normalize(known)), key=len)
    extra = long.removeprefix(short).removesuffix(short)
    return fold_diacritics(short).isascii() != fold_diacritics(extra).isascii()


def artists_to_ask_about(name: str, session=None) -> list[Artist]:
    """The artists the local search finds for `name` whose name (or
    synonym) is it with words of another alphabet more (_junk_extension()),
    is only similar (_similar_name(): "Small Talk" for "Talk Talk") or is
    the same letters as a word ("Mia" for "M.I.A.", _initials_or_word()) -
    for the import to ask about, never to take silently. None of those: the
    ones a letter apart, which a search for the whole name can't find
    (_one_letter_apart())."""
    if not name or not normalize(name):
        return []
    music_session = session or open_and_set_global_database_sessions()[0]
    found = [artist for artist in get_artists_from_db_session(artist_categories[0], normalize(name),
                                                             session=music_session)[:50]
            if any(_junk_extension(name, known) or _similar_name(name, known) or _initials_or_word(name, known)
                   for known in (artist.name, *artist_synonyms(artist)) if known)]
    return found or [music_session.get(Artist, known.id) for known in ArtistPool.of(music_session).names()
                     if _one_letter_apart(name, known.name)]


def _one_letter_apart(a: str, b: str) -> bool:
    """Whether two names of _MISSING_LETTER_NAME_MIN_CHARS letters or more
    differ by one letter, accents aside ("Obongjayar" was made next to
    "Obogjayar", 2026-12-30) - not by a digit: "Tekken 2 OST" is no typo."""
    from rapidfuzz.distance import OSA

    a, b = (fold_diacritics(re.sub(r"[\W_]+", "", normalize(n))) for n in (a, b))
    return (min(len(a), len(b)) >= _MISSING_LETTER_NAME_MIN_CHARS and abs(len(a) - len(b)) <= 1
            and re.sub(r"\D", "", a) == re.sub(r"\D", "", b) and OSA.distance(a, b, score_cutoff=1) == 1)


def resolve_artist(metadata: dict, artist_cache: dict = None, pending_conflicts: list = None) -> tuple:
    """
    Resolve or create an artist entry with optimized lookup.

    Uses a cache to avoid redundant database queries and similarity calculations.
    Implements smart filtering to stop early once a good match is found.

    Args:
        metadata: Metadata dict with 'artist_name' and 'origin'
        artist_cache: Optional dict to cache lookups {normalized_name: artist_obj}
        pending_conflicts: list to queue ambiguous-artist conflicts onto instead
            of asking immediately (see resolve_song for the same pattern)

    Returns:
        (artist_obj, is_pending):
        - (artist, False): artist resolved (existing or newly created).
        - (None, True): an ambiguous MusicBrainz-corrected match was found.
          The conflict was appended to pending_conflicts and artist_cache
          remembers the pending state (_PENDING_ARTIST), so the caller should
          defer this file (and its song) until the batch is reviewed.
    """
    metadata = as_entry(metadata)
    if artist_cache is None:
        artist_cache = {}
    if pending_conflicts is None:
        pending_conflicts = []

    if metadata.artist_id == NEW_ARTIST:
        # One for all the batch's entries that say so
        key = ((metadata.artist or "").strip().casefold(), NEW_ARTIST)
        if key not in artist_cache:
            artist_cache[key] = _add_artist(metadata)
        return artist_cache[key], False
    if metadata.artist_id is not None:
        known = open_and_set_global_database_sessions()[0].get(Artist, metadata.artist_id)
        if known is not None:
            return known, False

    new_artist_name = metadata.artist
    new_artist_origin = metadata.origin
    # The cache key keeps accents: one batch (Fill incomplete albums) filled
    # "Génesis" and then "Genesis", and normalize()'s "genesis" gave the
    # British band's new songs to the Colombian one (2026-12-09)
    normalized_name = (new_artist_name or "").strip().casefold()

    # Check cache first - this is the fastest path for repeated artists
    if normalized_name in artist_cache:
        cached_value = artist_cache[normalized_name]
        if cached_value is _PENDING_ARTIST:
            slog(f"    [CACHE HIT] Artist resolution already deferred", priority=1)
            return None, True
        slog(f"    [CACHE HIT] Artist found in cache", priority=1)
        return cached_value, False

    # Several artists by this very name (in any alphabet): asked which after the batch
    same_name = same_name_artists(new_artist_name)
    if len(same_name) > 1:
        mlog(f"[Artist] \"{new_artist_name}\": {len(same_name)} artists go by it, asked later", trace.DETAIL)
        pending_conflicts.append({"metadata": metadata, "normalized_name": normalized_name,
                                  "candidate_artists": same_name, "same_name": True})
        artist_cache[normalized_name] = _PENDING_ARTIST
        return None, True

    # Optimization 1/2/3: exact match, then local fuzzy match against
    # length-similar candidates (see _match_artist_locally()).
    existing_artist, had_local_candidates = _match_artist_locally(new_artist_name)
    joined_synonym = existing_artist is not None and existing_artist is artist_of_joined_synonym(
        open_and_set_global_database_sessions()[0], new_artist_name)
    if joined_synonym:
        existing_artist = None  # a new joined artist: review_artist_splits() asks at the end
    # Found by a Latin form, a synonym or likeness, but its name is this one
    # with words more (2026-12-02), or none found but a similar one is there
    # (2026-12-23): asked after the batch, never taken silently
    to_ask = ([existing_artist] if existing_artist is not None and _junk_extension(new_artist_name, existing_artist.name)
              else artists_to_ask_about(new_artist_name)
              if existing_artist is None and not joined_synonym else [])
    if to_ask:
        show(f"Found artist {styled(to_ask[0].name, 'blue')} whose name is only similar to "
             f"{styled(new_artist_name, 'green')} - review deferred until the import finishes")
        pending_conflicts.append({"metadata": metadata, "normalized_name": normalized_name,
                                  "candidate_artists": to_ask})
        artist_cache[normalized_name] = _PENDING_ARTIST
        return None, True

    if existing_artist:
        mlog(f"[Artist] \"{new_artist_name}\" is {existing_artist.name!r} (id {existing_artist.id}), found locally",
             trace.DETAIL)
        show(f"Found existing artist match for {styled(existing_artist.name, 'blue')}")
    elif not had_local_candidates:
        # No local candidates at all - try spell check
        mlog(f"[Artist] \"{new_artist_name}\": no local candidate, spell check on MusicBrainz", trace.DETAIL)
        similar_artists = find_similar_artist(metadata)

        if similar_artists:
            show(f"Found similar artist {styled(similar_artists[0].name, 'blue')} but you were trying to add {styled(new_artist_name, 'green')} - review deferred until the import finishes")
            slog(f"    [DEFERRED] Similar artist conflict queued for later resolution", priority=1)
            pending_conflicts.append({
                "metadata": metadata,
                "normalized_name": normalized_name,
                "candidate_artists": similar_artists,
            })
            artist_cache[normalized_name] = _PENDING_ARTIST
            return None, True

    else:
        mlog(f"[Artist] \"{new_artist_name}\": local candidates, none similar enough - a new artist", trace.DETAIL)

    new_artist_obj = None
    if not existing_artist:
        new_artist_obj = Artist()
        new_artist_obj.name = musicbrainz_accents(metadata, "corrected_artist") or new_artist_name
        if new_artist_obj.name != new_artist_name:
            mlog(f"[Artist] \"{new_artist_name}\" added as MusicBrainz spells it, {new_artist_obj.name!r}", trace.DETAIL)
        if new_artist_origin:
            new_artist_obj.origin = new_artist_origin
        add_db_entry(new_artist_obj)
    else:
        new_artist_obj = existing_artist

    # Cache the result for future lookups in this import batch
    artist_cache[normalized_name] = new_artist_obj

    return new_artist_obj, False

def _pick_same_name_artist(metadata, candidates: list) -> Artist | None:
    """Which of the artists going by the entry's artist name it is, or a new
    one of that name (same_name_artists()); None when nobody answers - never
    picked unattended, the entry is left out."""
    from utils.ui.prompts import choose

    name = metadata.artist
    show(f"Several artists go by {styled(name, 'green')} ({_entry_label(metadata)}): "
         + ", ".join(f"{styled(a.name, 'blue')} (#{a.id})" for a in candidates))
    picked = choose(f'Which artist is "{name}"?',
                    [questionary.Choice(title=f"{a.name} (#{a.id})" + (f", {a.origin}" if a.origin else ""), value=a)
                     for a in candidates] + [questionary.Choice(title=f'A new artist "{name}"', value=NEW_ARTIST)],
                    back="Skip it")
    if picked is None:
        return None
    return _add_artist(metadata) if picked == NEW_ARTIST else picked


def _add_artist(metadata) -> Artist:
    """A new artist of the entry's artist name, saved."""
    artist = Artist(name=metadata.artist)
    if metadata.origin:
        artist.origin = metadata.origin
    add_db_entry(artist)
    open_and_set_global_database_sessions()[0].commit()
    return artist


def song_year(value) -> int | None:
    """An entry's year as a number; a tag's whole date ("2017-12-01") counts
    as its year. None when it holds neither."""
    try:
        return int(value)
    except (ValueError, TypeError):
        match = re.match(r"(\d{4})-", str(value))
        return int(match[1]) if match else None


def importable_album(album: str | None, artist_name: str) -> str | None:
    """`album` as a new song may store it: None for a blacklisted name (a tag's
    "FIFA 19 Soundtrack"), which Fill missing data -> Albums then looks up."""
    if album == SINGLES_ALBUM or not is_blacklisted_album(album, artist_name):
        return album
    print(f"Album name not accepted, left empty: {album}")
    return None


def create_song_entry(metadata: dict, artist_obj: Artist, session=None, title: str | None = None) -> Song:
    """Add the song `metadata` describes, by `artist_obj` (one with an id),
    to `session` (default: the global music session), titled `title` when
    given, else as the entry is. The caller commits."""
    metadata = as_entry(metadata)
    new_song_obj = Song()
    new_song_obj.artist_id = artist_obj.id
    new_song_obj.title = title or metadata.title
    new_song_obj.album = importable_album(metadata.album, artist_obj.name)
    # A tag's date with an album not accepted is that compilation's, not the
    # song's: "Električni orgazam - Igra rok en rol cela Jugoslavija" (1988)
    # came tagged "The ultimate collection CD1 (Croatia records)", 2009
    if not (metadata.album and new_song_obj.album is None):
        new_song_obj.year = song_year(metadata.year)
    new_song_obj.language = metadata.language
    # Only present for entries sourced from a YouTube playlist import - mp3
    # imports never carry this key, so this is a no-op (None) for them.
    new_song_obj.youtube_video_id = metadata.youtube_video_id
    # A song request from Spotify: the track page, read by Years
    new_song_obj.spotify_url = metadata.spotify_url
    # "Migration (Full Album)": a whole album, filed under "Migration" when
    # it came with no album. Length alone isn't enough (mixes, live sets) -
    # those are left to Manage database -> "Find full albums".
    if title_has_full_album_marker(new_song_obj.title):
        set_song_kind([new_song_obj], SONG_KIND_FULL_ALBUM)
    if metadata.project_whole:
        set_song_kind([new_song_obj], SONG_KIND_FULL_ALBUM, file_under_album=False)
    # A song request the owner added as a full album / mix ("Masayoshi
    # Takanaka mix", owner 2026-11-26), filed under its own title
    if metadata.full_album:
        set_song_kind([new_song_obj], SONG_KIND_FULL_ALBUM)
    add_db_entry(new_song_obj, session)
    # "Boję się (Live)": a version, titled without the marker, of the artist's
    # "Boję się" when there is one - kept apart from it when matching. Not a
    # mix's name: "... Mix" on a whole mix is its title, no remix
    from sqlalchemy.orm import object_session, selectinload
    from utils.database.versions import mark_new_song_version
    if not metadata.full_album:
        mark_new_song_version(object_session(new_song_obj), new_song_obj, metadata.duration_s)
    if metadata.project:
        from sqlalchemy.orm import object_session, selectinload
        from utils.database.projects import project_named, set_song_project
        set_song_project([new_song_obj], project_named(object_session(new_song_obj), metadata.project))
    if metadata.covered_artist:
        from sqlalchemy.orm import object_session, selectinload
        from utils.database.covers import mark_cover_of
        if normalize(metadata.covered_artist) != normalize(artist_obj.name):
            mark_cover_of(object_session(new_song_obj), new_song_obj, metadata.covered_artist)
    # A caller that split "Title ft. X" off its title (song requests) names X here
    if metadata.feat_artists:
        from sqlalchemy.orm import object_session, selectinload
        from utils.database.artist_splitting import split_joined_feat_names
        from utils.database.song_duplicates import credit_feat_artists
        # "ft. Madison Beer and Kim Petras": two guests, when they're known artists
        feats = split_joined_feat_names(object_session(new_song_obj), metadata.feat_artists)
        credit_feat_artists(object_session(new_song_obj), new_song_obj, feats)
    return new_song_obj

# Songs whose missing YouTube link the running import filled in - the
# summary's "updated" (reset by run_import_batch())
_LINKED_IN_BATCH: list = []


def _backfill_youtube_link(metadata: dict, existing_song: Song) -> None:
    """If this metadata entry came with a YouTube video id (a playlist
    import, a song request) and matched an existing song, save the video on
    it: as its link when it has none, else as an additional video, so Leina
    Radio recognises that upload as the song (a requested "Wonderful Life
    (Smith & Burrows)" video was found as the song and kept nowhere,
    2026-11-17). Not a video another song has or one found bad
    (plan_video_links()). A Spotify track page (a song request) is saved
    when the song has none. Rides along on the next commit of the song's
    session.
    """
    metadata = as_entry(metadata)
    if metadata.spotify_url and not existing_song.spotify_url:
        existing_song.spotify_url = metadata.spotify_url
    video_id = metadata.youtube_video_id
    if not video_id:
        return
    session = object_session(existing_song)
    plan = plan_video_links(session, [(existing_song.id, video_id, False)])
    main, added = apply_video_links(session, plan.links, ADDITIONAL_VIDEO_IMPORT)
    if main:
        _LINKED_IN_BATCH.append(existing_song)
        show(f"Linked existing song {styled(existing_song.title, 'blue')} to YouTube video {styled(video_id, 'green')}")
    elif added:
        show(f"Kept YouTube video {styled(video_id, 'green')} as another upload of {styled(existing_song.title, 'blue')}")

def _with_feats(artist_songs: list, feat_artists) -> list:
    """The songs crediting every one of `feat_artists` - as featured or main
    extra artists, or in their own title ("No Scrubs ft. Joanna Jones
    (Cover)"); [] without feat_artists. Looked at first, so an entry whose
    "ft. X" moved to its credits finds X's version, not the plain song."""
    if not feat_artists:
        return []
    from utils.database.song_artists import additional_artists
    wanted = {name_key(n) for n in feat_artists if n}
    found = []
    for song in artist_songs:
        names = {name_key(a.name) for a in additional_artists(song)} | {name_key(n) for n in feat_credits(song.title)}
        if wanted <= names:
            found.append(song)
    return found


def find_existing_song(title: str, artist_songs: list, duration_s: int | None = None,
                       feat_artists=None, project: str | None = None, cover: bool = False,
                       full_album: bool = False) -> Song | None:
    """The song among one artist's `artist_songs` that `title` already is:
    same normalized title (or the owner's Latin form of it: "Gruppa krovi"
    is "Группа крови"; or the stored title without its featured-artist
    credits), else the first whose title is it with a bracket or trailing
    junk more ("Song" vs "Song (Remastered)"), never one only containing it. A title of punctuation only (":/") has to be
    spelt the same. Shared by resolve_song() and the cover import
    (utils/discoveries/mp3_covers.py). Full albums only for an entry that
    looks like one (`duration_s` = its length, if known) - see
    song_kinds.songs_for_entry(), which also takes only the songs of the
    entry's `project`. With `feat_artists` (the entry's, moved out of its title)
    the songs crediting them are tried first (_with_feats()). `full_album`:
    the entry is a whole album whatever its title and length say (a song
    request answered as one)."""
    if credited := _with_feats(artist_songs, feat_artists):
        if (song := find_existing_song(title, credited, duration_s, project=project, cover=cover,
                                       full_album=full_album)) is not None:
            return song
    artist_songs = songs_for_entry(artist_songs, title, duration_s, project, cover, full_album)
    key = normalize(title)
    if not key:
        # Only punctuation (":/", "?!"): normalize() leaves nothing, and ""
        # is in every title - only the very same characters are this song
        raw = " ".join((title or "").split()).casefold()
        return next((s for s in artist_songs if " ".join(s.title.split()).casefold() == raw), None) if raw else None
    # A version is compared with its marker too: "Boję się (Live)" is the live "Boję się"
    exact = next((s for s in artist_songs if key in {normalize(s.title), normalize(title_with_version(s))}), None)
    if exact is None and key:
        exact = next((s for s in artist_songs
                      if key in {normalize(t) for t in (getattr(s, "title_latin", None), *other_titles(s)) if t}), None)
    if exact is None:
        # A stored title still holding a featured-artist credit is the entry
        # whose credit moved out of its title: "Song (feat. X) (Remix)" is the
        # entry "Song (Remix)" (feat X). Only that way round - an entry's own
        # "ft. X" tells a version apart ("No Scrubs ft. Joanna Jones" isn't
        # "No Scrubs"); feat_artists does that once it moved (_with_feats())
        exact = next((s for s in artist_songs if normalize(strip_feat_credits(s.title)) == key), None)
    if exact is None and _DROPPED_G.search(f"{title} " + " ".join(s.title or "" for s in artist_songs)):
        # "Singin' That Rock'n'roll" is "Singing that rock'n'roll" (2026-12-08:
        # asked, answered no, added twice)
        full_key = normalize(_with_g(title))
        exact = next((s for s in artist_songs if normalize(_with_g(s.title)) == full_key), None)
    if exact is None and title_has_full_album_marker(title):
        # "Migration (Full Album)" is the full album "Migration"
        album_key = normalize(strip_full_album_marker(title))
        exact = next((s for s in artist_songs if is_full_album(s) and normalize(s.title) == album_key), None)
    if exact is not None:
        return exact
    # The stored title with a bracket or trailing junk more ("Song" is "Song
    # (Remastered)"), never a title only containing it: "Drzewa" isn't
    # "Dlaczego drzewa nic nie mówią", nor "Love" "Lovely" (2026-11-12, a
    # folder playlist gave the first one the other's video)
    return next((s for s in artist_songs
                 if key in {_stored_core(t, drop_feat=False, drop_the=False) for t in (s.title, title_with_version(s))}),
                None)


# A word's "-ing" written "-in'" ("Singin'", "Rockin'")
_DROPPED_G = re.compile(r"(?<=\w)in['’`](?!\w)", re.IGNORECASE)


def _with_g(title: str) -> str:
    return _DROPPED_G.sub("ing", title or "")


# What separates an artist from the title inside a tag's title field
_TITLE_ARTIST_SEPARATOR = re.compile(r"\s+[-–—/]\s+")
_DASH_SEPARATOR = re.compile(r"\s+[-–—]\s+")
# "Title By Artist" in a title field or file name, split at the last " by "
_TITLE_BY_ARTIST = re.compile(r"^(.+)\s+by\s+(.+?)$", re.IGNORECASE)


# A release year left at the end of a file's title ("... [Full Length] 2006"),
# also with the Polish "r." for "rok" ("Taniec Eleny [Bandyta - soundtrack] 1997r")
_TRAILING_YEAR = re.compile(r"\s+" + YEAR + r"(?:\s*r\.?)?\s*$")


_LEADING_ARTICLE_RE = re.compile(r"^(?:the|an?) ")


def _title_core(title: str, drop_feat: bool = True, drop_the: bool = True, drop_year: bool = True) -> str:
    """A title without brackets, trailing junk ("Official Video", "HD"), a
    trailing "feat. X" (unless not `drop_feat`), a trailing year ("... 2006",
    "... 1997r"; "1979" alone stays), a leading track number ("T03: ") or a leading "The" /
    "A" / "An" (unless not `drop_the`; one alone stays: "The Cruel Angel's Thesis" is "A
    Cruel Angel's Thesis", 2026-12-22), normalized:
    "Pay Your Respect (Official Lyric Video)" -> "pay your respect". Words
    standing for "&" are dropped too, since normalize() drops the "&" itself.
    A stored title keeps its year (_stored_core()): a song is compared by
    _title_cores()."""
    title = remove_brackets(title or "")
    if drop_feat:
        title = strip_trailing_feat(title)
    title = strip_trailing_junk_suffix(title)
    if drop_year:
        title = _TRAILING_YEAR.sub("", title) or title
    core = normalize(strip_track_number_prefix(title))
    core = " ".join(w for w in core.split() if w not in TITLE_AMPERSAND_WORDS) or core
    return _LEADING_ARTICLE_RE.sub("", core) if drop_the else core


def _stored_core(title: str, drop_feat: bool = True, drop_the: bool = True) -> str:
    """_title_core() of a song's own title, a year at its end being part of
    it: New Order's "Blue Monday 1988" isn't "Blue Monday" (2026-12-26)."""
    return _title_core(title, drop_feat, drop_the, drop_year=False)


def _title_cores(title: str, drop_feat: bool = True, drop_the: bool = True) -> list[str]:
    """What _stored_core() of the song an entry's `title` names may be: with
    its year first ("Party Like It's 1999"), then without ("Skalinada 1986"
    is "Skalinada"); [] for a title with no core."""
    cores = _stored_core(title, drop_feat, drop_the), _title_core(title, drop_feat, drop_the)
    return [core for core in dict.fromkeys(cores) if core]


def find_song_loosely(title: str, artist_songs: list, duration_s: int | None = None,
                      feat_artists=None, project: str | None = None, cover: bool = False) -> Song | None:
    """find_existing_song(), else the song whose title is `title` without
    brackets, trailing junk or a track number on either side - first keeping
    a trailing "feat. X", then without it: "No Scrubs (Official Video)" is
    "No Scrubs", not the "No Scrubs ft. Joanna Jones (Cover)" beside it, but
    "Шкідлива звичка" still finds "Шкідлива звичка feat. YanGo". Only then
    without a leading "The": "The Time Is Running Out" finds "Time Is Running
    Out", but "The Man (Official Video)" is "The Man" when "Man" is beside it.
    With `feat_artists`, all that among the songs crediting them first.
    Last, the one song whose title differs only in its spaces ("Igra
    rokenrol cela Jugoslavija" is "Igra rok en rol cela Jugoslavija"), or
    that a title censored with "*" stands for ("Bułgarskie centrum hu***y" -
    "... Hujozy") - long titles only (_spaceless_or_censored()), then the
    one whose title differs in a dropped g ("Lovin'" / "Loving",
    _dropped_g_twin()), or is "A (B)" for an "A / B" (_slash_as_bracket())."""
    if credited := _with_feats(artist_songs, feat_artists):
        if (song := find_song_loosely(title, credited, duration_s, project=project, cover=cover)) is not None:
            return song
    song = find_existing_song(title, artist_songs, duration_s, project=project, cover=cover)
    artist_songs = songs_for_entry(artist_songs, title, duration_s, project, cover)
    for drop_the in (False, True):
        for drop_feat in (False, True):
            for core in _title_cores(title, drop_feat, drop_the) if song is None else ():
                song = song or next((s for s in artist_songs
                                     if core in (_stored_core(t, drop_feat, drop_the) for t in song_titles(s))), None)
    return (song or _spaceless_or_censored(title, artist_songs) or _dropped_g_twin(title, artist_songs)
            or _slash_as_bracket(title, artist_songs))


# "Lovin'" for "Loving": a word's "-ing" with its g dropped
_DROPPED_G_RE = re.compile(r"(?<=\w)in['’`](?!\w)", re.IGNORECASE)


def _with_ing(title: str) -> str:
    return _DROPPED_G_RE.sub("ing", title or "")


def _dropped_g_twin(title: str, artist_songs: list) -> Song | None:
    """The one song whose title is `title` with a "-in'" written "-ing" on
    either side: "Since I've Been Lovin' You" is Led Zeppelin's "Since I've
    Been Loving You" (a Leina Radio request would have added it again,
    2026-12-03). None for none or several."""
    keys = _title_cores(_with_ing(title), drop_feat=False, drop_the=False)
    found = [s for s in artist_songs
             if any(_stored_core(_with_ing(t), drop_feat=False, drop_the=False) in keys for t in song_titles(s))]
    return found[0] if len(found) == 1 else None


_SLASH_RE = re.compile(r"\s+/\s+")
# A Japanese title's subtitle - often its English title - follows a wave dash
# or a fullwidth tilde: "悲しみがとまらない 〜I CAN'T STOP THE LONELINESS"
_WAVE_DASH_RE = re.compile(r"\s*[〜～]\s*")
_TRAILING_BRACKET_RE = re.compile(r"^(.*\S)\s*[(\[]([^()\[\]]+)[)\]]\s*$")


def _slash_as_bracket(title: str, artist_songs: list) -> Song | None:
    """The one song titled "A (B)" for a `title` "A / B", B spelt about the
    same (FILE_TITLE_SIMILARITY_THRESHOLD): Dream Theater's "Losing Time /
    Grande Finale" is their "Losing Time (Grand Finale)" (a Leina Radio
    request, 2026-12-03). Only a stored bracket: "Penny Lane / Strawberry
    Fields Forever" is no "Penny Lane". None for none or several."""
    parts = _SLASH_RE.split(title or "")
    if len(parts) != 2:
        return None
    head, tail = (_title_core(p, drop_feat=False, drop_the=False) for p in parts)
    if not head or not tail:
        return None
    found = []
    for song in artist_songs:
        for stored in song_titles(song):
            m = _TRAILING_BRACKET_RE.match(stored or "")
            if (m and _stored_core(m[1], drop_feat=False, drop_the=False) == head
                    and similarity(normalize(m[2]), tail) >= FILE_TITLE_SIMILARITY_THRESHOLD):
                found.append(song)
                break
    return found[0] if len(found) == 1 else None


# A censored word: stars inside or at the end of a word ("hu***y", "k***a", "f**")
_CENSORED_RE = re.compile(r"(?<=\w)\*+|\*+(?=\w)")
_STARS = "qqcensoredqq"  # stands for a run of stars while the title is normalized
# ... or as a file's name keeps it, "*" not being allowed there ("J_BIĘ", "F__K")
_MASKED_RE = re.compile(r"(?<=[^\W_])[*_]+|[*_]+(?=[^\W_])")


def _spaceless_or_censored(title: str, artist_songs: list) -> Song | None:
    """The one song among one artist's `artist_songs` (songs_for_entry()
    already applied) whose title, cored, is `title`'s without any spaces
    (FILE_TITLE_SPACELESS_MIN_CHARS long at least: "Igra rokenrol cela
    Jugoslavija" / "Igra rok en rol ...", a CJK title's "〜" for a "/"), or
    that `title` censored with "*" inside a word stands for, each run of
    stars as one or more letters (FILE_TITLE_CENSORED_MIN_LETTERS letters
    besides: "Bułgarskie centrum hu***y" / "Bułgarskie Centrum Hujozy") -
    first the one censored at the same letters, however short, "_" being a
    file name's "*": "F**K PUTIN!" is "F__K PUTIN!", "J*BIĘ TO WSZYSTKO"
    "J_BIĘ ..." even with a "Jebię ..." beside it (2026-12-22).
    None for none or several - never across artists."""
    keys = [key for core in _title_cores(title, drop_feat=False, drop_the=False)
            if len(key := core.replace(" ", "")) >= FILE_TITLE_SPACELESS_MIN_CHARS]
    if keys:
        found = [s for s in artist_songs
                 if any(_stored_core(t, drop_feat=False, drop_the=False).replace(" ", "") in keys for t in song_titles(s))]
        if len(found) == 1:
            return found[0]
    if not _CENSORED_RE.search(title or ""):
        return None
    masked = normalize(_MASKED_RE.sub(_STARS, title))
    found = [s for s in artist_songs if any(normalize(_MASKED_RE.sub(_STARS, t)) == masked for t in song_titles(s))]
    if len(found) == 1:
        return found[0]
    patterns = []
    for form in (normalize, lambda t: _stored_core(t, drop_feat=False, drop_the=False)):
        text = form(_CENSORED_RE.sub(_STARS, title))
        if len(re.sub(r"\W", "", text.replace(_STARS, ""))) < FILE_TITLE_CENSORED_MIN_LETTERS:
            return None
        patterns.append((form, re.compile(re.escape(text).replace(_STARS, r"\w+"))))
    found = [s for s in artist_songs
             if any(pattern.fullmatch(form(t)) for t in song_titles(s) for form, pattern in patterns)]
    return found[0] if len(found) == 1 else None


def is_distinctive_title(title: str) -> bool:
    """Is the title, without brackets / junk / a track number, long enough
    to name one song by itself (NAMELESS_AUTO_ACCEPT_MIN_WORDS and _CHARS)?
    "Dragostea Din Tei (Numa Numa) (Medieval Cover)" -> "dragostea din tei"
    is; "Intro" isn't."""
    core = _title_core(title)
    return len(core.split()) >= NAMELESS_AUTO_ACCEPT_MIN_WORDS and len(core) >= NAMELESS_AUTO_ACCEPT_MIN_CHARS


def title_after_artists(title: str, artist: str) -> str | None:
    """The title part of a tag's title field that starts with the artists
    themselves - "Христина Соловій & YanGo — Шкідлива звичка" for artist
    "Христина Соловій" -> "Шкідлива звичка" - or None: the part before the
    first " - " / " – " / " — " / " / " must hold the artist's whole name."""
    parts = _TITLE_ARTIST_SEPARATOR.split(title or "", maxsplit=1)
    wanted = normalize(artist)
    if len(parts) < 2 or not wanted or not parts[1].strip():
        return None
    return parts[1].strip() if f" {wanted} " in f" {normalize(parts[0])} " else None


def dashed_title(title: str | None) -> tuple | None:
    """(the part before the first " - ", the part after the last one, whether
    what follows the first part is about the upload) of a title still
    holding a dash outside its brackets, else None. "Thriller - Wanna Be
    Startin' Somethin'" by Michael Jackson is the album and its song, so the
    last part is tried as the title first, the first part only before text
    about the upload: a word of UPLOAD_TAIL_WORDS ("- Official Video HD"), or
    a remark in small letters ("Jestes Lekiem Na Cale Zlo - a great Polish
    song"). Not a title naming a version ("Song - Live")."""
    title = title or ""
    plain = re.sub(r"[(\[{][^()\[\]{}]*[)\]}]", lambda bracket: "." * len(bracket[0]), title)
    dashes = [d for d in _DASH_SEPARATOR.finditer(plain) if title[:d.start()].strip() and title[d.end():].strip()]
    if not dashes or read_version(title) is not None:
        return None
    first, rest, last = title[:dashes[0].start()], title[dashes[0].end():], title[dashes[-1].end():]
    about_upload = (not UPLOAD_TAIL_WORDS.isdisjoint(normalize(rest).split())
                    or (first.strip()[0].isupper() and rest.strip()[0].islower()))
    return first.strip(), last.strip(), about_upload


def and_word_twins(session, name: str) -> list:
    """Artists whose name is `name` with another word for "and" ("&", "+",
    "and", "i", ... - normalizer.SAME_AS_AND) in the same place: "The Ball
    & Chain" for "The Ball And Chain", "Florence + the Machine" for
    "Florence and the Machine"; oldest first, none named `name` itself. A
    joined credit stays two artists: "A & B" finds "A and B", never "A"."""
    if not has_and_word(name):
        return []
    key = and_word_key(name)
    words = [w for w in key.split() if w != "and"]
    if not words:
        return []
    holds_word = like(max(words, key=len))
    return [session.get(Artist, a.id) for a in sorted(ArtistPool.of(session).names(), key=lambda a: a.id)
            if holds_word(a.name.lower()) and a.name.lower() != name.lower() and and_word_key(a.name) == key]


class LocalSongMatcher:
    """mp3/import metadata -> the Song already in the database, looked up
    locally only (no MusicBrainz, nothing created). Caches each artist's
    songs, for a whole folder at a time. Shared by the cover import and
    playlists from folders.

    Looser than the import's own "already exists?" check, because a wrong
    "yes" here only mislabels one entry rather than skipping a new song: the
    artist may be the main one of a joined "A ft. B" name, and titles are
    also compared without brackets or trailing junk on either side - the
    files still carry what the import or Clean names later removed
    from the database copy. When the artist lookup finds nothing (the shared
    artist search is substring-based, so a typo in the tag - "Liiquid
    Tension Experiment" - leaves it no candidates at all), the song is
    looked up by title instead, among songs whose artist resembles the
    tag's."""

    def __init__(self, session):
        self.session = session
        self._artists = {}
        self._twins = {}  # name -> and_word_twins()
        self._songs = {}
        self._by_title = None
        self._scoring = None       # [(song, title forms)] for best_guesses()
        self._artist_forms = {}    # song id -> normalized _artist_names()
        self._works = None  # soundtrack_albums.matching_works(), read at the first entry asking

    def _artist(self, name: str) -> Artist | None:
        if name not in self._artists:
            artist = find_matching_artist(name, self.session)
            proposal = None if artist else propose_artist_split(name)
            if proposal and proposal.main:
                artist = find_matching_artist(proposal.main[0], self.session)
            if artist is None and (bare := strip_track_number_prefix(name, glued=True)) != name:
                # A file's track number run into the artist, "06.coma": only
                # an artist named exactly the rest ("5. element" is a band)
                artist = find_matching_artist(bare, self.session)
                if artist is not None and normalize(bare) not in map(normalize, _names_of(artist, False)):
                    artist = None
            self._artists[name] = artist
        return self._artists[name]

    def artist(self, name: str) -> Artist | None:
        """The database artist a tag's artist name stands for, or None."""
        return self._artist(name)

    def match(self, metadata: dict) -> Song | None:
        """The exact match, else the similar one - taken without asking, so
        without the guesses by title alone: a similar title could pick
        "Part 2" for a "Part 1" file, a file with no artist any "Intro"."""
        metadata = as_entry(metadata)
        return self.match_exact(metadata) or self.match_similar(metadata, title_guesses=False)

    def match_exact(self, metadata: dict) -> Song | None:
        """The song by the tag's own artist (as the database knows it), or -
        the tag's artist being a film, game or anime - the song match_work()
        finds."""
        metadata = as_entry(metadata)
        name, title = metadata.artist, metadata.title
        if not name or not title:
            return None
        artist = self._artist(name)
        song = None
        # The artist found, then its twins spelling "&" otherwise: "The Ball
        # And Chain"'s song may be under a duplicate "The Ball & Chain" (2026-11-25)
        for each in ([artist, *self._and_word_twins(name, artist)] if artist is not None else []):
            songs, duration, feats = self._artist_songs(each), metadata.duration_s, metadata.feat_artists
            song = find_song_loosely(title, songs, duration, feats, metadata.project, metadata.is_cover)
            if song is None and (rest := title_after_artists(title, name)):
                song = find_song_loosely(rest, songs, duration, feats, metadata.project, metadata.is_cover)
            if song is None and (dashed := dashed_title(title)):
                # "<album> - <title>"
                song = find_song_loosely(dashed[1], songs, duration, feats, metadata.project, metadata.is_cover)
            if song is not None:
                break
        return song or self.match_work(metadata)

    def _and_word_twins(self, name: str, artist: Artist) -> list:
        if name not in self._twins:
            self._twins[name] = and_word_twins(self.session, name)
        return [a for a in self._twins[name] if a.id != artist.id]

    def match_work(self, metadata: dict) -> Song | None:
        """For an entry credited to a film, game or anime instead of who sings
        it ("Nana - Kuroi Namida", "Tekken 5 OST - ..."; a listed work, one of
        an "<work> OST" album or a name ending in "OST",
        soundtrack_albums.credited_work()): the one song
        of that title, by any artist, whose album or artists name the work as
        whole words - "Anna Tsuchiya Inspi' Nana (Black Stones)", not a longer
        listed one ("Persona 5 Strikers" for "Persona 5"). None for any
        other entry, or when no song or several do."""
        from utils.database.soundtrack_albums import credited_work, listed_works, longer_works, matching_works, names_work

        metadata = as_entry(metadata)
        name, title = metadata.artist, metadata.title
        if not name or not title:
            return None
        if self._works is None:
            self._works, self._listed_works = matching_works(self.session), listed_works(self.session)
        work = credited_work(name, self._works)
        if not work:
            return None
        spellings = {normalize(work), *(key for key, known in self._works.items() if known == work)} - {""}
        longer = longer_works(spellings, self._listed_works)
        found = [song for song in self._songs_by_title_core(title, metadata.duration_s, metadata.project,
                                                            metadata.is_cover)
                 if any(names_work(text, spellings, longer)
                        for text in (song.album, *_artist_names(song, split_parts=False)))]
        return found[0] if len(found) == 1 else None

    def without_project(self, metadata: dict) -> Song | None:
        """For an entry of a project: the same artist's song of that title
        that has no project, which songs_for_entry() keeps apart. May be
        another recording or this one not marked yet (nothing in its data
        says), so only for asking - see folder_playlist.match_track()."""
        metadata = as_entry(metadata)
        return self.match_exact(metadata.copy_with(project=None)) if metadata.project else None

    def _artist_songs(self, artist: Artist) -> list:
        if artist.id not in self._songs:
            self._songs[artist.id] = self.session.query(Song).filter(Song.artist_id == artist.id).all()
        return self._songs[artist.id]

    def match_confident(self, metadata: dict, min_artist_similarity: float) -> Song | None:
        """The one song with the file's title core whose artist's name (or
        Latin form, or a synonym) is at least `min_artist_similarity` like
        the tag artist the artist search didn't find - a misspelling sure
        enough to take without asking ("Liiquid tension experiment", 0.98).
        Short names need more, as everywhere (scaled_similarity_threshold()).
        Parts of joined names don't count: "College" is only suggested."""
        metadata = as_entry(metadata)
        name, title = metadata.artist, metadata.title
        if not name or not title or self._artist(name) is not None:
            return None
        found = [s for s in self._songs_by_title_core(title, metadata.duration_s, metadata.project, metadata.is_cover)
                 if any(similarity(name, known) >= scaled_similarity_threshold(name, known, min_artist_similarity)
                        for known in _artist_names(s, split_parts=False))]
        return found[0] if len(found) == 1 else None

    def match_similar(self, metadata: dict, title_guesses: bool = True) -> Song | None:
        """For a file match_exact() found nothing for: the song its tags name
        with artist and title swapped ("N.I.B." by "Black Sabbath" tagged as
        "Black Sabbath" by "N.I.B."), else - the artist found - the one
        song of theirs with a similar title ("Losing TimeGrande Finale"),
        else - no artist found - the one song with its title
        (brackets/junk ignored) by an artist whose name, Latin form or synonym
        resembles the tag's (or is it with initials: "K. Pronko"); for a file with no artist, the one song with
        its title by anyone, and for a file name split on a bare hyphen
        ("Svefn-g-englar" read as "Svefn" - "g-englar") the one song titled
        the whole name. None when there is none or more than one. A
        guess - the folder playlist asks the user about it."""
        metadata = as_entry(metadata)
        name, title = metadata.artist, metadata.title
        if not title:
            return None
        duration_s, project, cover = metadata.duration_s, metadata.project, metadata.is_cover
        if not name:
            found = self._songs_by_title_core(title, duration_s, project, cover) if title_guesses else []
            if len(found) > 1:
                # The brackets tell them apart: "Dragostea Din Tei (Numa Numa)
                # (Medieval Cover)" is the one titled exactly so, not O-Zone's
                whole = normalize(title)
                found = [s for s in found if whole in map(normalize, song_titles(s))]
            return found[0] if len(found) == 1 else None
        swapped = self.match_exact({"artist_name": title, "title": name, "duration_s": duration_s, "project": project,
                                    "covered_artist": metadata.covered_artist})
        if swapped is not None:
            return swapped
        artist = self._artist(name)
        if artist is not None:
            if not title_guesses:
                return None
            dashed = dashed_title(title)
            song = (self._similar_title(artist, title, duration_s, project, cover)
                    or dashed and self._similar_title(artist, dashed[1], duration_s, project, cover)
                    or self._title_prefix(artist, title, duration_s, project, cover))
        else:
            found = [s for s in self._songs_by_title_core(title, duration_s, project, cover)
                     if _artist_resembles(name, s)]
            song = found[0] if len(found) == 1 else None
        if song is None and title_guesses and (whole := metadata.unsplit_title or self.joined_title(metadata)):
            # A file name split on a bare hyphen, or an unknown artist that is
            # the start of the title: the whole name as the title
            song = self.match_similar({"title": whole, "duration_s": duration_s, "project": project,
                                       "covered_artist": metadata.covered_artist})
        return song

    def joined_title(self, metadata: dict) -> str | None:
        """The tag artist and title read as one title, "Svefn" - "g-englar"
        -> "Svefn-g-englar", when the database knows no artist of that
        name, or only one left without songs (the wrongly read song deleted,
        its artist not): a file once split on a bare hyphen whose name and
        tags were then rewritten that way (unsplit_title no longer sees the
        hyphen). Never auto-accepted (folder_playlist.match_track()): an
        unknown artist is more often just new."""
        metadata = as_entry(metadata)
        name, title = metadata.artist, metadata.title
        if not name or not title or metadata.unsplit_title:
            return None
        artist = self._artist(name)
        if artist is not None and self._artist_songs(artist):
            return None
        return f"{name}-{title}"

    def match_score(self, metadata: dict, song: Song, joined: bool = True, credits: bool = True) -> float:
        """0-1, how well the file's tags fit `song`: the title's similarity
        (whole and core, the better) and, when the file has an artist, the
        artist's (FILE_MATCH_SCORE_TITLE_WEIGHT : the rest) - read as tagged
        or with artist and title swapped, the better ("Ne Bucuram In Ciuda
        Lor" by "Carla's Dreams" tagged the other way round). Shown with every
        guess; best_guesses() ranks by it. Not `joined`: without the
        joined_title() reading. Not `credits`: without the "Title with
        Guests" one (_credited_score()) and the artists written as one name
        (_run_together_score())."""
        metadata = as_entry(metadata)
        forms = self._title_forms(song)
        score = max(self._score(*wanted, forms, song, 0.0) for wanted in self._readings(metadata, joined))
        if not credits:
            return score
        return max(score, self._credited_score(self._with_reading(metadata), forms, song, 0.0),
                   self._run_together_score(self._wanted(metadata), forms, song, 0.0))

    def best_guesses(self, metadata: dict, limit: int, min_score: float) -> list:
        """The `limit` songs scoring at least `min_score`, best first, as
        (song, score) - for a file nothing else found a song for. The title
        alone must reach `min_score` too, or a perfect artist would bring
        any of their songs over it ("Hymn to Virgil" for a Hozier file whose
        song isn't in the database)."""
        metadata = as_entry(metadata)
        readings = [w for w in self._readings(metadata) if w[0]]
        if not readings:
            return []
        if self._scoring is None:
            # Their artists too: _known_artists() asks for every song's, one query each otherwise
            self._scoring = [(song, self._title_forms(song)) for song in self.session.query(Song).options(
                selectinload(Song.artist), EAGER_ADDITIONAL_ARTISTS).all()]
        allowed = set(map(id, songs_for_entry([song for song, _ in self._scoring],
                                               metadata.title, metadata.duration_s, metadata.project,
                                               metadata.is_cover)))
        with_reading, as_tagged = self._with_reading(metadata), self._wanted(metadata)
        scored, best = [], []  # best: a heap of the `limit` highest scores
        floor, weight = min_score, FILE_MATCH_SCORE_TITLE_WEIGHT
        for song, forms in self._scoring:
            if id(song) not in allowed:
                continue
            score = max(self._credited_score(with_reading, forms, song, floor),
                        self._run_together_score(as_tagged, forms, song, floor),
                        *(self._score(*w, forms, song, floor) for w in readings))
            if score < min_score:
                continue
            scored.append((song, score))
            heappush(best, score)
            if len(best) > limit:
                heappop(best)
                # A title too far off to reach `best` even with the artist
                # right isn't compared in full
                floor = max(min_score, (best[0] - (1 - weight)) / weight - 1e-9)
        scored.sort(key=lambda pair: (-pair[1], pair[0].id))
        return scored[:limit]

    def _readings(self, metadata: dict, joined: bool = True) -> list:
        """The tags as written, and with artist and title swapped when both
        are there, and a file name split on a bare hyphen read whole as the
        title ("Svefn-g-englar"), or else (`joined`) an unknown artist read
        with the title as one (joined_title()), and a title "X by Y" read as
        title X by artist Y when the database knows an artist Y (by_artist()),
        and a surely joined artist ("A feat. B") read as each of its main
        artists - only a sure one: the auto-accept trusts these scores, and
        "Earth, Wind & Fire" isn't "Earth"."""
        metadata = as_entry(metadata)
        readings = [self._wanted(metadata)]
        if metadata.artist and metadata.title:
            readings.append(self._wanted({"title": metadata.artist, "artist_name": metadata.title}))
            split = propose_artist_split(metadata.artist)
            if split and split.confident:
                readings += [self._wanted({"title": metadata.title, "artist_name": main}) for main in split.main]
        if by := self.by_artist(metadata.title):
            readings.append(self._wanted({"title": by[0], "artist_name": by[1]}))
        if whole := metadata.unsplit_title or (joined and self.joined_title(metadata)):
            readings.append(self._wanted({"title": whole}))
        return readings

    def by_artist(self, title: str | None) -> tuple | None:
        """A title "BASEBALL FURIES CHASE By Barry de Vorzon" as (title,
        artist) - split at the last " by " - when the database knows an
        artist of that name, else None: "Stand By Me" isn't "Stand" by "Me"."""
        found = _TITLE_BY_ARTIST.match((title or "").strip())
        if not found:
            return None
        name, artist = found.group(1).strip(), found.group(2).strip()
        return (name, artist) if name and self._artist(artist) is not None else None

    @staticmethod
    def _wanted(metadata: dict) -> tuple:
        metadata = as_entry(metadata)
        title = metadata.title or ""
        forms = [f for f in {normalize(title), *_title_cores(title)} if f]
        return forms, normalize(metadata.artist or "")

    @staticmethod
    def _title_forms(song: Song) -> list:
        return list({f for t in song_titles(song) for f in (normalize(t), _stored_core(t)) if f})

    def _with_reading(self, metadata: dict) -> tuple | None:
        """(the _wanted() of "Water with Mahalia & Swindle" read as "Water",
        the guests' names), or None."""
        metadata = as_entry(metadata)
        reading = with_credits(metadata.title)
        if reading is None:
            return None
        title, guests = reading
        return self._wanted({"title": title, "artist_name": metadata.artist}), [normalize(g) for g in guests]

    def _credited_score(self, reading: tuple | None, song_forms: list, song: Song, floor: float) -> float:
        """The score of `reading` (_with_reading()), only for a song crediting
        every guest it names; a guess to confirm, never auto-accepted
        (folder_playlist.match_track())."""
        if reading is None:
            return 0.0
        wanted, guests = reading
        score = self._score(*wanted, song_forms, song, floor)
        if score < floor or not score:
            return 0.0
        known = {normalize(name) for name in _artist_names(song)}
        return score if all(guest in known for guest in guests) else 0.0

    def _run_together_score(self, wanted: tuple, song_forms: list, song: Song, floor: float) -> float:
        """The score of a tag artist that is several of the song's artists
        written as one name with nothing between them ("Fisz Emade Tworzywo"
        for Fisz, Emade and Tworzywo Sztuczne), which no single one of them
        resembles; else 0. A guess to confirm, never auto-accepted
        (folder_playlist.match_track()): "Pearl Jam" reads the same way."""
        title_forms, artist = wanted
        words = set(artist.split())
        if len(words) < 2:
            return 0.0
        title = self._score(title_forms, "", song_forms, song, floor)
        if title < floor or not title:
            return 0.0
        names = [set(name.split()) for name in self._known_artists(song)]
        if any(words <= name for name in names) or not all(any(w in name for name in names) for w in words):
            return 0.0
        return FILE_MATCH_SCORE_TITLE_WEIGHT * title + 1 - FILE_MATCH_SCORE_TITLE_WEIGHT

    def names_main_artists(self, metadata: dict, song: Song) -> bool:
        """Is the tag artist every one of the song's main artists (two or
        more) by whole name, synonym or Latin form, one after another with
        nothing between ("Fisz Emade Tworzywo": Fisz, Emade, and Tworzywo,
        a synonym of Tworzywo Sztuczne)? The one run-together reading
        (_run_together_score()) safe to auto-accept: "Pearl Jam" would need
        a song of an artist "Pearl" with one called "Jam"."""
        words = normalize(as_entry(metadata).artist or "").split()
        main = {artist.id: {normalize(n) for n in _names_of(artist, split_parts=False)} - {""}
                for artist in song_main_artists(song) if artist is not None}
        if len(main) < 2 or not words:
            return False
        # reached[i]: the sets of artists whose names make up words[:i]
        reached = [set() for _ in range(len(words) + 1)]
        reached[0].add(frozenset())
        for start in range(len(words)):
            for end in range(start + 1, len(words) + 1):
                piece = " ".join(words[start:end])
                for artist_id, names in main.items():
                    if piece in names:
                        reached[end] |= {found | {artist_id} for found in reached[start]}
        return frozenset(main) in reached[-1]

    def _known_artists(self, song: Song) -> list:
        if song.id not in self._artist_forms:
            self._artist_forms[song.id] = list({normalize(n) for n in _artist_names(song)} - {""})
        return self._artist_forms[song.id]

    def _score(self, title_forms: list, artist: str, song_forms: list, song: Song, floor: float) -> float:
        if not title_forms:
            return 0.0
        weight = FILE_MATCH_SCORE_TITLE_WEIGHT if artist else 1.0
        title = max((similarity_at_least(a, b, floor) for a in title_forms for b in song_forms), default=0.0)
        if not artist:
            return title
        if title < floor:
            return 0.0
        artist_score = max((similarity_at_least(artist, known, 0.0) for known in self._known_artists(song)), default=0.0)
        return weight * title + (1 - weight) * artist_score

    def title_candidates(self, metadata: dict, limit: int) -> list:
        """For a file with no artist: the songs (any artist) with its title
        core when there are 2 to `limit` of them - match_similar() takes
        a single one - by artist; else []."""
        metadata = as_entry(metadata)
        if metadata.artist or not metadata.title:
            return []
        found = self._songs_by_title_core(metadata.title, metadata.duration_s, metadata.project, metadata.is_cover)
        if not 2 <= len(found) <= limit:
            return []
        return sorted(found, key=lambda s: ((s.artist.name or "").lower(), s.id))

    def _songs_by_title_core(self, title: str, duration_s: int | None = None, project: str | None = None,
                             cover: bool = False) -> list:
        """Every song, any artist, whose title core is `title`'s (full
        albums only for an entry that looks like one)."""
        if self._by_title is None:
            self._by_title = {}
            for song in self.session.query(Song).all():
                for song_core in {c for c in map(_stored_core, song_titles(song)) if c}:
                    self._by_title.setdefault(song_core, []).append(song)
        found = next((self._by_title[core] for core in _title_cores(title) if core in self._by_title), [])
        return songs_for_entry(found, title, duration_s, project, cover)

    def _similar_title(self, artist: Artist, title: str, duration_s: int | None = None,
                       project: str | None = None, cover: bool = False) -> Song | None:
        """The one song of `artist` whose whole title, bracket text
        included, or its part after a wave dash ("悲しみがとまらない 〜I CAN'T
        STOP THE LONELINESS": a Japanese title's English one) is at least
        FILE_TITLE_SIMILARITY_THRESHOLD similar to `title`."""
        wanted = normalize(title)
        found = [
            song for song in songs_for_entry(self._artist_songs(artist), title, duration_s, project, cover)
            if any(similarity(wanted, known) >= scaled_similarity_threshold(wanted, known, FILE_TITLE_SIMILARITY_THRESHOLD)
                   for stored in song_titles(song)
                   for known in {normalize(stored), *map(normalize, _WAVE_DASH_RE.split(stored)[1:2])} - {""})
        ]
        return found[0] if len(found) == 1 else None

    def _title_prefix(self, artist: Artist, title: str, duration_s: int | None = None,
                      project: str | None = None, cover: bool = False) -> Song | None:
        """The song of `artist` whose title (core) the file's title starts
        with, as whole words - junk the cleanup lists don't know trailing it
        ("Tubthumping  Officiel official Soundtrack World Cup 98"). The
        longest such title wins ("Song 2" over "Song"); None on a tie, or
        when the title starts with an album of the artist's holding another
        song and what follows its dash is neither about the upload nor such
        an album (dashed_title(); Leina Radio's _afterAlbumName() is the same)."""
        if (dashed := dashed_title(title)) and not dashed[2]:
            albums = {normalize(s.album) for s in self._artist_songs(artist)
                      if s.album and normalize(s.album) != normalize(s.title or "")}
            if normalize(dashed[0]) in albums and normalize(dashed[1]) not in albums:
                return None
        wanted = _title_core(title)
        found = []
        for song in songs_for_entry(self._artist_songs(artist), title, duration_s, project, cover):
            cores = [c for c in map(_stored_core, song_titles(song))
                     if len(c) >= FILE_TITLE_PREFIX_MIN_LENGTH and wanted.startswith(c + " ")]
            if cores:
                found.append((max(map(len, cores)), song))
        if not found:
            return None
        longest = max(length for length, _ in found)
        best = [song for length, song in found if length == longest]
        return best[0] if len(best) == 1 else None


def _artist_names(song: Song, split_parts: bool = True):
    """The song's artists' names, Latin forms, synonyms and - with
    `split_parts` - the parts of joined names not split yet ("College" of
    "College & Electric Youth")."""
    for artist in song_all_artists(song):
        yield from _names_of(artist, split_parts)


def _names_of(artist: Artist, split_parts: bool = True):
    """One artist's part of _artist_names()."""
    split = propose_artist_split(artist.name) if split_parts else None
    parts = [*split.main, *split.feat] if split else []
    yield from filter(None, (artist.name, *artist_synonyms(artist), *parts))


def _artist_resembles(name: str, song: Song) -> bool:
    """Does `name` resemble one of _artist_names(song), or is it one with the
    first names cut to initials ("K. Pronko" / "Krystyna Prońko")?"""
    return any(similarity(name, known) > scaled_similarity_threshold(name, known, SPELLING_CHECK_THRESHOLD)
               or _initials_of(name, known) for known in _artist_names(song))


def _initials_of(name: str, known: str) -> bool:
    """Is `name` `known` with every word but the surname cut to its initial?"""
    words, known_words = normalize(name).split(), normalize(known).split()
    return (len(words) == len(known_words) >= 2 and len(words[-1]) >= 3 and words[-1] == known_words[-1]
            and all(len(w) == 1 and k.startswith(w) for w, k in zip(words[:-1], known_words[:-1])))



def find_songs_by_title(session, title: str, limit: int = 15) -> list:
    """Songs of any artist whose title is `title`, for a file that gave no
    usable artist: same title without brackets/junk first, then titles
    containing it or contained in it (at least 4 characters, so "Ja" doesn't
    match half the library). Read-only."""
    cores = _title_cores(title)
    if not cores:
        return []
    exact, partial = [], []
    for song in session.query(Song).all():
        candidates = [c for c in map(_stored_core, song_titles(song)) if c]
        if any(core in candidates for core in cores):
            exact.append(song)
        elif any(min(len(c), len(core)) >= 4 and (core in c or c in core) for c in candidates for core in cores):
            partial.append(song)
    by_label = lambda s: (s.artist.name.lower(), s.title.lower())
    return (sorted(exact, key=by_label) + sorted(partial, key=by_label))[:limit]


def resolve_song(metadata: dict, artist_obj: Artist, pending_conflicts: list, entries: dict | None = None) -> tuple:
    """
    Resolve a song entry for the given artist.

    Returns (song, is_pending):
    - (song, False): song was created (or already existed - song is None then).
    - (None, True): a similar song was found. The conflict was appended to
      pending_conflicts instead of asking right away, so the caller should
      skip it for now and resolve it later, once the whole batch is done.

    `entries` (song id -> SongEntry) gets the song the entry became, created
    or already there (_remember()).
    """
    metadata = as_entry(metadata)
    existing_artists_songs = get_songs_from_db_session(artist_categories[2], artist_obj.id)

    ex_son = find_existing_song(metadata.title, existing_artists_songs, metadata.duration_s, metadata.feat_artists,
                                metadata.project, metadata.is_cover, bool(metadata.full_album))
    if ex_son is not None:
        if (why := another_recording(metadata, ex_son)) is not None:
            _ask_later(pending_conflicts, metadata, artist_obj, ex_son, why)
            return None, True
        _found_existing_song(metadata, ex_son, entries)
        return None, False

    twin, sure = version_twin(metadata, existing_artists_songs)
    if twin is not None and sure:
        mlog(f"[Song] \"{metadata.title}\" is #{twin.id} {title_with_version(twin)!r}: the only song of that title "
             f"is that version, and the entry's own text names it", trace.DETAIL)
        _found_existing_song(metadata, twin, entries)
        return None, False

    slog("Couldn't find the song, trying spellchecking")
    # A version of the very title when nothing else is: asked, never added unasked
    similar_song = twin or find_similar_song(metadata, artist_obj)

    if similar_song:
        show(f"Found similar song {styled(similar_song.title, 'blue')} by {styled(similar_song.artist.name, 'cyan')} but you were trying to add {styled(metadata.title, 'green')} by {styled(artist_obj.name, 'cyan')} - review deferred until the import finishes")
        _ask_later(pending_conflicts, metadata, artist_obj, similar_song)
        return None, True

    new_song_obj = _create_new_song(metadata, artist_obj)
    _remember(entries, new_song_obj, metadata)
    return new_song_obj, False


def another_recording(metadata, song: Song) -> str | None:
    """Why an entry of `song`'s very title may be another recording, so it's
    asked about; None when nothing says so. Its length is far from every
    known one of the song (lengths_far_apart(): "Wake Up" of 2022, 334 s, gave
    its video to the 185 s one of 2016, 2026-12-30), or it was typed to be
    added (SongEntry.typed) with another video than the song's."""
    from utils.database.files_index import song_file_lengths
    from utils.database.video_durations import lengths_far_apart, nearest_length

    if is_full_album(song):
        return None
    if metadata.duration_s:
        near = nearest_length(object_session(song), song, metadata.duration_s, song_file_lengths(song.id))
        if lengths_far_apart(near, metadata.duration_s):
            return f"it lasts {near} s, this one {metadata.duration_s} s"
    if metadata.typed and metadata.youtube_video_id and song.youtube_video_id not in (None, metadata.youtube_video_id):
        return f"it has the video {song.youtube_video_id} already"
    return None


def _ask_later(pending_conflicts: list, metadata, artist_obj: Artist, song: Song, why: str | None = None) -> None:
    """Queue "is it this song?" for _settle_song_conflicts(); `why`:
    another_recording()'s."""
    slog("    [DEFERRED] Similar song conflict queued for later resolution", priority=1)
    pending_conflicts.append({"metadata": metadata, "artist_obj": artist_obj, "existing_song": song, "why": why})


def version_twin(metadata, artist_songs: list) -> tuple[Song | None, bool]:
    """(song, sure) for an entry whose title names no version, when the
    artist has no plain song of that title but a version of it (or more):
    "The Musical Ghost - Die House" when only #864 "Die House (Electro Swing
    Remix)" is there - songs_for_entry() leaves versions out for a plain
    title, so a song request answered with the stored artist and title added
    a duplicate without a question (2026-12-11: Die House, "Kiedy byłem
    małym chłopcem (Miód W Uszach edit)", "Volim te (Live)"). `sure` when
    the entry's own text (the video's / file's title as it came) names that
    version's kind ("svadbas - volim te live AV") - it's that song; else the
    caller asks (import_existing_song). (None, False) for a version entry,
    a cover, a full album, or no such version."""
    from utils.common.version_names import names_version_kind, read_version
    from utils.common.project_names import is_project_of
    from utils.database.song_kinds import is_cover
    title = metadata.title
    key = normalize(strip_feat_credits(title or ""))
    if (not key or metadata.full_album or metadata.is_cover or read_version(title) is not None
            or title_has_full_album_marker(title)):
        return None, False
    versions = [s for s in artist_songs
                if getattr(s, "version_kind", None) and is_project_of(s, metadata.project)
                and not is_cover(s) and not is_full_album(s)
                and normalize(strip_feat_credits(s.title)) == key]
    if not versions:
        return None, False
    raw = " ".join(t for t in (metadata.raw_text, metadata.originals.get("title")) if t)
    named = [s for s in versions if names_version_kind(raw, s.version_kind)]
    if len(named) > 1:
        # Several of that kind: the one whose label the text names too
        labelled = [s for s in named if s.version_label and normalize(s.version_label) in normalize(raw)]
        named = labelled if len(labelled) == 1 else named
    if len(named) == 1:
        return named[0], True
    return (named or versions)[0], False


def _create_new_song(metadata, artist_obj: Artist) -> Song:
    """create_song_entry() for an entry that is a new song, its title with
    MusicBrainz's accents when only they differ (musicbrainz_accents())."""
    title = musicbrainz_accents(metadata, "corrected_title")
    if not title:
        return create_song_entry(metadata, artist_obj)
    mlog(f"[Song] \"{metadata.title}\" added as MusicBrainz spells it, {title!r}", trace.DETAIL)
    return create_song_entry(metadata, artist_obj, title=title)


def _found_existing_song(metadata, song: Song, entries: dict | None) -> None:
    """The entry is `song`, already in the database: its link filled in when
    the song has none, its guests credited, remembered (_remember())."""
    print("Yes, there is a song like this already. Skipping")
    slog(f"    [SONG EXISTS] Exact match found", priority=1)
    _backfill_youtube_link(metadata, song)
    if normalize(strip_feat_credits(song.title)) == normalize(metadata.title):
        # Its very title: the entry's guests are its guests (not a "(Live)" one's)
        _credit_found_song(song, metadata)
    _remember(entries, song, metadata)


def find_song_of_main_artist(metadata: dict) -> Song | None:
    """The song an entry whose artist is "A feat. B" already is among A's
    songs, B read as one of its featured artists - when no artist is named
    "A feat. B" and A is in the database by that very name; the entry's
    feat_artists get B then (its song credits them). None otherwise, and the
    import goes on as before (a new joined artist, split in
    review_artist_splits() at the end). Without it "Pokahontaz feat. Bob One -
    Czarne lustra" was added as a new artist's song next to Pokahontaz's own
    #3742 and only split afterwards: a duplicate (2026-11-22). Looked up
    before the artist is resolved or created."""
    metadata = as_entry(metadata)
    name = metadata.artist
    if (known := artist_of_joined_synonym(open_and_set_global_database_sessions()[0], name)) is not None:
        # resolve_artist() makes the credit a new artist: a song the synonym's artist has is no new one
        return find_existing_song(metadata.title, get_songs_from_db_session(artist_categories[2], known.id),
                                  metadata.duration_s, metadata.feat_artists, metadata.project, metadata.is_cover,
                                  bool(metadata.full_album))
    proposal = propose_artist_split(name) if name else None
    # Only a "feat." credit (proposal.feat): "A & B" may be one band's name
    if not proposal or not proposal.feat or len(proposal.main) != 1:
        return None
    if _match_artist_locally(name)[0] is not None:
        return None
    main = find_matching_artist(proposal.main[0])
    if main is None or name_key(proposal.main[0]) not in {name_key(n) for n in _names_of(main, False)}:
        return None
    feats = list(metadata.feat_artists or [])
    feats += [n for n in proposal.feat if name_key(n) not in {name_key(f) for f in feats}]
    song = find_existing_song(metadata.title, get_songs_from_db_session(artist_categories[2], main.id),
                              metadata.duration_s, feats, metadata.project, metadata.is_cover,
                              bool(metadata.full_album))
    if song is not None:
        metadata.feat_artists = feats
    return song


def _credit_found_song(song: Song, metadata) -> None:
    """Credit the entry's featured artists (moved out of its title) to `song`,
    a song the import found already there, when it lacks them; caller commits."""
    if metadata.feat_artists:
        from sqlalchemy.orm import object_session, selectinload
        from utils.database.song_duplicates import credit_feat_artists
        credit_feat_artists(object_session(song), song, metadata.feat_artists)


def _remember(entries: dict | None, song: Song, metadata) -> None:
    """Pair `song` with the entry it came from in `entries` (song id ->
    SongEntry; the first entry of a song stays) and in the entry's `song_id`."""
    if song is None or song.id is None:
        return
    metadata.song_id = song.id
    if entries is not None:
        entries.setdefault(song.id, metadata)


class ImportResult(list):
    """What run_import_batch() returns: the songs it added, sorted by artist
    and title - a list, as it always was - plus `entries`: song id -> the
    SongEntry it was read from, for every song the import added or found
    already there, so a step run right after (filling in years, ...) can use
    what reading it found, and `skipped`: (_entry_label(), why) of the entries
    left out. Only in memory, never stored."""

    def __init__(self, songs=(), entries: dict | None = None, skipped=()):
        super().__init__(songs)
        self.entries = dict(entries or {})
        self.skipped = list(skipped)

    def why_skipped(self, entry) -> str | None:
        return dict(self.skipped).get(_entry_label(entry))

    def entry_for(self, song: Song):
        """The SongEntry `song` came from in this import, or None."""
        return self.entries.get(song.id)


def _entry_label(metadata: dict) -> str:
    metadata = as_entry(metadata)
    return metadata.label or f"{metadata.artist} - {metadata.title}"


def _settle_song_conflicts(pending_conflicts: list, session, entries: dict | None = None) -> tuple[list, list]:
    """Ask about each new entry that found a similar song (resolve_song()):
    use that song, or add the entry as a new one. An entry this review has
    added already - the same song twice in one import - is never added a
    second time. Each answer is committed in `session` as it's given.
    Returns (the songs added, [(entry label, why skipped)]); `entries` gets
    each entry's song, as in resolve_song()."""
    added, skipped = [], []
    for conflict in pending_conflicts:
        metadata = as_entry(conflict["metadata"])
        artist_obj = conflict["artist_obj"]
        existing_song = conflict["existing_song"]
        added_now = find_existing_song(metadata.title, [s for s in added if s.artist_id == artist_obj.id],
                                       metadata.duration_s, project=metadata.project, cover=metadata.is_cover,
                                       full_album=bool(metadata.full_album))
        if added_now is not None:
            show(f"{styled(metadata.title, 'green')} by {styled(artist_obj.name, 'cyan')} was added a moment ago "
                  "from this import - not added twice")
            skipped.append((_entry_label(metadata), "Added already in this import"))
            _backfill_youtube_link(metadata, added_now)
            _credit_found_song(added_now, metadata)
            _remember(entries, added_now, metadata)
            session.commit()
            continue
        shown, why = title_with_version(existing_song), conflict.get("why")
        show(f"Found similar song {styled(shown, 'blue')} by {styled(existing_song.artist.name, 'cyan')} but you were trying to add {styled(metadata.title, 'green')} by {styled(artist_obj.name, 'cyan')}")
        if why:
            print(f"It may be another recording: {why}")
        if ask_yes_no("Do you wish to use the song already in the database?", rule="import_existing_song",
                      about=f"{artist_obj.name} - {metadata.title}: the song already in the database, "
                            f"#{getattr(existing_song, 'id', '?')} {existing_song.artist.name} - {shown}"
                            + (f"; {why}" if why else ""),
                      # The song as shown, its version marker too: a remix of the
                      # title is no "same when normalized" song for a rule to take
                      facts={"title_similarity": round(similarity(title_with_version(existing_song),
                                                                  metadata.title), 3),
                             "same_when_normalized": normalize(title_with_version(existing_song))
                                                     == normalize(metadata.title),
                             "same_artist": existing_song.artist_id == artist_obj.id,
                             "maybe_another_recording": bool(why)}, hold="maybe_another_recording"):
            skipped.append((_entry_label(metadata), "Song already exists"))
            _backfill_youtube_link(metadata, existing_song)
            _credit_found_song(existing_song, metadata)  # the owner said it's this song
            _remember(entries, existing_song, metadata)
        else:
            added.append(_create_new_song(metadata, artist_obj))
            _remember(entries, added[-1], metadata)
        session.commit()
        print()
    return added, skipped


class _ImportBatch:
    """One run of run_import_batch(): what it has added, skipped and left to
    ask about at the end, stage by stage in the order run_import_batch()
    calls them."""

    def __init__(self, session, skipped):
        self.session = session
        self.added = []
        self.entries = {}  # song id -> the SongEntry it came from, added or matched (ImportResult.entries)
        self.skipped = list(skipped or [])  # (label, reason)
        self.artist_conflicts = []
        self.song_conflicts = []
        self.deferred = []  # entries waiting for an artist conflict's answer
        self.artist_cache = {}
        self.timings = {}  # label -> seconds: total, artist, song
        # Only artists created by this batch are offered for splitting at the
        # end ("A feat. B" arriving as one new artist): one that already
        # existed was matched as-is, so its name is a known artist
        self.last_known_artist_id = session.query(func.max(Artist.id)).scalar() or 0

    def process(self, metadata_list: list, what: str) -> None:
        with trace.phase(f"Import {len(metadata_list)} {what}"):
            for idx, metadata in enumerate(metadata_list, 1):
                self._process(metadata, idx, len(metadata_list))
                self.session.commit()

    def _process(self, metadata: dict, idx: int, total: int) -> None:
        metadata = as_entry(metadata)
        calls_before = trace.snapshot()
        linked_before = len(_LINKED_IN_BATCH)
        entry_start = time.time()
        label = _entry_label(metadata)
        mlog(f"\n[{idx}/{total}] Processing: {label}")
        outcome = self._add_entry(metadata, label)
        if len(_LINKED_IN_BATCH) > linked_before:
            outcome += ", YouTube link filled in"
        # One line per entry (verbosity 1): what it became and what it cost
        mlog(f"[Entry {idx}/{total}] \"{label}\" -> \"{metadata.artist}\" - \"{metadata.title}\": "
             f"{outcome} - {time.time() - entry_start:.2f}s, {trace.describe(calls_before)}", trace.TRACE)

    def _add_entry(self, metadata, label: str) -> str:
        """Find or create the entry's artist and song; returns what it became, for the log."""
        entry_start = time.time()

        if not metadata.artist or not metadata.title:
            self.skipped.append((label, "Missing artist or title"))
            return "skipped, no artist or title"

        print(f"{metadata.project}: " * bool(metadata.project) + f"{metadata.artist} - {metadata.title}")

        main_song = find_song_of_main_artist(metadata)
        if main_song is not None and (why := another_recording(metadata, main_song)) is not None:
            _ask_later(self.song_conflicts, metadata, main_song.artist, main_song, why)
            return f"song deferred (may be another recording than id {main_song.id}, asked later)"
        if main_song is not None:
            _found_existing_song(metadata, main_song, self.entries)
            self.skipped.append((label, "Song already exists"))
            self.timings[label] = {'total': time.time() - entry_start, 'artist': 0.0, 'song': 0.0}
            return f"song exists, id {main_song.id} by its main artist (featuring {', '.join(metadata.feat_artists or ['nobody'])})"

        artist_start = time.time()
        new_artist_obj, artist_is_pending = resolve_artist(metadata, self.artist_cache, self.artist_conflicts)
        artist_time = time.time() - artist_start
        mlog(f"  └─ Artist resolution: {artist_time:.3f}s")

        if artist_is_pending:
            mlog(f"  └─ Artist resolution deferred: similar artist needs review")
            self.deferred.append(metadata)
            self.timings[label] = {'total': time.time() - entry_start, 'artist': artist_time, 'song': 0.0}
            print("##########")
            print()
            return f"artist deferred (similar artist, asked later), artist {artist_time:.2f}s"
        artist_outcome = (f"new artist id {new_artist_obj.id}" if new_artist_obj.id > self.last_known_artist_id
                          else f"artist id {new_artist_obj.id}")

        song_start = time.time()
        new_song_obj, is_pending = resolve_song(metadata, new_artist_obj, self.song_conflicts, self.entries)
        song_time = time.time() - song_start
        mlog(f"  └─ Song resolution: {song_time:.3f}s")

        if is_pending:
            mlog(f"  └─ Song resolution deferred: similar song needs review")
            similar = self.song_conflicts[-1]["existing_song"]
            song_outcome = f"song deferred (similar to id {similar.id} {similar.title!r}, asked later)"
        elif new_song_obj:
            self.added.append(new_song_obj)
            song_outcome = f"new song id {new_song_obj.id}"
        else:
            self.skipped.append((label, "Song already exists"))
            song_outcome = "song exists"

        self.timings[label] = {'total': time.time() - entry_start, 'artist': artist_time, 'song': song_time}
        mlog(f"  ⏱️  TOTAL for this entry: {self.timings[label]['total']:.3f}s")

        print("##########")
        print()
        return f"{artist_outcome}, {song_outcome} (artist {artist_time:.2f}s, song {song_time:.2f}s)"

    def review_artists(self) -> None:
        """Ask about the similar artists queued on the way. Each name comes up
        once, even when several entries share it (resolve_artist()'s
        _PENDING_ARTIST), and its answer goes into artist_cache for them all."""
        if self.artist_conflicts:
            review_header(f"REVIEW: {len(self.artist_conflicts)} artist(s) found a similar match in the database")
        for conflict in self.artist_conflicts:
            conflict_metadata = as_entry(conflict["metadata"])
            normalized_name = conflict["normalized_name"]
            new_artist_name = conflict_metadata.artist

            if conflict.get("same_name"):
                resolved_artist = _pick_same_name_artist(conflict_metadata, conflict["candidate_artists"])
                if resolved_artist is not None:
                    self.artist_cache[normalized_name] = resolved_artist
                print()
                continue  # unanswered: its entries are left out below

            resolved_artist = None
            for candidate in conflict["candidate_artists"]:
                show(f"Found similar artist {styled(candidate.name, 'blue')} but you were trying to add {styled(new_artist_name, 'green')}")
                confirmation = ask_yes_no(
                    "Do you wish to use the artist already in the database?", rule="import_existing_artist",
                    about=f"{new_artist_name}: the artist already in the database, #{getattr(candidate, 'id', '?')} {candidate.name}",
                    facts={"name_similarity": round(similarity(candidate.name, new_artist_name or ""), 3),
                           "same_when_normalized": normalize(candidate.name) == normalize(new_artist_name)})
                if confirmation:
                    resolved_artist = candidate
                    print("Found existing artist")
                    break

            if resolved_artist is None:
                resolved_artist = _add_artist(conflict_metadata)

            # Unblocks every entry that shared this artist name (they all hit
            # the artist_cache fast path in resolve_artist from here on).
            self.artist_cache[normalized_name] = resolved_artist
            print()

    def add_deferred(self) -> None:
        """The entries that waited for an artist: it's in artist_cache now. A
        similar song is queued for review_songs()."""
        for metadata in self.deferred:
            artist, _ = resolve_artist(metadata, self.artist_cache, self.artist_conflicts)
            if artist is None:
                self.skipped.append((_entry_label(metadata), f"Several artists go by \"{as_entry(metadata).artist}\", none picked"))
                continue
            song, is_pending = resolve_song(metadata, artist, self.song_conflicts, self.entries)
            self.session.commit()
            if song and not is_pending:
                self.added.append(song)
            elif not is_pending:
                self.skipped.append((_entry_label(metadata), "Song already exists"))

    def review_songs(self) -> None:
        """Ask about the similar songs queued by process() and add_deferred()."""
        if self.song_conflicts:
            review_header(f"REVIEW: {len(self.song_conflicts)} song(s) found a similar match in the database")
            added, skipped = _settle_song_conflicts(self.song_conflicts, self.session, self.entries)
            self.added += added
            self.skipped += skipped

    def split_new_artists(self) -> None:
        new_artists = self.session.query(Artist).filter(Artist.id > self.last_known_artist_id).all()
        if new_artists:
            with trace.phase(f"Split joined names of {len(new_artists)} new artist(s)"):
                review_artist_splits(new_artists)

    def print_summary(self) -> None:
        review_header("PERFORMANCE SUMMARY")
        if self.timings:
            total_time_all = sum(t['total'] for t in self.timings.values())
            avg_time = total_time_all / len(self.timings)
            max_time = max(t['total'] for t in self.timings.values())

            print(f"Total time for all entries: {total_time_all:.3f}s")
            print(f"Average time per entry: {avg_time:.3f}s")
            print(f"Slowest entry: {max_time:.3f}s\n")

            print("Per-entry breakdown:")
            for label, times in sorted(self.timings.items(), key=lambda x: x[1]['total'], reverse=True):
                print(f"  {label}")
                print(f"    ├─ Artist:   {times['artist']:.3f}s")
                print(f"    ├─ Song:     {times['song']:.3f}s")
                print(f"    └─ TOTAL:    {times['total']:.3f}s")

        # OPTIMIZATION: Show cache statistics
        if _SPELL_CHECK_CACHE:
            print(f"\n💾 Spell Check Cache Statistics:")
            print(f"   Total cached entries: {len(_SPELL_CHECK_CACHE)}")
            cache_keys = list(_SPELL_CHECK_CACHE.keys())
            print(f"   Cache entries: {cache_keys[:5]}")
            if len(cache_keys) > 5:
                print(f"   ... and {len(cache_keys) - 5} more")

        print()
        print(MBStats.format_summary())
        print("=" * REVIEW_WIDTH)
        print(f"Skipped {len(self.skipped)} songs:")
        for label, reason in self.skipped:
            print(f"{label} (reason - {reason})")
        print("\n##########\n\n")
        print(f"\nDone! Added {len(self.added)}, updated {len(_LINKED_IN_BATCH)} (a YouTube link filled in).")


def run_import_batch(metadata_list: list, pre_skipped: list = None, late_entries=None) -> "ImportResult":
    """Resolve/create DB entries for a batch of already-extracted metadata
    dicts, shared by every import source (mp3 tags, YouTube playlists, ...).

    Each metadata dict needs at least 'artist_name' and 'title'; 'album',
    'year', 'language', 'origin' and 'youtube_video_id' are optional. An
    optional '_label' is used for logging/skip messages instead of
    "<artist> - <title>" (handy when the source has a more natural label,
    like an mp3 filename).

    `pre_skipped` lets a caller fold skips it already made before calling
    this (e.g. an mp3 file with no usable artist/title at all) into the
    final skipped-songs summary, as a list of (label, reason) tuples.

    Ambiguous-artist and similar-song matches aren't resolved during the
    loop - they're queued and asked about in one batch after every entry has
    been processed, so the import doesn't keep stopping for input.

    `late_entries` is an optional callable for a caller that has its own
    questions to ask about some entries (e.g. the YouTube importer's
    artist/title swap review): it's called once the slow main loop is done,
    so the user isn't kept waiting for the batch to start, and returns
    (extra_metadata_list, extra_skipped) - processed exactly like
    `metadata_list` / `pre_skipped`, before any of the reviews below.

    The import owns its commits (the functions it calls don't commit): the
    global music session is committed after every entry and every answer,
    so a run stopped half-way keeps what it added.

    Returns an ImportResult: the added songs, plus the entry each added or
    found song came from.
    """
    music_session, _ = open_and_set_global_database_sessions()
    batch = _ImportBatch(music_session, pre_skipped)
    MBStats.reset()  # the summary at the end is of this run only
    _LINKED_IN_BATCH.clear()

    batch.process(metadata_list, "entry(ies)")
    if late_entries:
        held_back, extra_skipped = late_entries()
        batch.skipped += extra_skipped or []
        batch.process(held_back or [], "held-back entry(ies)")

    # The reviews below wait for answers: their phases include that time
    reviews = trace.start_phase("Reviews after the import (includes waiting for answers)")
    batch.review_artists()
    batch.add_deferred()
    batch.review_songs()
    batch.split_new_artists()
    from utils.database.versions import link_new_versions
    link_new_versions(music_session, batch.added)
    if batch.added:
        from utils.database.recording_tracklists import link_missing_tracks
        link_missing_tracks(music_session)
    music_session.commit()
    # A new song whose album title another artist already uses was left
    # without an album row (utils/database/albums.py) - settle those now
    with trace.phase("Albums shared with other artists"):
        offer_album_resolution(batch.added)
    reviews.end()
    mlog(f"[Import] done: {len(batch.added)} added, {len(_LINKED_IN_BATCH)} linked to a video, "
         f"{len(batch.skipped)} skipped; {MBStats.format_summary()}".replace("\n", " |"), trace.TRACE)
    spellcheck_cache.save()
    batch.print_summary()
    return ImportResult(sorted(batch.added, key=lambda song: (song.artist.name, song.title)), batch.entries,
                        batch.skipped)
