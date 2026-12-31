from utils.common.project_names import song_project_name
from utils.common.version_names import lookup_fits_version, version_needing_own_release
from utils.database.database_getter import get_songs_with_empty_category
from utils.database.database_management import edit_db_entry
from utils.database.done_checks import Question, done_ids, mark_done
from utils.ui.prompts import ask_typed, ask_yes_no, leave_for_later, stop_requested, unattended_now
from menu.song_actions import edit_songs_menu
from utils.database.albums import give_own_album
from utils.database.artist_identity import may_be_swapped
from utils.database.database_sessions import require_global_database_sessions, submit_global_database_session
from utils.common.selenium_sessions import close_global_driver
from utils.discoveries.discoveries_manager import (
    AlbumTrackCache,
    discover_album,
    discover_album_after_swap,
    enabled_module_ids,
    load_discovery_modules,
    recording_hints,
    year_after_the_song,
)
from utils.ui.album_guess_review import review_album_guesses, review_cover_albums
from utils.ui.album_swap_review import review_swapped_albums
from utils.ui.soundtrack_review import review_soundtrack_guesses
from utils.database.soundtrack_albums import guess_soundtrack_album, known_soundtrack_works, list_album_work, listed_works
from utils.database.fetch_data_settings import load_max_songs_per_fetch
from config.constants import SINGLES_ALBUM
from utils.discoveries.discovery_settings import YEARS
from utils.common.normalizer import compare
from utils.common.output import RESET, YELLOW, warn

def _set_track_position(song, match):
    """The song's place on the album just found, unless it has one already
    (songs.track_number / disc_number, migration 0007). Not on "Singles",
    which is no album, nor a place another song of the artist has there:
    editions swap titles (KSU's "Moje Bieszczady" and "... II" both got 1)."""
    if (match is None or match.track_number is None or match.album == SINGLES_ALBUM
            or getattr(song, "track_number", None) is not None):
        return
    place = match.track_number, match.disc_number or 1
    twin = next((other for other in getattr(song.artist, "songs", None) or [] if other is not song
                 and (other.track_number, other.disc_number or 1) == place and compare(other.album, match.album)), None)
    if twin is not None:
        warn(f"{song.artist.name} - {song.title}: track {match.track_number} of {match.album} is #{twin.id} "
             f"{twin.title} already - left without a number")
        return
    song.track_number = match.track_number
    if match.disc_number is not None and getattr(song, "disc_number", None) is None:
        song.disc_number = match.disc_number


def _save_album_details(saved, modules=()):
    """What the albums' sources said besides the album, for the (song,
    AlbumMatch) pairs just saved, into what's still empty: the song's year -
    the album row's if it has one, else the source's, only from a module
    enabled for Years too and never one later than the song first came out
    (year_after_the_song(), asked of `modules`; not for a live version, by
    nature later, whose album was a live one) - and the album row's year,
    type and ids on the other sites. Once the songs are flushed, so they're
    on their album rows."""
    saved = [(song, match) for song, match in saved
             if getattr(match, "year", None) or getattr(match, "album_type", None) or getattr(match, "album_ids", None)]
    if not saved:
        return
    session, _ = require_global_database_sessions()
    session.flush()
    year_sources = enabled_module_ids(YEARS)
    for song, match in saved:
        give_own_album(session, song, match.album_type, match.album_ids)
        album = song.album_entry
        year = match.year if match.source in year_sources else None
        if (not version_needing_own_release(song) and not getattr(match, "year_held", False)
                and year_after_the_song(year, song.artist.name, song.title, modules, source=match.source) is not False):
            year = None
        if song.year is None and (album is not None and album.year or year):
            edit_db_entry(song, "year", str(album.year if album is not None and album.year else year))
        if album is None:
            continue
        if album.year is None and song.year:
            album.year = song.year
        if match.album == SINGLES_ALBUM:
            continue  # its one-song album row isn't the release the source named
        if album.type is None and match.album_type:
            album.type = match.album_type
        for column, value in match.album_ids.items():
            if getattr(album, column) is None:
                setattr(album, column, value)


def _fits(song, match) -> bool:
    """lookup_fits_version() of the album found."""
    return lookup_fits_version(song, [match.album, getattr(match, "matched_title", None)],
                               getattr(match, "release_kind", None), getattr(match, "matched_artist", None))


def _is_originals_album(song, match) -> bool:
    """Is the album found for this live version, remix, edit or acoustic one
    not a release of that version, so likely the original's? Said in a line; the caller
    neither saves nor asks about it (owner, 2026-12-23: all 22 such questions
    were dismissed)."""
    kind = version_needing_own_release(song)
    if kind is None or match is None or match.album is None or _fits(song, match):
        return False
    print(f"Album {YELLOW}{match.album}{RESET} passed over for the {kind} version: likely the original's")
    return True


def fill_missing_albums(songs: list | None = None, entries: dict | None = None):
    """Albums for the songs without one - every such song, or only those of
    `songs` (an import's, filled in right after it). `entries` (song id ->
    SongEntry) is taken for the import's sake and not used yet. A song Leina
    Radio requested loses a last bracket that only names the album found
    (requested_title_without_album())."""
    if songs is None:
        songs_objects = get_songs_with_empty_category("album")
    else:
        songs_objects = [song for song in songs if not song.album]
    # A project's recording isn't on the studio song's album the fetchers would find
    songs_objects = [song for song in songs_objects if not song_project_name(song)]
    # Not the songs looked up already, whatever was found, nor those with a
    # question waiting for the owner (checks.db)
    missed = done_ids("albums")
    songs_objects = [song for song in songs_objects if song.id not in missed]

    if not songs_objects:
        print("No songs with missing albums found")
        return

    max_songs = load_max_songs_per_fetch()
    if len(songs_objects) > max_songs:
        print(f"Found {len(songs_objects)} songs with missing albums, processing the first {max_songs} (see Settings to change this).")
        songs_objects = songs_objects[:max_songs]

    # id(song) -> (song, its album or None, the AlbumMatch it came with); only
    # the songs looked at, in their order
    found = {}
    # (song, AlbumMatch) found only with the song's artist and title swapped
    swapped_finds = []
    # (song, AlbumMatch) only an unsure source knew
    album_guesses = []
    # (song, album) where the song's artist may be the game or film itself
    soundtrack_guesses = []
    # (song, AlbumMatch) of a cover whose album's artist the source didn't name:
    # most likely the original's (lookup_fits_version())
    cover_finds = []
    known_works = listed = None  # read at the first song no module found an album for
    again = []  # songs MusicBrainz didn't answer about, looked up once more at the end, then next time
    looked_at = []  # the songs whose lookup ended (not one a stop cut short)

    print("Preparing fetch modules . . . ")
    discovery_modules = []
    try:
        discovery_modules = load_discovery_modules()
        album_cache = AlbumTrackCache(songs_objects)
        hints = recording_hints(songs_objects)

        for song in songs_objects:
            if stop_requested():  # the automation: its time is up, or the app waits
                print("\nStopped - the albums found so far are saved.")
                break
            label = f"{song.artist.name} - {song.title}"
            print()
            print(f"Checking for {YELLOW}{label}{RESET}")
            found[id(song)] = (song, None, None)
            match = discover_album(song, discovery_modules, album_cache, hints)
            if getattr(match, "unchecked", False):
                last = any(song is other for other in again)
                print(f"MusicBrainz didn't answer about {YELLOW}{label}{RESET} - looked up again "
                      f"{'next time' if last else 'at the end'}")
                del found[id(song)]
                if not last:
                    again.append(song)
                    songs_objects.append(song)
                continue
            if _is_originals_album(song, match):
                del found[id(song)]  # done with: not among the ones to fill in by hand
            elif getattr(match, "needs_review", False):
                print(f"Unsure album: {YELLOW}{match.album}{RESET}, asking about it at the end")
                album_guesses.append((song, match))
            elif match is None or match.album is None:
                print(f"Couldn't find album for {YELLOW}{label}{RESET}")
                session, _ = require_global_database_sessions()
                swapped_match = (discover_album_after_swap(song, discovery_modules)
                                 if may_be_swapped(session, song) else None)
                if known_works is None:
                    known_works, listed = known_soundtrack_works(session), listed_works(session)
                guess = guess_soundtrack_album(song.artist.name, known_works, listed)
                if _is_originals_album(song, swapped_match):
                    del found[id(song)]
                elif swapped_match:
                    print(f"Found album {YELLOW}{swapped_match.album}{RESET} with the artist and title swapped, "
                          "asking about it at the end")
                    swapped_finds.append((song, swapped_match))
                elif guess:
                    print(f"The artist may be a soundtrack: {YELLOW}{guess}{RESET}, asking about it at the end")
                    soundtrack_guesses.append((song, guess))
            elif not _fits(song, match):
                print(f"Album {YELLOW}{match.album}{RESET} found for the cover isn't known to be the performer's "
                      "release (likely the original's), asking about it at the end")
                cover_finds.append((song, match))
            else:
                if match.album == SINGLES_ALBUM:
                    warn(f"{label}{RESET} is a single. Added to {YELLOW}{match.album}")
                else:
                    place = f" (track {match.track_number})" if match.track_number else ""
                    print(f"Found album: {YELLOW}{match.album}{RESET}{place} for {YELLOW}{label}{RESET}")
                found[id(song)] = (song, match.album, match)
            looked_at.append(song)
    except KeyboardInterrupt:
        # The lookups are slow (a browser per fetcher): keep what was found
        print("\nStopped - the albums found so far are saved.")
    finally:
        close_global_driver()

    saved = []

    def save(song, album, match=None):
        from utils.database.inbox_song_requests import requested_title_without_album

        # A requested song titled as its video, "Another [Empathy]": the bracket was the album
        title = requested_title_without_album(song, album)
        if title is not None:
            print(f"Title {YELLOW}{song.title}{RESET} -> {YELLOW}{title}{RESET} (the bracket is its album)")
            edit_db_entry(song, "title", title)
        edit_db_entry(song, "album", album)
        _set_track_position(song, match)
        found[id(song)] = (song, album, match)
        saved.append((song, match))

    for song, album, match in list(found.values()):
        if album is not None:
            save(song, album, match)
    for song, match in [*review_album_guesses(album_guesses), *review_swapped_albums(swapped_finds),
                        *review_cover_albums(cover_finds)]:
        save(song, match.album, match)
    for song, album in review_soundtrack_guesses(soundtrack_guesses):
        save(song, album)
        list_album_work(require_global_database_sessions()[0], [album])
    _save_album_details(saved, discovery_modules)

    # Not typed in (a no, an empty answer, the automation): left for the
    # owner's pending questions rather than forgotten
    # (a guess left unticked waits already, with what was guessed)
    guessed = [song for song, _ in [*album_guesses, *swapped_finds, *cover_finds, *soundtrack_guesses]]
    missing = [song for song, album, _ in found.values() if album is None]
    questions = {song.id: Question("albums", [song.id], f"{song.artist.name} - {song.title}",
                                   "No source found its album - what is it?", saves="album", typed=True)
                 for song in missing if not any(song is other for other in guessed)}
    if missing and ask_yes_no(f"Unable to find {len(missing)} album names. Would you like to fill them up manually?",
                              later=list(questions.values())):
        for song in missing:
            album = ask_typed(f"{song.artist.name} - {song.title}", "New album name (Put nothing to cancel): ")
            if album:
                edit_db_entry(song, "album", album)
                saved.append((song, None))
            else:
                leave_for_later([questions.get(song.id)])

    # Done, found or not - but a guess nobody answered waits for the owner
    # (the lists left it in the pending questions)
    waiting = {song.id for song in guessed if not song.album} if unattended_now() else set()
    mark_done("albums", [song.id for song in looked_at if song.id not in waiting])
    # Only the songs that got an album: a run that saved nothing asked about "the changes" too
    changed = list({id(song): song for song, _ in saved}.values())
    if changed and ask_yes_no("Do you want to edit some of the changes manually?"):
        edit_songs_menu(changed)

    submit_global_database_session()



