"""Manage database -> "Fetch albums" and "Fill incomplete albums" (a Run all
step), and the album requests of "Resolve new requests": an album's whole
tracklist looked up (discoveries_manager.discover_album_tracks(), Settings ->
Discovery modules -> "Album tracklists"), its songs music.db has put on it in
order, the ones it lacks added through the import (run_import_batch()), each
at its place. What changes is asked in one checkbox list for every album of
the run (rule "album_tracks", off by default: unattended nothing is added).
The plan itself: utils/database/album_tracks.py."""

import questionary

from config.constants import ALBUM_TYPE_COMPILATION, DONE_CHECK_ALBUM, SPELL_CHECKED_TRACKLIST_MODULE
from utils.common.output import ok, review_header, say, warn
from utils.common.text_utils import looks_like_compilation
from utils.database.album_tracks import (
    ON_ALBUM,
    TO_ADD,
    TO_ALBUM,
    album_ids,
    find_album_row,
    incomplete_albums,
    is_compilation,
    new_song_entry,
    place_added_song,
    plan_album,
    put_on_album,
    save_track_genres,
    song_count,
    tracklist_fits,
    update_album_row,
)
from utils.database.database_sessions import require_global_database_sessions, submit_global_database_session
from utils.database.datatables import Song
from utils.database.fetch_data_settings import load_max_songs_per_fetch
from utils.discoveries.discovery_settings import TRACKLISTS
from utils.database.done_checks import Question, done_ids, mark_done
from utils.ui.prompts import stop_requested, tick_items


def _modules():
    from utils.discoveries.discoveries_manager import load_discovery_modules
    modules = load_discovery_modules(TRACKLISTS)
    if not modules:
        warn('No album tracklist module is enabled (Settings -> Discovery modules -> "Album tracklists").')
    return modules


def _place(track) -> str:
    number = track.track_number if track.track_number is not None else "?"
    return f"{track.disc_number}-{number}" if track.disc_number else f"{number}"


def _change_label(change) -> str:
    plan, item = change
    head = f"{plan.artist_name} - {plan.album_title}, track {_place(item.track)}: "
    if item.state == TO_ADD:
        return head + f"add \"{item.track.title}\"" + (f" as a cover of {item.covered}" if item.covered else "")
    if item.state == TO_ALBUM:
        return head + f"put #{item.song.id} \"{item.song.title}\" on the album (now: {item.song.album or 'no album'})"
    old = f"{item.song.disc_number}-{item.song.track_number}" if item.song.disc_number else item.song.track_number
    return head + f"#{item.song.id} \"{item.song.title}\" already on the album, set its track number (now {old or 'none'})"


def _facts(change) -> dict:
    plan, item = change
    return {"new_song": item.state == TO_ADD, "album_songs": sum(t.state == ON_ALBUM for t in plan.tracks),
            "total_tracks": plan.match.total_tracks, "may_be_compilation": may_be_compilation(plan)}


def may_be_compilation(plan) -> bool:
    """The album's title reads like a compilation's and at most one song of it
    is in the database: MusicBrainz types many a plain "album" ("The Reader's
    Digest Favourites From The Classics": 21 songs added for one, 2026-12-25).
    With more songs the owner keeps the album ("Mellow Gold")."""
    return (looks_like_compilation(plan.album_title) or looks_like_compilation(plan.match.album)) and (
        len(plan.of_state(ON_ALBUM)) <= 1)


def _show_plan(plan) -> None:
    say(f"\n{plan.artist_name} - {plan.album_title}: {plan.match.total_tracks} track(s) "
        f"({plan.match.source})")
    for item in plan.tracks:
        song = f" = #{item.song.id}" if item.song is not None else ""
        say(f"    {_place(item.track):>5}. {item.track.title}{song} [{item.state}]")
    if plan.other_artists:
        say(f"    Left out, by other artists: {', '.join(t.title for t in plan.other_artists)}")


def _save_album_genres(session, plan) -> None:
    """The genres the tracklist gives the songs on the album already
    (committed with the album's total)."""
    if saved := save_track_genres(session, plan, [(item.track, item.song) for item in plan.of_state(ON_ALBUM)]):
        say(f"    genre saved for {saved} song(s) from the tracklist ({plan.match.source})")


def _later(change):
    """An album whose change was left unticked: its question waits in the
    owner's pending questions, asked again by Fill incomplete albums once
    "asked again" there."""
    plan, _ = change
    if plan.album is None:
        return None
    return Question("incomplete_albums", [plan.album.id], f"{plan.artist_name} - {plan.album_title}",
                    "Fill in this album from its tracklist?" + (
                        " Its title reads like a compilation's: fill it with \"Fetch albums\" if it is an album of "
                        "its own, else dismiss this." if may_be_compilation(plan) else ""), DONE_CHECK_ALBUM)


def review_and_apply(plans: list, later=None, hold: str | None = None) -> list:
    """One checkbox list of every plan's changes (all ticked but the held
    ones), then the ticked ones: songs put on their albums, tracks added
    through one import. Commits. Returns the plans something was ticked for.
    `later`, `hold`: tick_items()' (the albums of changes left unticked; the
    fact that leaves a change to the owner)."""
    changes = [(plan, item) for plan in plans for item in plan.changes]
    if not changes:
        return []
    held = list(dict.fromkeys(f"{p.artist_name} - {p.album_title}" for p, _ in changes if hold and may_be_compilation(p)))
    review_header("ALBUM TRACKS", "Songs of the database put on the album at the tracklist's place, the tracks "
                                  "it lacks added as new songs.",
                  *(["May be compilations, so not ticked: " + "; ".join(held)] if held else []))
    picked = tick_items("Which should be done? (space toggles, enter confirms)", changes, _change_label,
                        checked=True, rule="album_tracks", facts=_facts, later=later, hold=hold)
    if not picked:
        say("Nothing done.")
        return []
    entries = []
    for plan, item in picked:
        if item.state == TO_ADD:
            entries.append((plan, item, new_song_entry(plan, item.track, item.covered)))
        else:
            put_on_album(item.song, plan.album_title, item.track)
    session, _ = require_global_database_sessions()
    for plan in dict.fromkeys(plan for plan, _ in picked):
        save_track_genres(session, plan, [(item.track, item.song) for p, item in picked
                                          if p is plan and item.state == TO_ALBUM])
    submit_global_database_session()
    if entries:
        from utils.discoveries.import_engine import run_import_batch
        say(f"\nAdding {len(entries)} track(s)...")
        added = {song.id for song in run_import_batch([entry for _, _, entry in entries])}
        session, _ = require_global_database_sessions()
        # Spelt as MusicBrainz has them: spell check would only ask it again
        mark_done("spell_check", [entry.song_id for plan, _, entry in entries
                                  if entry.song_id in added and plan.match.source == SPELL_CHECKED_TRACKLIST_MODULE])
        for plan, item, entry in entries:
            song = session.get(Song, entry.song_id) if entry.song_id is not None else None
            if song is not None:
                # The automation log names the added song by the ticked change (prompts.Taken)
                item.song = song
                place_added_song(song, plan, item.track)
                save_track_genres(session, plan, [(item.track, song)])
        submit_global_database_session()
        left_out = [entry.label for _, _, entry in entries if entry.song_id is None]
        if left_out:
            warn(f"{len(left_out)} track(s) weren't added: " + "; ".join(left_out))
    # A new album row (the import made it) gets the tracklist's total too
    session, _ = require_global_database_sessions()
    done = list(dict.fromkeys(plan for plan, _ in picked))
    for plan in done:
        if plan.album is None:
            from utils.discoveries.import_engine import find_matching_artist
            plan.album = find_album_row(session, find_matching_artist(plan.artist_name, session), plan.album_title)
            update_album_row(plan.album, plan.match)
    submit_global_database_session()
    ok(f"{len(picked)} change(s) made.")
    return done


def fetch_album(artist_name: str, album_title: str, ids: dict | None = None) -> list[int] | None:
    """Look up the album's tracklist and offer its changes. The album's song
    ids afterwards; None when no module found the tracklist."""
    from utils.discoveries.discoveries_manager import discover_album_tracks
    from utils.discoveries.import_engine import find_matching_artist
    modules = _modules()
    if not modules:
        return None
    session, _ = require_global_database_sessions()
    artist = find_matching_artist(artist_name, session)
    album = find_album_row(session, artist, album_title)
    search = discover_album_tracks(artist.name if artist else artist_name, album.title if album else album_title,
                                   modules, {**(ids or {}), **album_ids(album, artist)},
                                   fits=tracklist_fits(session, artist, album_title, album))
    if search.match is None:
        warn(f"No tracklist found for {artist_name} - {album_title}"
             + (" (a source couldn't be asked - try again later)." if search.failed else "."))
        return None
    plan = plan_album(session, artist, album_title, search.match, album)
    update_album_row(album, search.match)
    submit_global_database_session()
    if search.match.album_type == ALBUM_TYPE_COMPILATION:
        warn(f"{album_title} is a compilation (MusicBrainz): the songs added from it get it as their album.")
    _save_album_genres(session, plan)
    submit_global_database_session()
    if artist is None:
        plan.artist_name = artist_name
    _show_plan(plan)
    if not plan.changes:
        ok("The database has the whole album already.")
    review_and_apply([plan])
    album = plan.album or find_album_row(session, find_matching_artist(plan.artist_name, session), plan.album_title)
    if album is None:
        return []
    return [song.id for song in session.query(Song).filter(Song.album_id == album.id)]


def fetch_albums() -> None:
    """Manage database -> "Fetch albums": an artist and an album typed, one
    after another, until an empty artist."""
    while True:
        artist = (questionary.text("Artist (empty = back):").ask() or "").strip()
        if not artist:
            return
        album = (questionary.text("Album:").ask() or "").strip()
        if album:
            fetch_album(artist, album)


def fill_incomplete_albums() -> None:
    """Manage database -> "Fill incomplete albums", a Run all step: every
    album with fewer songs than its total (or no total yet), up to Settings ->
    "Max songs to process per fetch" albums, those with most songs first;
    each looked up once ("incomplete_albums" in checks.db), found or not -
    but one whose changes nobody answered is asked again."""
    session, _ = require_global_database_sessions()
    skip = done_ids("incomplete_albums", DONE_CHECK_ALBUM)
    albums = incomplete_albums(session, skip)[:load_max_songs_per_fetch()]
    if not albums:
        say("No album to fill in.")
        return
    fill_albums(albums)


def fill_albums(albums: list) -> dict:
    """These album rows looked up and their changes offered in one list
    (`mdcli album fill` too). {album id: its plan, or None when no module has
    the tracklist}; one a source couldn't be asked about, or that wasn't
    reached, isn't in it. Commits."""
    from utils.discoveries.discoveries_manager import discover_album_tracks
    modules = _modules()
    if not modules:
        return {}
    session, _ = require_global_database_sessions()
    plans, looked = [], {}
    for i, album in enumerate(albums, 1):
        if stop_requested():
            break
        say(f"[{i}/{len(albums)}] {album.artist.name} - {album.title} ({song_count(session, album)} song(s))")
        search = discover_album_tracks(album.artist.name, album.title, modules, album_ids(album),
                                       fits=tracklist_fits(session, album.artist, album.title, album))
        if search.match is None:
            if not search.failed:
                looked[album.id] = None
            continue
        plan = looked[album.id] = plan_album(session, album.artist, album.title, search.match, album)
        update_album_row(album, search.match)
        if is_compilation(album) or search.match.album_type == ALBUM_TYPE_COMPILATION:
            say("    A compilation (MusicBrainz) - its songs keep the albums they came out on.")
            continue
        _save_album_genres(session, plan)
        if plan.changes:
            plans.append(plan)
    # Every album looked at is done: one whose changes nobody took waits in
    # the pending questions (review_and_apply()'s `later`), which done_ids()
    # counts too. Holding back the ones with changes unattended had a rule's
    # taken albums looked up again on every run (2026-12-11)
    mark_done("incomplete_albums", list(looked), DONE_CHECK_ALBUM)
    submit_global_database_session()  # the totals
    if not plans:
        say("Nothing to add.")
        return looked
    review_and_apply(plans, later=_later, hold="may_be_compilation")
    submit_global_database_session()  # the questions left for later
    return looked
