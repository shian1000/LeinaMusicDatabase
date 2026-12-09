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
from utils.common.debug import flog
from utils.database.album_tracks import (
    ON_ALBUM,
    TO_ADD,
    TO_ALBUM,
    album_ids,
    find_album_row,
    incomplete_albums,
    is_another_release,
    is_compilation,
    new_song_entry,
    place_added_song,
    plan_album,
    put_on_album,
    save_track_genres,
    song_count,
    update_album_row,
)
from utils.database.database_sessions import require_global_database_sessions, submit_global_database_session
from utils.database.datatables import Song
from utils.database.fetch_data_settings import load_max_songs_per_fetch
from utils.discoveries.discovery_settings import TRACKLISTS
from utils.database.done_checks import Question, done_ids, mark_done
from utils.ui.prompts import stop_requested, tick_items, unattended_now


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
    head = (f"{plan.artist_name} - {plan.album_title}"
            + (f" [{UNSURE_NOTE}]" if plan.unsure else "") + f", track {_place(item.track)}: ")
    if item.state == TO_ADD:
        return head + f"add \"{item.track.title}\""
    if item.state == TO_ALBUM:
        return head + f"put #{item.song.id} \"{item.song.title}\" on the album (now: {item.song.album or 'no album'})"
    old = f"{item.song.disc_number}-{item.song.track_number}" if item.song.disc_number else item.song.track_number
    return head + f"#{item.song.id} \"{item.song.title}\" already on the album, set its track number (now {old or 'none'})"


def _facts(change) -> dict | None:
    """None for another release's change: no rule of the owner's takes it."""
    plan, item = change
    if plan.unsure:
        return None
    return {"new_song": item.state == TO_ADD, "album_songs": sum(t.state == ON_ALBUM for t in plan.tracks),
            "total_tracks": plan.match.total_tracks}


def _show_plan(plan) -> None:
    say(f"\n{plan.artist_name} - {plan.album_title}: {plan.match.total_tracks} track(s) "
        f"({plan.match.source})")
    if plan.unsure:
        warn(f"    {UNSURE_NOTE} - nothing ticked")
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


UNSURE_NOTE = "the tracklist has none of the album's songs: another release?"


def _offer_unsure(session, plan) -> bool:
    """Whether the tracklist is another release's (is_another_release()): then
    its changes are offered unticked, the album row left as it is until one
    is taken (review_and_apply())."""
    plan.unsure = is_another_release(session, plan)
    if plan.unsure:
        flog(f"[Album tracks] the tracklist found for '{plan.artist_name} - {plan.album_title}' "
             f"({plan.match.album}, {plan.match.source}) has none of its songs - offered unticked")
    return plan.unsure


def _later(change):
    """An album whose change was left unticked: its question waits in the
    owner's pending questions, asked again by Fill incomplete albums once
    "asked again" there."""
    plan, _ = change
    if plan.album is None:
        return None
    return Question("incomplete_albums", [plan.album.id], f"{plan.artist_name} - {plan.album_title}",
                    "Fill in this album from its tracklist?", DONE_CHECK_ALBUM)


def review_and_apply(plans: list, later=None) -> list:
    """One checkbox list of every plan's changes (all ticked), then the ticked
    ones: songs put on their albums, tracks added through one import. Commits.
    Returns the plans something was ticked for. `later`: tick_items()' (the
    albums of changes left unticked)."""
    changes = [(plan, item) for plan in plans for item in plan.changes]
    if not changes:
        return []
    review_header("ALBUM TRACKS", "Songs of the database put on the album at the tracklist's place, the tracks "
                                  "it lacks added as new songs.")
    picked = tick_items("Which should be done? (space toggles, enter confirms)", changes, _change_label,
                        checked=lambda change: not change[0].unsure, rule="album_tracks", facts=_facts,
                        later=later)
    if not picked:
        say("Nothing done.")
        return []
    entries = []
    for plan, item in picked:
        if item.state == TO_ADD:
            entries.append((plan, item, new_song_entry(plan, item.track)))
        else:
            put_on_album(item.song, plan.album_title, item.track)
    session, _ = require_global_database_sessions()
    for plan in dict.fromkeys(plan for plan, _ in picked):
        if plan.unsure and plan.album is not None:
            update_album_row(plan.album, plan.match)  # taken: the owner's release after all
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
                                   modules, {**(ids or {}), **album_ids(album, artist)})
    if search.match is None:
        warn(f"No tracklist found for {artist_name} - {album_title}"
             + (" (a source couldn't be asked - try again later)." if search.failed else "."))
        return None
    plan = plan_album(session, artist, album_title, search.match, album)
    if not _offer_unsure(session, plan):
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
    from utils.discoveries.discoveries_manager import discover_album_tracks
    modules = _modules()
    if not modules:
        return
    session, _ = require_global_database_sessions()
    skip = done_ids("incomplete_albums", DONE_CHECK_ALBUM)
    albums = incomplete_albums(session, skip)[:load_max_songs_per_fetch()]
    if not albums:
        say("No album to fill in.")
        return
    plans, looked = [], []
    for i, album in enumerate(albums, 1):
        if stop_requested():
            break
        say(f"[{i}/{len(albums)}] {album.artist.name} - {album.title} ({song_count(session, album)} song(s))")
        search = discover_album_tracks(album.artist.name, album.title, modules, album_ids(album))
        if search.match is None:
            if not search.failed:
                looked.append(album.id)
            continue
        looked.append(album.id)
        plan = plan_album(session, album.artist, album.title, search.match, album)
        if _offer_unsure(session, plan):
            say(f"    {UNSURE_NOTE} - offered unticked")
        else:
            update_album_row(album, search.match)
        if is_compilation(album) or search.match.album_type == ALBUM_TYPE_COMPILATION:
            say("    A compilation (MusicBrainz) - its songs keep the albums they came out on.")
            continue
        _save_album_genres(session, plan)
        if plan.changes:
            plans.append(plan)
    # Unattended, nothing is added (the rule is off by default): those albums
    # wait in the pending questions (review_and_apply())
    waiting = {plan.album.id for plan in plans if plan.album is not None} if unattended_now() else set()
    mark_done("incomplete_albums", [album_id for album_id in looked if album_id not in waiting], DONE_CHECK_ALBUM)
    submit_global_database_session()  # the totals
    if not plans:
        say("Nothing to add.")
        return
    review_and_apply(plans, later=_later)
    submit_global_database_session()  # the questions left for later
