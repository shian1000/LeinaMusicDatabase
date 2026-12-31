import re
import random
from collections import defaultdict
from dataclasses import replace
from utils.common.title_patterns import FEAT_WORD, YEAR
from datetime import date
from utils.common.output import RESET, YELLOW, review_header
from utils.common.debug import flog
from utils.ui.prompts import (ask_typed, ask_yes_no, decided, leave_for_later, stop_requested, tick_items,
                              unattended_now)
from utils.database.database_getter import get_known_album_year, get_songs_missing_year
from utils.database.database_management import edit_db_entry
from utils.database.album_tracks import is_compilation
from utils.database.datatables import Artist, Song
from utils.common.text_utils import is_blacklisted_album
from utils.database.done_checks import Question, done_ids, mark_done
from utils.common.debug import slog
from menu.song_actions import edit_songs_menu
from utils.database.database_sessions import require_global_database_sessions, submit_global_database_session
from utils.common.selenium_sessions import close_global_driver
from utils.discoveries.discoveries_manager import (
    discover_release_year_result,
    load_discovery_modules,
    recording_hints,
    release_year_from_stored_link,
)
from utils.discoveries.discovery_modules.music_brainz_fetcher import first_appearance_year
from utils.database.fetch_data_settings import load_max_songs_per_fetch
from utils.discoveries.discovery_settings import YEARS
from utils.database.latin_names import artist_match_synonyms
from config.constants import (ALBUM_TYPE_COMPILATION, SINGLES_ALBUM, MANUAL_YEAR_SAMPLE_SONGS, MUSICBRAINZ_REISSUE_AFTER_YEARS,
                              SONG_KIND_FULL_ALBUM)
from utils.common.normalizer import compare, normalize
from utils.common.script_utils import cyrillic_search_variant
from utils.common.version_names import lookup_fits_version, own_release_kind, version_needing_own_release


def fill_missing_years(songs: list | None = None, entries: dict | None = None):
    """The year a song first came out, in two steps:
    1. the songs without one - every such song, or only those of `songs` (an
       import's, filled in right after it); `entries` (song id -> the
       SongEntry it was read from, ImportResult.entries): a year its title
       had ("Legenda (1991)") is offered in the unsure-years review when no
       module finds one;
    2. for the whole catalog only (no `songs`): the stored years not checked
       yet, held against MusicBrainz's first appearance
       (_check_stored_years()), in what step 1 left of max-songs-per-fetch."""
    touched, looked_up = _fill_empty_years(songs, entries)
    if songs is None:
        touched += _check_stored_years(load_max_songs_per_fetch() - looked_up, {song.id for song in touched})
    _finish(touched)


def _compilation(song) -> bool:
    """A compilation by its album row's type or by its name ("The Anthology", "Greatest Hits")."""
    return is_compilation(getattr(song, "album_entry", None)) or is_blacklisted_album(song.album)


def _no_album(song) -> bool:
    return not song.album or song.album == SINGLES_ALBUM


def _year_lookups(songs_objects) -> tuple[list[tuple], list]:
    """What to look up for these songs' years - (label, artist, album /
    single's title / project, is it a single, its songs, what else the lookup
    takes, is it a project's) - and the versions whose name gives their year."""
    # Group songs sharing a real album so the year is looked up once per
    # album and then written to every song in that group. A song with no
    # album is looked up as a single - but a project's recording (Albums
    # skips them) by its project as the album: its title alone finds the
    # studio original ("Liūdni slibinai - Pieno Fabrikėlis", 2012, not its
    # Kaunas Acoustics take), the project the edition ("Nirvana - MTV
    # Unplugged", 1994; "Lao Che - Męskie Granie", 2013 - but an artist may
    # have played several editions, so that year is always reviewed).
    groups = defaultdict(list)
    projects = defaultdict(list)
    singles = []
    for song in songs_objects:
        if song.project_id is not None and _no_album(song):
            projects[(song.artist.name, song.project.name)].append(song)
        elif _no_album(song):
            singles.append(song)
        else:
            groups[(song.artist.name, song.album)].append(song)

    # A one-song "album" named after the song ("Venture" / "Venture") is a
    # single released under its own title - look it up as one, so it gets
    # the single-only lookups (YouTube, the "A x B" collab retry).
    for key, songs in list(groups.items()):
        # "Lottery ft. LU KALA" is still the "Lottery" single
        if len(songs) == 1 and (compare(songs[0].album, songs[0].title)
                                or compare(songs[0].album, _strip_guest_credit(songs[0].title))):
            singles.append(songs[0])
            del groups[key]

    # A version naming its year ("Malinowy chruśniak + Polsko" (Live,
    # Fryderyki 2018)) is that performance: a lookup of its title finds the
    # studio single's year instead (2017, 2026-11-21) - offered for review
    dated_versions = [song for song in singles if _version_year(song)]
    singles = [song for song in singles if song not in dated_versions]

    # A live version's year is held against nothing (`held`): a live
    # release is later than the studio song by nature, and a year of
    # one that isn't live is reviewed anyway (_collect())
    lookups = [(f"{artist_name} - {album_name}", artist_name, album_name, False, songs,
                {"album_songs": songs, "alt_script_query": cyrillic_search_variant(
                    album_name, [artist_name, *(s.title for s in songs)]),
                 "held": not version_needing_own_release(songs[0])}, False)
               for (artist_name, album_name), songs in groups.items()]
    lookups += [(f"{artist_name} - {project} ({', '.join(s.title for s in songs)})", artist_name, project,
                 False, songs, {"album_songs": songs, "held": False}, True)
                for (artist_name, project), songs in projects.items()]
    lookups += [(f"{song.artist.name} - {song.title}", song.artist.name, song.title, True, [song],
                 {"song": song, "alt_script_query": cyrillic_search_variant(
                     song.title, [song.artist.name, song.album]),
                 "held": not version_needing_own_release(song)}, False)
                for song in singles]
    return lookups, dated_versions


def _fill_empty_years(songs, entries) -> tuple[list, int]:
    """Step 1. Returns the songs that got a year and how many songs were
    looked up on the internet."""
    if songs is None:
        songs_objects = get_songs_missing_year()
    else:
        songs_objects = [song for song in songs if song.year is None]
    slog(songs_objects)

    if not songs_objects:
        print("No songs with a missing year found")
        return [], 0

    # Free, offline first step: an album whose year is already on another of
    # its songs gets that year, before the per-fetch cap so it never uses
    # up a slot meant for a network lookup.
    touched_songs = _fill_years_known_in_database(songs_objects)
    # Not the songs looked up already, whatever was found, nor those with a
    # question waiting for the owner (checks.db)
    missed = done_ids("years")
    songs_objects = [song for song in songs_objects if song.year is None and song.id not in missed]
    if not songs_objects:
        return touched_songs, 0

    max_songs = load_max_songs_per_fetch()
    if len(songs_objects) > max_songs:
        print(f"Found {len(songs_objects)} songs with missing years, processing the first {max_songs} (see Settings to change this).")
        songs_objects = songs_objects[:max_songs]

    lookups, dated_versions = _year_lookups(songs_objects)
    # Their lengths only: the videos' descriptions tell no year
    hints = recording_hints(songs_objects, details={})
    print("Preparing fetch modules . . . ")

    # (label, year_or_None, [songs]) collected here, paired by index with
    # what was queried so the "fill up manually" step can show the user
    # what to search for.
    results = []
    # (label, year, [songs], source_url, held) for years a module flagged
    # needs_review (YouTube upload dates) - shown to the user before
    # anything is written. held: the version kind of songs whose year is of
    # a release that isn't that version (_collect()), else None.
    review_results = []
    looked_at = []  # the songs whose year was looked up (not those left by a stop)
    for song in dated_versions:
        print(f"Year {YELLOW}{_version_year(song)}{RESET} from the version of {YELLOW}{song.artist.name} - "
              f"{song.title}{RESET} (to review at the end)")
        review_results.append((f"{song.artist.name} - {song.title}", _version_year(song), [song],
                               f'the version "{song.version_label}"', None))

    try:
        modules = load_discovery_modules(YEARS)
        if not modules:
            print("No discovery modules support looking up a release year yet (see Settings -> Discovery modules).")
            return touched_songs, 0
        again = []  # lookups MusicBrainz didn't answer about, tried once more at the end
        for lookup in lookups:
            label, artist_name, name, single, songs, extra, project = lookup
            if stop_requested():  # the automation: its time is up, or the app waits
                print("\nStopped - the years found so far are saved.")
                break
            print()
            print(f"Checking release year for {'single ' if single else ''}{YELLOW}{label}{RESET}")
            stored = release_year_from_stored_link(songs)
            result = stored or discover_release_year_result(artist_name, name, single, modules,
                                                            artist_match_synonyms(songs[0].artist), hints=hints,
                                                            **extra)
            if result is not None and result.unchecked:
                last = any(lookup is other for other in again)
                print(f"MusicBrainz didn't answer about {YELLOW}{label}{RESET} - looked up again "
                      f"{'next time' if last else 'at the end'}")
                if not last:
                    again.append(lookup)
                    lookups.append(lookup)
                continue
            if project and result is not None and not result.needs_review:
                result = replace(result, needs_review=True, source_url=(
                    f'the release "{result.matched_title}"' if result.matched_title else f"a release of {name}"))
            # A Spotify page the owner stored, a project's release: the
            # recording's own, not one found by its title
            _collect(label, result, songs, results, review_results, own_release=bool(stored) or project)
            looked_at += songs  # after the lookup: one Ctrl+C stopped isn't done
    except KeyboardInterrupt:
        # The lookups are slow (a browser per module): keep what was found
        print("\nStopped - the years found so far are saved.")
    finally:
        close_global_driver()

    results = _years_from_titles(results, entries, review_results)
    no_year_entries = []
    for label, year, songs in results:
        if year is not None:
            for song in songs:
                edit_db_entry(song, "year", str(year))
                touched_songs.append(song)
        else:
            no_year_entries.append((label, songs))

    touched_songs += _review_unsure_years(review_results)

    if no_year_entries:
        touched_songs += _ask_missing_years(no_year_entries)

    # Done, found or not - but an unsure year nobody answered waits for the
    # owner (in the pending questions)
    waiting = {song.id for _, _, songs, _, _ in review_results for song in songs
               if song.year is None} if unattended_now() else set()
    mark_done("years", [song.id for song in looked_at if song.id not in waiting])
    return touched_songs, len(looked_at)


def _ask_missing_years(no_year_entries: list[tuple]) -> list:
    """Years no source found, (label, songs) each, typed in or left for the
    owner's pending questions. Returns the songs that got one."""
    touched_songs = []
    total_missing_songs = sum(len(songs) for _, songs in no_year_entries)
    # Not typed in: left for the owner's pending questions
    questions = [_year_question(label + _sample_titles(label, songs), songs, "No source found its year - "
                                "what is it?") for label, songs in no_year_entries]
    confirmation = ask_yes_no(f"Unable to find {total_missing_songs} release year(s) across {len(no_year_entries)} album/single group(s). "
        f"Would you like to fill them up manually?", later=questions)
    if confirmation:
        for (label, songs), question in zip(no_year_entries, questions):
            year = _ask_year(label, "New year (put nothing to cancel): ", question.label)
            if year is None:
                leave_for_later([question])
                continue
            for song in songs:
                edit_db_entry(song, "year", str(year))
                touched_songs.append(song)
    return touched_songs


def _year_question(label: str, songs, question: str, proposed: int | None = None, step: str = "years",
                   saves: str = "year") -> Question:
    """The question about these songs' year left for the owner (done_checks.ask_later())."""
    return Question(step, [song.id for song in songs], label, question, saves=saves,
                    proposals=[(str(proposed), proposed)] if proposed is not None else [], typed=True)


def _sample_titles(label: str, songs) -> str:
    """ " (title, title, title)" - up to MANUAL_YEAR_SAMPLE_SONGS random songs
    of an album, as a hint which album it is. Empty for a single or a
    project's recordings, whose label already names them."""
    titles = [song.title for song in songs if song.title not in label]
    if not titles:
        return ""
    return f" ({', '.join(random.sample(titles, min(MANUAL_YEAR_SAMPLE_SONGS, len(titles))))})"


# Only a guest credit - unlike truncate_at_word(), which also cuts at a comma
# ("Dziękuję, że jesteś" isn't a single from the album "Dziękuję")
_GUEST_CREDIT = re.compile(r"\s*[(\[]?\s*\b" + FEAT_WORD + r"\s.*$", re.IGNORECASE)


def _strip_guest_credit(title: str) -> str:
    return _GUEST_CREDIT.sub("", title)


def _finish(touched_songs) -> None:
    if touched_songs:
        confirmation = ask_yes_no("Do you want to edit some of the changes manually?")
        if confirmation:
            edit_songs_menu(touched_songs)

    submit_global_database_session()


def _fill_years_known_in_database(songs) -> list:
    """Write a year already recorded on another song of the same album (see
    get_known_album_year()) to these songs, and to a project's recording
    with no album the year its artist names ("Męskie Granie Orkiestra 2019",
    that edition's band). Returns the songs that got one."""
    groups = defaultdict(list)
    touched = []
    for song in songs:
        if not _no_album(song):
            groups[(song.artist_id, normalize(song.album))].append(song)
        elif song.project_id is not None and (named := re.search(rf"\b({YEAR})\b", song.artist.name)):
            print(f"Year {YELLOW}{named[1]}{RESET} for {YELLOW}{song.artist.name} - {song.title}{RESET} "
                  f"from the artist's name")
            edit_db_entry(song, "year", named[1])
            touched.append(song)

    for (artist_id, _), group in groups.items():
        year = get_known_album_year(artist_id, group[0].album)
        if year is None:
            continue
        print(f"Found year {YELLOW}{year}{RESET} for {YELLOW}{group[0].artist.name} - {group[0].album}{RESET} "
              f"in the database ({len(group)} song(s))")
        for song in group:
            edit_db_entry(song, "year", str(year))
            touched.append(song)
    return touched


_VERSION_YEAR_RE = re.compile(r"\b" + YEAR + r"\b")


def _version_year(song) -> int | None:
    """The year a song's version label names ("Live, Fryderyki 2018"), else None."""
    match = _VERSION_YEAR_RE.search(getattr(song, "version_label", None) or "")
    return int(match.group()) if match else None


def _years_from_titles(results, entries, review_results) -> list:
    """`results` without the groups no module found a year for whose songs'
    titles name one (SongEntry.hints, all the same year) - those go to
    `review_results`, the title shown as the source."""
    if not entries:
        return results
    left = []
    for label, year, songs in results:
        hinted = [(entry.hints.year, entry) for song in songs
                  if (entry := entries.get(song.id)) is not None and entry.hints.year]
        if year is None and hinted and len({y for y, _ in hinted}) == 1:
            title_year, entry = hinted[0]
            print(f"Year {YELLOW}{title_year}{RESET} from the title for {YELLOW}{label}{RESET} (to review at the end)")
            review_results.append((label, title_year, songs, f'the title "{entry.raw_text or entry.title}"', None))
        else:
            left.append((label, year, songs))
    return left


def _collect(label, result, songs, results, review_results, own_release: bool = False) -> None:
    """File a lookup's `result` for `songs` under `results` (saved) or
    `review_results` (unsure). A live version's year is of its release only
    when that release is live too, a cover's only when the source names the
    performer as its artist (version_names.lookup_fits_version()):
    otherwise it is most likely the studio original's ("The Rolling Stones -
    The Last Time", live, got 1965) and goes to the review apart, unticked -
    unless the result is the recording's own (`own_release`)."""
    matched = getattr(result, "matched_title", None)
    held = [] if result is None or own_release else [
        song for song in songs if not lookup_fits_version(song, [matched], getattr(result, "release_kind", None),
                                                          getattr(result, "matched_artist", None))]
    if held:
        kind = own_release_kind(held[0])
        held_label = label if len(held) == len(songs) else f"{label} ({', '.join(song.title for song in held)})"
        isnt = "isn't known to be the performer's" if kind == "cover" else f"isn't {kind}"
        print(f"Found year {YELLOW}{result.year}{RESET} for the {kind} {YELLOW}{held_label}{RESET}, "
              f"of a release that {isnt} (to review at the end)")
        release = f'the release "{matched}"' if matched else "the release found"
        review_results.append((held_label, result.year, held, f"{release} {isnt}, maybe the original's", kind))
        songs = [song for song in songs if not any(song is h for h in held)]
        if not songs:
            return
    if result is None:
        print(f"Couldn't find release year for {YELLOW}{label}{RESET}")
        results.append((label, None, songs))
    elif result.needs_review:
        print(f"Found year {YELLOW}{result.year}{RESET} for {YELLOW}{label}{RESET} (unsure, to review at the end)")
        # A compilation's year is most likely not the song's: unticked, as a held one
        held = ALBUM_TYPE_COMPILATION if getattr(result, "release_kind", None) == ALBUM_TYPE_COMPILATION else None
        review_results.append((label, result.year, songs, result.source_url, held))
    else:
        print(f"Found year {YELLOW}{result.year}{RESET} for {YELLOW}{label}{RESET} ({len(songs)} song(s))")
        results.append((label, result.year, songs))


# A year typed by hand: no recording is older, and nothing is out yet after next year
_FIRST_YEAR = 1900


def _ask_year(label: str, question: str, shown: str) -> int | None:
    """A year typed for `label`; None when skipped or not a year."""
    typed = ask_typed(label, question, shown)
    if typed is None:
        return None
    year = _typed_year(typed)
    if year is None:
        print(f"'{typed}' is not a year between {_FIRST_YEAR} and {date.today().year + 1}, skipped {label}")
    return year


def _typed_year(text: str) -> int | None:
    """`text` as a year from _FIRST_YEAR to next year, else None ("0", "20245")."""
    if not text.isdigit():
        return None
    year = int(text)
    return year if _FIRST_YEAR <= year <= date.today().year + 1 else None


def _review_unsure_years(review_results) -> list:
    """List every year a module flagged needs_review (a YouTube upload date
    is often not the release date), a title named or a project's release
    gave, all ticked: like every other checkbox
    review, the ticked ones are saved. Unticked ones ask for the right year
    (empty = leave the song without one). A live version's year of a release
    that isn't live (`held`, _collect()) starts unticked and is never taken
    unattended, by the built-in rule or the owner's (no facts). Returns the
    songs that got a year."""
    if not review_results:
        return []

    held = sum(1 for found in review_results if found[4])
    review_header(f"REVIEW: {len(review_results)} unsure release year(s), taken from a YouTube video's date "
                  f"or a title, or a project's release" + (", or of a release that isn't the version's" if held else ""),
                  *([f"Unticked: {held} version(s) / cover(s) with the year of a release that isn't that version "
                     "or the performer's, or may be a compilation - looked up "
                     "by artist and title, it is most likely the original's. Tick one only if it's right."]
                    if held else []))
    selected = tick_items("Save the ticked years; untick a wrong one to type it (space toggles, enter confirms):",
                          review_results,
                          lambda found: f"{found[0]}: {found[1]}" + (f"  ({found[3]})" if found[3] else ""),
                          checked=lambda found: not found[4], rule="years_unsure",
                          facts=lambda found: None if found[4] else {"year": found[1], "songs": len(found[2]),
                                               "from_title": str(found[3] or "").startswith("the title"),
                                               "from_youtube": "youtu" in str(found[3] or "").lower(),
                                               "project": found[2][0].project_id is not None})
    def later(found):
        label, year, songs, source, _ = found
        return _year_question(f"{label} (found {year}{f', {source}' if source else ''})", songs,
                              "An unsure year - is it right?", year)

    if selected is None:
        print("Aborted, none of these years saved.")
        leave_for_later(map(later, review_results))
        return []

    touched = []
    for found in review_results:
        label, year, songs, _, _ = found
        # Unattended, nothing is typed: an untaken year leaves the song
        # without one, the question for the owner's pending ones
        if not any(found is s for s in selected):
            year = _ask_year(label, "Right year (put nothing to leave it empty): ", f"{label} (found {year})")
            if year is None:
                leave_for_later([later(found)])
                continue
        for song in songs:
            edit_db_entry(song, "year", str(year))
            touched.append(song)
    return touched


# What the automation's step 2 left unasked (no rule of the owner's took it)
_STORED_YEARS = "stored_years"


def _check_stored_years(room: int, skip: set) -> list:
    """Step 2: a stored year more than MUSICBRAINZ_REISSUE_AFTER_YEARS after
    the song first appeared on any release MusicBrainz knows is a reissue's
    or a compilation's (très.b - "Ola" had the year of Męskie Granie's 2013
    compilation, MusicBrainz knows it from 2007) - offered in one checkbox
    list, none ticked: a trial on 200 songs (2026-11-20) gave 6, about half
    right - MusicBrainz also dates a live take, a later re-recording ("Re:Re:"
    for an anime, 2016) or a mis-dated edition earlier. A song MusicBrainz
    first knows later than ours, or not at all, stays as it is: then
    MusicBrainz lacks the original (Maanam's 1981 single "Cykady na
    Cykladach"), not we.

    Grouped like step 1 (artist + album, a single or a song with no album
    alone), but an album gets one request (its first song asked) and one
    change for all its songs only while they share one stored year and it
    isn't a compilation. One
    with several years is checked song by song, each changed on its own:
    then the album text is usually wrong for some of its songs (Kasabian's
    "Club Foot" 2004 under "West Ryder Pauper Lunatic Asylum" with "Fire"
    2009 - asked by "Club Foot", all three got 2004). The songs not checked yet ("stored_years" in checks.db) apart from `skip`
    (step 1's), whole groups up to `room` songs a run (at least one group).
    Versions, a project's recordings and full albums are left out (their
    titles would find the original's recordings); a song MusicBrainz
    couldn't be asked about stays unchecked. Returns the songs changed."""
    if room <= 0:
        print("The stored years are checked next time: this run's max songs per fetch went on the missing ones.")
        return []
    session, _ = require_global_database_sessions()
    checked = done_ids(_STORED_YEARS) | skip
    groups = defaultdict(list)
    for song in (session.query(Song).join(Song.artist).filter(Song.year.isnot(None))
                 .order_by(Artist.name, Song.album, Song.title)):
        if (song.id not in checked and not song.version_kind and song.project_id is None
                and song.kind != SONG_KIND_FULL_ALBUM):
            groups[song.id if _no_album(song) else (song.artist.name, song.album)].append(song)
    # A compilation's songs came out years apart: one song's first year isn't
    # the others' (A Tribe Called Quest's "The Anthology" - all 18 offered 1993)
    groups = [part for group in groups.values()
              for part in ([group] if len({song.year for song in group}) == 1 and not _compilation(group[0])
                           else [[song] for song in group])]
    if not groups:
        print("Every stored year has been checked against MusicBrainz.")
        return []
    batch = []
    for group in groups:
        if batch and sum(map(len, batch)) + len(group) > room:
            break
        batch.append(group)
    total = sum(map(len, groups))
    print(f"\nChecking stored years against MusicBrainz's first release: {total} song(s) not checked yet"
          + (f", the first {sum(map(len, batch))} now (see Settings to change this)." if len(batch) < len(groups)
             else "."))

    proposals, looked_at = [], []  # proposals: (songs, MusicBrainz's first year)
    try:
        for position, group in enumerate(batch, 1):
            if stop_requested():
                break
            song = group[0]
            try:
                first = first_appearance_year(song.artist.name, song.title)
            except Exception as exc:  # no network, MusicBrainz busy: asked again next time
                flog(f"[Years] couldn't ask MusicBrainz about '{song.artist.name} - {song.title}': {exc}")
                print(f"[{position}] {song.artist.name} - {song.title}: MusicBrainz didn't answer")
                continue
            looked_at += group
            if first is not None and song.year > first + MUSICBRAINZ_REISSUE_AFTER_YEARS:
                proposals.append((group, first))
                print(f"[{position}] {_stored_label((group, first))}")
    except KeyboardInterrupt:
        print("\nStopped - the songs checked so far are kept.")
    asked = {song.id for group, _ in proposals for song in group}
    picked = []
    if proposals:
        review_header(f"REVIEW: {len(proposals)} stored year(s) later than the song's first release",
                      "MusicBrainz knows these songs from an earlier release: the stored year is most likely "
                      "a reissue's or a compilation's. An album's songs sharing one year are changed together.",
                      "None ticked: MusicBrainz is often wrong too - tick the ones to change; songs left "
                      "unticked wait in Manage database -> \"Pending questions\".")
        picked = tick_items("Tick the years to change (space toggles, enter confirms):", proposals, _stored_label,
                            checked=False, rule=_STORED_YEARS, facts=_stored_facts,
                            later=lambda proposal: _year_question(
                                _stored_label(proposal), proposal[0], "Change the stored year to MusicBrainz's "
                                "first release?", proposal[1], _STORED_YEARS, "year_change"))
        if picked is None:
            print("Aborted, no stored year changed; the songs without a question are marked as checked.")
            picked, proposals = [], []
    changed = []
    for group, first in picked:
        for song in group:
            edit_db_entry(song, "year", str(first))
            changed.append(song)
    answered = decided(proposals, picked)
    mark_done(_STORED_YEARS, [song.id for song in looked_at if song.id not in asked]
              + [song.id for group, _ in answered for song in group])
    print(f"Checked {len(looked_at)} stored year(s), changed {len(changed)}.")
    return changed


def _stored_label(proposal) -> str:
    group, first = proposal
    song = group[0]
    if len(group) == 1:
        album = f" [{song.album}]" if song.album else ""
        return f"{song.artist.name} - {song.title}{album}:  {song.year}  ->  {first}  (MusicBrainz's first release)"
    return (f"{song.artist.name} - {song.album} ({len(group)} song(s), asked by \"{song.title}\"):  {song.year}  ->  "
            f"{first}  (MusicBrainz's first release)")


def _stored_facts(proposal) -> dict:
    group, first = proposal
    stored = group[0].year
    return {"stored_year": stored, "first_year": first, "years_later": stored - first, "songs": len(group),
            "album": not _no_album(group[0])}
