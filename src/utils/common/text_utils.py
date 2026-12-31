import re
from utils.common.debug import mlog, slog
from difflib import SequenceMatcher
from settings import settings
import pyperclip
import base64
import sys
from utils.common.normalizer import normalize
from utils.common.title_patterns import BRACKETED, FEAT_GAP, FEAT_WORD
from utils.common import spellcheck_cache
from utils.common.musicbrainz_client import mb_get, MBStats
from utils.common.soundtrack_names import soundtrack_work
from config.constants import (
    COMPILATION_ARTIST_NAMES,
    MUSICBRAINZ_API_BASE_URL,
    MUSICBRAINZ_API_LIMIT,
    MUSICBRAINZ_SPELLCHECK_USE_FALLBACK,
    SOUNDTRACK_ARTIST_MARKERS,
    SINGLES_MARKER,
    SPELLING_CHECK_THRESHOLD,
)


def load_blacklist(config_dir):
    blacklist_path = config_dir / "blacklist.txt"
    exact = set()
    substrings = set()
    current_section = None

    with open(blacklist_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line == "[exact]":
                current_section = "exact"
            elif line == "[substring]":
                current_section = "substring"
            elif current_section == "exact":
                exact.add(line.lower())
            elif current_section == "substring":
                substrings.add(line.lower())

    return exact, substrings

ALBUM_TITLE_BLACKLIST, ALBUM_TITLE_BLACKLIST_SUBSTRINGS = load_blacklist(settings.config_dir)

# A span of years names a retrospective, not an album a song came out on:
# "Najbolje pesme 1980-1988", "Zvuk osamdesetih 1980-1989" (YouTube Music's
# album of Denis & Denis - "Soba 23", 1984). Every such stored title is one
# ("Pelmel 1993–2007", "Miłość jest cudowna (1975-2015)"; checked 2026-11-19)
_YEAR_SPAN_RE = re.compile(r"(?<!\d)((?:19|20)\d\d)\s*[-–—]\s*((?:19|20)\d\d)(?!\d)")


def _names_a_span_of_years(title: str) -> bool:
    return any(int(start) < int(end) for start, end in _YEAR_SPAN_RE.findall(title))


def copy_to_clipboard(message: str):
    try:
        pyperclip.copy(message)
        return True
    except pyperclip.PyperclipException as e:
        if _copy_via_osc52(message):
            return True
        print(f"Clipboard unavailable: {e}")
        return False


def _copy_via_osc52(message: str) -> bool:
    """Fallback for headless/SSH sessions: ask the terminal emulator itself
    to set the clipboard via the OSC 52 escape sequence. This reaches the
    clipboard of the machine running the terminal (e.g. over `ssh -t`)
    without needing xclip/xsel/wl-clipboard or a display on the remote host.
    """
    if not sys.stdout.isatty():
        return False
    encoded = base64.b64encode(message.encode("utf-8")).decode("ascii")
    sys.stdout.write(f"\x1b]52;c;{encoded}\x07")
    sys.stdout.flush()
    return True


def normalize_text(s: str) -> str:
    """Compatibility wrapper that uses the centralized normalizer."""
    return normalize(s)


# Where a guest credit or a second artist starts. Words only as whole words:
# "feat" inside "Feather" or "Defeated" cut the title to nothing
_TRUNCATE_AT_RE = re.compile(
    r"(?<!\w)(?:feat\b|ft\.|"
    # Polish guest credit, e.g. "Pochodnia - gościnnie Kasia Sienkiewicz"
    r"gościnnie\b|goscinnie\b)"
    # Not a piece's part: "Alone, Pt. II" cut to "Alone" got the first part's album (2026-12-26)
    r"|&| и |(?<!part)(?<!pt\.) i |, (?!.*\b(?:pt|part)\b\.? *(?:\d|[ivx]+\b))",
    re.IGNORECASE,
)


def truncate_at_word(text: str) -> str:
    """`text` up to the first guest credit / joining word ("feat", "ft.",
    "&", " i ", ", " ...), or all of it when that would leave nothing."""
    match = _TRUNCATE_AT_RE.search(text)
    # Drop the separator left dangling before the credit ("Pochodnia - gościnnie X" -> "Pochodnia")
    truncated = text[:match.start()].rstrip(" -–—") if match else ""
    return truncated if truncated.strip() else text.rstrip()


def unbracketed(name: str) -> str:
    """`name` up to its first bracket, or all of it when it starts with one:
    "(You Gotta) Fight For Your Right (To Party)" was searched for with an
    empty title (2026-12-25)."""
    return name.split("(")[0].strip() or name.strip()


def make_fuzzy(text: str) -> str:
    """Split on spaces AND Japanese middle dot, append ~ to each token."""
    # Replace middle dot variants with space before splitting
    text = re.sub(r'[・･•·]', ' ', text)
    tokens = text.split()
    return " ".join(t + "~" for t in tokens if t)


def _takes_mb_artist(artist_sim: float, title_sim: float, threshold: float) -> bool:
    """Is MusicBrainz's artist a correction of ours? Only on a recording of
    this song: "Gnarls Barkley - Crazy" found "Charles Barkley Is Crazy" by
    Gnarls Oakley, a similar name of a different artist."""
    return artist_sim >= threshold and title_sim >= threshold


def _cached_for_input(cached: dict, artist: str, title: str, threshold: float) -> dict:
    """A cached check_spelling() result for this spelling of the input. The
    cache key ignores case, so the entry may come from "Abba" when "ABBA" is
    asked: a field that didn't take MusicBrainz's spelling (nothing found, or
    too unlike it) is this input, not the earlier spelling, or the caller
    would see a "correction" to it. Older entries may hold an artist taken
    from a recording of another title, so the artist rule is applied again."""
    result = dict(cached)
    if not (cached.get("found") and _takes_mb_artist(cached.get("artist_similarity", 0),
                                                     cached.get("title_similarity", 0), threshold)):
        result["corrected_artist"] = artist
    if not (cached.get("found") and cached.get("title_similarity", 0) >= threshold):
        result["corrected_title"] = title
    result["input_artist"], result["input_title"] = artist, title
    result["corrected"] = result["corrected_artist"] != artist or result["corrected_title"] != title
    return result


def _changed_unasked(cached: dict) -> bool:
    """Whether a cached answer changes the title and is from before
    2026-12-31, when the first recording found was taken though another had
    the very title asked ("Cycki, Kebab, Amarena" became a concert's "...
    Amareną"): asked once more."""
    return bool(cached.get("found")) and not cached.get("exact_title_first") and (
        (cached.get("corrected_title") or "").casefold() != (cached.get("input_title") or "").casefold())


MUSICBRAINZ_UNREACHABLE = "MusicBrainz couldn't be reached"


def spelling_lookup_failed(result: dict | None) -> bool:
    """Did this check_spelling() answer come from MusicBrainz not answering
    (found None), rather than from a search that found nothing? Such an
    answer corrects nothing and is cached nowhere."""
    return bool(result) and result.get("found") is None


def check_spelling(artist: str, title: str, threshold: float = 0.8) -> dict:
    """
    Queries MusicBrainz to verify/correct spelling.
    Includes fallback logic, normalization, and extensive logging.

    "found" is True (a recording), False (MusicBrainz answered, nothing -
    cached like a hit) or None when MusicBrainz couldn't be reached
    (spelling_lookup_failed(); "error" says so, the input comes back
    uncorrected and nothing is cached, so the next call asks again).
    """
    from utils.common.normalizer import normalize as central_normalize

    cached = spellcheck_cache.get(artist, title)
    if cached is not None and not _changed_unasked(cached):
        MBStats.cache_hits += 1
        result = _cached_for_input(cached, artist, title, threshold)
        mlog(f"[Spell check] cache hit: '{artist}' - '{title}' -> {_spellcheck_outcome(result)}", 1)
        return result
    MBStats.cache_misses += 1
    mlog(f"[Spell check] cache miss, asking MusicBrainz: '{artist}' - '{title}'", 1)

    def normalized_similarity(a, b):
        # Use centralized normalization for consistent comparison
        a_norm = central_normalize(a)
        b_norm = central_normalize(b)
        sim_score = similarity(a_norm, b_norm)
        slog(f"[SIMILARITY] '{a}' ({a_norm}) vs '{b}' ({b_norm}) = {sim_score:.2f}")
        return sim_score

    slog(f"[SPELLCHECK START] Artist: '{artist}' | Title: '{title}'")
    slog(f"  Input (normalized): Artist: '{central_normalize(artist)}' | Title: '{central_normalize(title)}'")
    
    fuzzy_title = make_fuzzy(title)
    fuzzy_artist = make_fuzzy(artist)
    slog(f"[FUZZY] Artist: '{fuzzy_artist}' | Title: '{fuzzy_title}'")


    primary_query = f'recording:{fuzzy_title} AND artist:{fuzzy_artist}'
    fallback_query = f'{artist} {title}'

    def perform_search(q, **tries):
        """Run a single MusicBrainz recording search. Rate limiting, timeout and
        429/503 retry/backoff are handled centrally by mb_get(). None when
        MusicBrainz didn't answer (every attempt failed, or not JSON)."""
        params = {"query": q, "limit": MUSICBRAINZ_API_LIMIT, "fmt": "json"}
        slog(f"Attempting MB Query: {q}")
        resp = mb_get(MUSICBRAINZ_API_BASE_URL, params, **tries)
        if resp is None:
            return None
        try:
            return resp.json().get("recordings", [])
        except ValueError:
            slog("MB response was not valid JSON")
            return None

    # The precise fielded query is the expensive one and, when MusicBrainz is
    # under load, the first to be dropped. A timeout falls straight through
    # to the cheaper keyword query rather than burning two on it; a quick 503
    # is tried again like any other.
    recordings = perform_search(primary_query, network_tries=1)
    failed = recordings is None
    slog(f"Primary results count: {len(recordings or [])}")

    if not recordings and MUSICBRAINZ_SPELLCHECK_USE_FALLBACK:
        slog("No results for primary query. Trying fallback keyword search...")
        recordings = perform_search(fallback_query)
        failed = failed or recordings is None
        slog(f"Fallback results count: {len(recordings or [])}")

    def artist_of(recording) -> str:
        try:
            return recording["artist-credit"][0]["artist"]["name"]
        except (KeyError, IndexError):
            return ""

    # One of the very title typed before the first: nothing to correct then
    best = next((r for r in recordings or [] if r.get("title", "").strip().casefold() == title.strip().casefold()
                 and normalized_similarity(artist, artist_of(r)) >= threshold), recordings[0] if recordings else {})
    mb_title, mb_artist = best.get("title", ""), artist_of(best)
    title_sim = normalized_similarity(title, mb_title)
    artist_sim = normalized_similarity(artist, mb_artist)

    # Nothing found while a query went unanswered (503s, a timeout) isn't
    # "no such recording": not cached, or a busy evening's 503s would stay
    # "not on MusicBrainz" for good (2026-11-25: AURORA's "Forgotten Love",
    # 130 such entries). Nor is another song the keyword query found: Oliver
    # Mandić's "Neverne bebe" for "Neverne bebe - Da Bog da lažem"
    if failed and min(title_sim, artist_sim) < threshold:
        unknown = {
            "input_artist": artist,
            "input_title": title,
            "corrected_artist": artist,
            "corrected_title": title,
            "corrected": False,
            "found": None,
            "error": MUSICBRAINZ_UNREACHABLE,
        }
        mlog(f"[Spell check] '{artist}' - '{title}' -> {_spellcheck_outcome(unknown)}", 1)
        return unknown

    if not recordings:
        slog("No recordings found.")
        not_found = {
            "input_artist": artist,
            "input_title": title,
            "corrected_artist": artist,
            "corrected_title": title,
            "corrected": False,
            "found": False,
        }
        spellcheck_cache.put(artist, title, not_found)
        mlog(f"[Spell check] '{artist}' - '{title}' -> {_spellcheck_outcome(not_found)}", 1)
        return not_found

    mb_score = int(best.get("score", 0))
    slog(f"[MB RESULT] Score: {mb_score}")
    slog(f"  Title: input='{title}' ({central_normalize(title)}) vs MB='{mb_title}' ({central_normalize(mb_title)})")
    slog(f"  Artist: input='{artist}' ({central_normalize(artist)}) vs MB='{mb_artist}' ({central_normalize(mb_artist)})")

    final_artist = mb_artist if _takes_mb_artist(artist_sim, title_sim, threshold) else artist
    final_title = mb_title if title_sim >= threshold else title
    
    is_corrected = (final_artist != artist) or (final_title != title)

    result = {
        "input_artist": artist,
        "input_title": title,
        "input_artist_norm": central_normalize(artist),
        "input_title_norm": central_normalize(title),
        "corrected_artist": final_artist,
        "corrected_title": final_title,
        "corrected_artist_norm": central_normalize(final_artist),
        "corrected_title_norm": central_normalize(final_title),
        "corrected": is_corrected,
        "mb_score": mb_score,
        # The best recording as MusicBrainz names it, even when too unlike
        # the input to correct it (the song request review reads a swap or
        # a split off it); missing in answers cached before 2026-11-26
        "mb_artist": mb_artist,
        "mb_title": mb_title,
        "title_similarity": round(title_sim, 2),
        "artist_similarity": round(artist_sim, 2),
        "exact_title_first": True,  # _changed_unasked()
        "found": True,
    }
    
    slog(f"[SPELLCHECK END] Corrected: {is_corrected} | Artist sim: {artist_sim:.2f} | Title sim: {title_sim:.2f}")
    spellcheck_cache.put(artist, title, result)
    mlog(f"[Spell check] '{artist}' - '{title}' -> {_spellcheck_outcome(result)}", 1)
    return result


def _spellcheck_outcome(result: dict) -> str:
    """check_spelling()'s answer in a few words, for the debug log."""
    if spelling_lookup_failed(result):
        return "MusicBrainz couldn't be reached (not cached)"
    if not result.get("found"):
        return "not on MusicBrainz"
    return (f"'{result.get('corrected_artist')}' - '{result.get('corrected_title')}' "
            f"(score {result.get('mb_score')}, {'corrected' if result.get('corrected') else 'unchanged'})")


def is_various_artists_compilation(album: str, album_artist: str | None) -> bool:
    """Is this album a compilation of many artists, so not a song's real album
    ("Golden Hits of Bulgarian Pop Music")? A soundtrack is credited to
    "Various Artists" too and stays."""
    return normalize(album_artist or "") in COMPILATION_ARTIST_NAMES and not soundtrack_work(album)


def is_blacklisted_album(title: str, artist: str | None = None) -> bool:
    """Is `title` a placeholder or a compilation rather than an album
    (blacklist.txt, or a span of years)?

    With `artist`, a title the database already has as that artist's album
    passes anyway: the user entered or kept it, so it's a real album of
    theirs ("Abradab" - "Czerwony album", though "album" is blacklisted).
    Only for the same artist - see albums.artist_has_album()."""
    slog(title)
    if not title:
        return False
    lowered = title.lower().strip()
    blacklisted = lowered in ALBUM_TITLE_BLACKLIST or _names_a_span_of_years(lowered) or any(
        re.search(r'\b' + re.escape(sub) + r'\b', lowered) for sub in ALBUM_TITLE_BLACKLIST_SUBSTRINGS)
    if blacklisted and artist:
        # Imported here: the database layer imports text_utils
        from utils.database.albums import artist_has_album
        return not artist_has_album(artist, title)
    return blacklisted


# An album title saying it collects songs ("Pure Country Classics: The #1
# Hits", "Number Ones", "The Reader's Digest Favourites From The Classics",
# "40 Piosenek Danuty Rinn")
_COMPILATION_TITLE_RE = re.compile(
    r"\b(?:greatest hits|biggest hits|best of|the best|no\.?\s?1 hits|number ones|hits collection|the hits|classics|"
    r"collection|essential|anthology|definitive|gold|hit-?giganten|reader['‘’]?s digest|favou?rites|masterpieces|"
    r"songbook|promo only|\d+ (?:piosenek|hits))\b|#\s?1 hits\b", re.IGNORECASE)


def looks_like_compilation(title: str | None) -> bool:
    """Does the album title read like a compilation's? Only a hint: "Mellow
    Gold" and "The Beacon Street Collection" are albums, so it never refuses
    an album on its own, unlike is_blacklisted_album()."""
    return bool(_COMPILATION_TITLE_RE.search(title or ""))


# A release's disambiguation or title saying it is a later edition of an album
_LATER_EDITION_RE = re.compile(r"\b(?:remaster(?:ed)?|re-?issue[ds]?|anniversary|expanded|deluxe|edition)\b",
                               re.IGNORECASE)
# What an edition adds to the album's title: "Thriller 25 - Super Deluxe
# Edition", "Album (Deluxe)", "Album: 30th Anniversary Edition"
_EDITION_PART_RE = re.compile(r"\s*(?:[-–—:(\[]\s*)?[^-–—:(\[]*\b(?:edition|deluxe|remaster(?:ed)?|anniversary|"
                              r"expanded|re-?issue)\b.*$", re.IGNORECASE)
# ... and the anniversary's number left after the album's title ("Thriller 25", "Bad 25")
_ANNIVERSARY_NUMBER_RE = re.compile(r"\s+\d{1,2}$")


def names_a_later_edition(text: str | None) -> bool:
    return bool(_LATER_EDITION_RE.search(text or ""))


# An edition's part standing apart at the end of a title: a bracket, after a
# dash or a colon, or an ordinal anniversary
_EDITION_WORD = r"(?:edition|deluxe|remaster(?:ed)?|anniversary|expanded|re-?issue[ds]?)"
_EDITION_SUFFIX_RE = re.compile(
    rf"\s*(?:[(\[][^()\[\]]*\b{_EDITION_WORD}\b[^()\[\]]*[)\]]"
    rf"|(?:\s[-–—]|:)\s[^-–—:()\[\]]*\b{_EDITION_WORD}(?:\s+(?:edition|version|\d{{4}}))?"
    rf"|\s\d+(?:st|nd|rd|th)\s+anniversary(?:\s+(?:deluxe\s+|special\s+)?edition)?)\s*$", re.IGNORECASE)


def without_edition(title: str) -> str:
    """An album's title without the part that only names a later edition:
    "90125 (Deluxe Version)" -> "90125", "Falco 3 25th Anniversary Edition" ->
    "Falco 3". A title that is nothing else ("Deluxe EP", "Remastered") stays."""
    return _EDITION_SUFFIX_RE.sub("", title).strip() or title


def edition_base_titles(title: str) -> list[str]:
    """The album titles a later edition's title may stand for, itself first:
    "Thriller 25 - Super Deluxe Edition" -> [it, "Thriller 25", "Thriller"]."""
    titles = [title]
    base = _EDITION_PART_RE.sub("", title).strip() or without_edition(title)
    if base and base != title:
        titles.append(base)
        number_cut = _ANNIVERSARY_NUMBER_RE.sub("", base).strip()
        if number_cut and number_cut != base:
            titles.append(number_cut)
    return titles


def _contains_marker_word(text: str, markers) -> bool:
    """True if any marker appears in text as a whole word, case-insensitively.

    Plain \\b can't be used: it doesn't match after a trailing dot ("O.S.T.").
    A dot joining another letter continues the word ("O.S.T.R." isn't "O.S.T").
    """
    if not text:
        return False
    lowered = text.lower()
    return any(
        re.search(r'(?<!\w)' + re.escape(marker) + r'(?!\.?\w)', lowered)
        for marker in markers
    )

def is_soundtrack_artist(artist_name: str) -> bool:
    """True if the artist name carries a soundtrack marker ("Tekken 5 OST").
    Whole word, so "Ghost" or "Post Malone" don't count."""
    return _contains_marker_word(artist_name, SOUNDTRACK_ARTIST_MARKERS)

def has_singles_marker(artist_name: str, title: str) -> bool:
    """True if the title or artist name marks the song as a standalone release
    (a cover, an unplugged version). Checks both, since such songs often land
    with artist/title swapped ("serial heartbreaker - fletcher loop cover").
    Whole word, so "Recover" doesn't count."""
    return _contains_marker_word(title, SINGLES_MARKER) or _contains_marker_word(artist_name, SINGLES_MARKER)

def remove_brackets(text):
    return re.sub(r"\s*" + BRACKETED, '', text).strip()


_BRACKET_OPENERS = "([{（［【"


def _non_ascii_letters(text: str) -> int:
    return sum(1 for ch in text if ch.isalpha() and not ch.isascii())


def _punctuation(text: str) -> list[str]:
    return [ch for ch in text if not ch.isalnum() and not ch.isspace()]


# The space after an initial or an abbreviation - not between initials ("M. I. A.")
_INITIAL_SPACE_RE = re.compile(r"(?<=\w\.)\s+(?=\w\w)")


def spelling_change_worth_asking(old: str, new: str) -> bool:
    """Whether spell check proposes MusicBrainz's `new` for a stored `old`
    (2026-12-02: a run proposed ~40 changes, none right). Not: a change of
    case only ("Piła tango" -> "Piła Tango"); one losing a letter with
    diacritics or another alphabet's ("Đurđevdan" -> "Durdevdan",
    "Multikultūra" -> "Multikultura") or a punctuation mark ("Hyc o
    podłogę!", "Девочка-пай" -> "ДЕВОЧКА ПАЙ"); one adding a bracket ("...
    (Nancy Sinatra)", "Кино (Группа крови)"); one dropping or adding a word
    ("I Found U" -> "Found U", "VILLAIN" -> "Villain Da"); a different word
    below SPELL_CHECK_PROPOSAL_MIN_SIMILARITY ("Voras" -> "Horas"). Yes:
    accents or punctuation added to the same normalized name ("Eslabon
    Armado" -> "Eslabón Armado", "Alex C" -> "Alex C.", "Bavarija" ->
    "B'avarija"), and a close misspelling ("Stingg" -> "Sting").
    2026-12-03 also not: a change of case with punctuation added ("WALCZ" ->
    "Walcz!"); the same words in another order ("... coś się dzieje" -> "...
    coś dzieje się"); a word of the dictionary (_dictionary_words()) changed
    into one that isn't ("Starvation" -> "Starvartion"). Nor the space after an
    initial dropped ("Johnny B. Goode" -> "Johnny B.Goode", 2026-12-25)."""
    from collections import Counter
    from config.constants import SPELL_CHECK_PROPOSAL_MIN_SIMILARITY

    old, new = old or "", new or ""
    if not new.strip() or old == new or old.casefold() == new.casefold():
        return False
    if ("".join(old.split()) == "".join(new.split())
            and len(_INITIAL_SPACE_RE.findall(new)) < len(_INITIAL_SPACE_RE.findall(old))):
        return False
    old_letters, new_letters = _letters(old), _letters(new)
    if old_letters != new_letters and old_letters.casefold() == new_letters.casefold():
        return False  # the case changed, the rest is punctuation
    if _non_ascii_letters(new) < _non_ascii_letters(old):
        return False
    if Counter(_punctuation(old)) - Counter(_punctuation(new)):
        return False
    if sum(new.count(c) for c in _BRACKET_OPENERS) > sum(old.count(c) for c in _BRACKET_OPENERS):
        return False
    a, b = normalize(old), normalize(new)
    if a == b:
        return True
    if len(a.split()) != len(b.split()) or Counter(a.split()) == Counter(b.split()):
        return False
    if _breaks_a_dictionary_word(a.split(), b.split()):
        return False
    return SequenceMatcher(None, a, b).ratio() >= SPELL_CHECK_PROPOSAL_MIN_SIMILARITY


def _letters(text: str) -> str:
    return "".join(ch for ch in text if ch.isalnum())


_dictionary_cache: frozenset | None = None


def _dictionary_words() -> frozenset:
    """The words of SPELL_CHECK_WORD_LISTS (the system's English word list),
    casefolded - empty when none is there: spell check then can't tell a
    real word, and only the other checks hold. Read once."""
    global _dictionary_cache
    if _dictionary_cache is None:
        from config.constants import SPELL_CHECK_WORD_LISTS
        words = set()
        for path in SPELL_CHECK_WORD_LISTS:
            try:
                with open(path, encoding="utf-8", errors="ignore") as handle:
                    words.update(line.strip().casefold() for line in handle if line.strip())
            except OSError:
                continue
        _dictionary_cache = frozenset(words)
    return _dictionary_cache


def _breaks_a_dictionary_word(old_words: list[str], new_words: list[str]) -> bool:
    """Whether a changed word (normalized, in place) was a dictionary word
    and its replacement isn't: MusicBrainz's "Starvartion" for AURORA's
    "Starvation" (2026-12-03). Two non-words ("Feilds" -> "Fields") or two
    words pass."""
    words = _dictionary_words()
    return bool(words) and any(o != n and o in words and n not in words for o, n in zip(old_words, new_words))


_WORD_OR_SPACE_RE = re.compile(r"(\s+)")


def spelling_correction_to_propose(old: str, new: str) -> str:
    """`new` with the words it only re-punctuates or re-cases left as `old`
    has them, when it also fixes the letters of another word: The Dumplings'
    "... nudno ale gdzie będziemy szcześliwi" -> "... nudno, ale gdzie
    będziemy szczęśliwi" is proposed as "... nudno ale gdzie będziemy
    szczęśliwi" (2026-12-03: the comma nobody asked for). `new` itself
    when the words don't pair up one to one, or when nothing but
    punctuation / case changes ("Alex C" -> "Alex C.")."""
    if not old or not new:
        return new
    old_parts, new_words = _WORD_OR_SPACE_RE.split(old.strip()), new.split()
    old_words = old_parts[::2]
    if len(old_words) != len(new_words):
        return new
    same = [_letters(o).casefold() == _letters(n).casefold() for o, n in zip(old_words, new_words)]
    if all(same):
        return new
    words = [o if kept else n for o, n, kept in zip(old_words, new_words, same)]
    old_parts[::2] = words
    return "".join(old_parts)


def similarity(a: str, b: str) -> float:
    slog(a, priority=1)
    slog(b, priority=1)
    """Returns similarity ratio between 0 and 1."""
    result = SequenceMatcher(None, a.lower(), b.lower()).ratio()
    slog(result, priority=1)
    return result


# A featured artist credited at the end of a title without brackets:
# "Шкідлива звичка feat. YanGo" - artist information, like "(feat. YanGo)"
_TRAILING_FEAT_RE = re.compile(r"\s+" + FEAT_WORD + FEAT_GAP + r".*$", re.IGNORECASE)


def strip_trailing_feat(title: str) -> str:
    """`title` without a trailing unbracketed "feat. X" / "ft. X" credit."""
    return _TRAILING_FEAT_RE.sub("", title or "")


# A word whose first letters an apostrophe stands for: "'Bout", "’til"
_ELIDED_WORD_RE = re.compile(r"(?:^|(?<=\s))['‘’`](\w+)")


def title_spelling_variant(a: str, b: str) -> bool:
    """Could title `a` be `b` spelt differently - for asking whether a new
    song is one already there? Without brackets and a leading "The", the same
    words, each at most a typo apart (one letter from 4 letters on with the same
    first letter - "Du hasst" / "Du hast" -, two from 8),
    or the same letters spaced otherwise. Similarity alone asked about "The
    Seed" / "The Essence" (0.74), "If I Don't Have You" / "If I Leave You"
    (0.73) and every "Słoń 1" / "Słoń 2" (2026-12-03: 132 such pairs of one
    artist in the catalog, 78 by this rule, all near-identical). A word
    written with its first letters left out and an apostrophe for them is
    the full word ("All 'Bout The Money" / "All About The Money", 'til, 'cause)."""
    from rapidfuzz.distance import OSA

    def core(title):
        key = normalize(remove_brackets(title or ""))
        return key.removeprefix("the ") if key != "the" else key

    elided = {normalize(w) for w in _ELIDED_WORD_RE.findall(f"{a or ''} {b or ''}")} - {""}
    a, b = core(a), core(b)
    if not a or not b:
        return False
    if a.replace(" ", "") == b.replace(" ", ""):
        return True
    words_a, words_b = a.split(), b.split()
    if len(words_a) != len(words_b) or similarity(a, b) <= SPELLING_CHECK_THRESHOLD:
        return False
    def typo(x, y):
        # Another first letter is another word: "Cicho" / "Ticho", "Fold" / "Gold"
        shorter = min(len(x), len(y))
        if (x in elided and y.endswith(x)) or (y in elided and x.endswith(y)):
            return True
        return OSA.distance(x, y) <= (2 if shorter >= 8 else 1 if shorter >= 4 and x[0] == y[0] else 0)

    return all(x == y or typo(x, y) for x, y in zip(words_a, words_b))


def similarity_at_least(a: str, b: str, floor: float) -> float:
    """similarity(a, b) when it can reach `floor`, else 0.0 - without
    logging, and SequenceMatcher's cheap upper bounds first, for comparing
    one string against thousands (LocalSongMatcher.best_guesses())."""
    matcher = SequenceMatcher(None, a.lower(), b.lower())
    if matcher.real_quick_ratio() < floor or matcher.quick_ratio() < floor:
        return 0.0
    return matcher.ratio()


# A number in a name: digits, or a Roman numeral written as a word of its own
# in capitals ("Phase II", "Utwór IV") - lower-case "mix" / "civil" aren't
_NAME_NUMBER = re.compile(r"\b(?:\d+|M{0,3}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3}))\b")
_ROMAN = {"M": 1000, "D": 500, "C": 100, "L": 50, "X": 10, "V": 5, "I": 1}


def name_numbers(name: str) -> list[int]:
    """The numbers a name holds, in order: "Visions (Phase II)" -> [2],
    "Pt. 1" -> [1], a lone "I" left out. Two names one typo apart but with other numbers are other
    songs ("Part 1" / "Part 2" are 0.95 alike)."""
    numbers = []
    for match in _NAME_NUMBER.finditer(name or ""):
        word = match.group()
        if not word or word == "I":  # mostly the pronoun ("I'm Free"); "Phase I" / "Phase II" still differ
            continue
        if word.isdigit():
            numbers.append(int(word))
        else:
            values = [_ROMAN[letter] for letter in word]
            numbers.append(sum(-v if i + 1 < len(values) and v < values[i + 1] else v for i, v in enumerate(values)))
    return numbers


# Not numerals in a title: "in C minor", "Vitamin D"
_LONE_NUMERAL_LETTER = re.compile(r"\b[CDLM]\b")


def numbers_conflict(a: str, b: str) -> bool:
    """Does each of two titles hold a number the other doesn't: "Hungarian
    Dance No.5" / "Hungarian Dance No. 1 in G Minor"? Not when only one side
    has one more ("Song" / "Song, Pt. 1", "03 Song 2" / "Song 2"), and never
    for a year ("(2011 Remaster)")."""
    first, second = ({n for n in name_numbers(_LONE_NUMERAL_LETTER.sub(" ", title or "")) if not 1900 <= n <= 2099}
                     for title in (a, b))
    return bool(first - second and second - first)


def title_resembles(query: str, candidate: str, allow_subtitle: bool = True) -> bool:
    """Is `candidate` (a title a fetcher matched) the `query` we searched for?
    Equal after normalize() always counts - a short title with a stray mark
    ("Cope" vs "Cope™", similarity 0.89) would otherwise miss the raised
    short-string threshold - then the usual similarity check, unless their
    numbers say they are two pieces (numbers_conflict()).

    `allow_subtitle` also accepts a candidate that only adds a bracketed
    subtitle: "Berjozkele (Kołysanki Jidysz – Yiddish Lullabies)" is the
    stored "Berjozkele" (similarity 0.34). A caller choosing among several
    candidates should try allow_subtitle=False first, so the plain title
    beats a "(Live)"/"(Deluxe)" edition of it."""
    query_norm = normalize(query)
    if query_norm and query_norm == normalize(candidate):
        return True
    if allow_subtitle and query_norm and query_norm == normalize(candidate.split("(")[0]):
        return True
    if numbers_conflict(query, candidate):
        return False
    if similarity(query, candidate) >= scaled_similarity_threshold(query, candidate, SPELLING_CHECK_THRESHOLD):
        return True
    return resembles_across_scripts(query, candidate)


def resembles_across_scripts(a: str, b: str) -> bool:
    """Similar once both are romanized with script_utils.matching_key() -
    "Tam, de ty ye" vs "Там де ти є", "Neformat" vs "НєФормат". Only tried
    when either side has non-Latin letters; Latin-only pairs never get this
    looser path."""
    from utils.common.script_utils import has_non_latin, matching_key

    if not (has_non_latin(a) or has_non_latin(b)):
        return False
    key_a, key_b = matching_key(a), matching_key(b)
    if not key_a or not key_b:
        return False
    return similarity(key_a, key_b) >= scaled_similarity_threshold(key_a, key_b, SPELLING_CHECK_THRESHOLD)


def scaled_similarity_threshold(a: str, b: str, base_threshold: float) -> float:
    """Raise the required similarity ratio for short strings.

    SequenceMatcher's ratio is noisy on short strings: two names that only
    share a first letter and a common suffix (e.g. "A.Mia" vs "Armia") can
    score as high as 0.8 despite being different names. Scale the threshold
    up as the shorter of the two strings shrinks so short names need to be
    almost identical to count as a match, while longer names keep using the
    base threshold.
    """
    shortest = min(len(a), len(b))
    if shortest <= 5:
        return max(base_threshold, 0.92)
    if shortest <= 8:
        return max(base_threshold, 0.85)
    return base_threshold

def are_artists_entries_similar(
    db_object,
    artist_query: str,
    threshold: float = 0.7
) -> bool:
    artist_score = similarity(artist_query, db_object.name)
    return artist_score >= scaled_similarity_threshold(artist_query, db_object.name, threshold)


# "T03: Song", "03. Song", "03 - Song", "Track 5) Song": a track number with
# a separator *and* a space after it, so "1979", "7 Rings" or "2:00 AM" stay
_TRACK_NUMBER_PREFIX_RE = re.compile(r"^(?:(?:track|t)\s*)?\d{1,3}\s*[.:)\-–]\s+", re.IGNORECASE)
_GLUED_TRACK_NUMBER_PREFIX_RE = re.compile(r"^(?:(?:track|t)\s*)?\d{1,3}\s*[.)]\s*", re.IGNORECASE)


def strip_track_number_prefix(title: str, glued: bool = False) -> str:
    """`title` without a leading track number ("T03: Mimiga Town" ->
    "Mimiga Town"), unchanged when nothing would be left. `glued`: also one
    with no space after it ("06.coma" -> "coma") - never for a title, "11.33"
    is one."""
    title = (title or "").strip()
    pattern = _GLUED_TRACK_NUMBER_PREFIX_RE if glued else _TRACK_NUMBER_PREFIX_RE
    return pattern.sub("", title, count=1).strip() or title
