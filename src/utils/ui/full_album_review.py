"""Manage database -> "Find full albums": one ticked list of songs that may
really be whole albums (utils/database/full_album_candidates.py), then one
question about taking "(Full Album)" out of the marked titles, then one about
remembering the unticked ones."""

from utils.ui.prompts import ask_yes_no, leave_for_later, tick_items

from config.constants import FULL_ALBUM_MIN_DURATION_S, SONG_KIND_FULL_ALBUM
from utils.database.database_sessions import open_and_set_global_database_sessions, submit_global_database_session
from utils.database.files_index import long_song_files
from utils.database.full_album_candidates import FullAlbumCandidate, find_full_album_candidates, unmarked_video_ids
from utils.database.song_artists import song_artist_label
from utils.database.song_kinds import set_song_kind
from utils.database.datatables import Song
from utils.database.done_checks import Question, done_ids, mark_done
from utils.database.video_durations import video_durations
from utils.common.output import escape, review_header, show


def _describe(candidate: FullAlbumCandidate) -> str:
    song = candidate.song
    album = f"  album: {song.album}" if song.album else ""
    return f"{song_artist_label(song)} - {song.title}  ({', '.join(candidate.reasons)}){album}"


def review_full_albums() -> int:
    """Returns how many songs were marked as full albums."""
    music_session, _ = open_and_set_global_database_sessions()
    file_durations = long_song_files(FULL_ALBUM_MIN_DURATION_S)
    show("Asking YouTube how long the songs' videos are...")
    video_durations_by_id = video_durations(music_session, unmarked_video_ids(music_session))
    if video_durations_by_id is None:
        show("[yellow]YouTube's API isn't set up (YOUTUBE_API_KEY) or didn't answer - "
              "only titles and library files are checked.[/yellow]")
    checked = done_ids("full_albums")
    candidates = find_full_album_candidates(music_session, file_durations, video_durations_by_id, checked)
    # The songs with nothing to ask about are done (checks.db) - only once
    # YouTube told how long their videos are
    if video_durations_by_id is not None:
        asked = {c.song.id for c in candidates}
        mark_done("full_albums", [song_id for (song_id,) in music_session.query(Song.id).filter(Song.kind.is_(None))
                                  if song_id not in checked and song_id not in asked])
    if not candidates:
        submit_global_database_session()
        show("No songs look like full albums.")
        return 0

    review_header(f"REVIEW: {len(candidates)} song(s) may be whole albums",
                  f"Pre-selected: the title says so. Recordings over {FULL_ALBUM_MIN_DURATION_S // 60} min "
                  "may also be mixes or live sets - tick only real albums.")
    marked = tick_items("Select the full albums (space toggles, enter confirms):", candidates, _describe,
                        checked=lambda c: c.title_says_so, rule="full_albums",
                        facts=lambda c: {"title_says_so": c.title_says_so,
                                         "minutes": round(max(c.file_duration_s or 0, c.video_duration_s or 0) / 60, 1)
                                         if c.file_duration_s or c.video_duration_s else None})
    def later(c):  # left for the owner's pending questions, asked again by this step from there
        return Question("full_albums", [c.song.id], _describe(c), "Is it a whole album in one recording?")

    if marked is None:
        leave_for_later(map(later, candidates))
        submit_global_database_session()
        show("Aborted, nothing marked.")
        return 0

    renames = [c for c in marked if c.cleaned_title != c.song.title]
    if renames:
        show("\nTitles with the full-album words taken out:")
        for c in renames:
            show(f"  [red]{escape(c.song.title)}[/red] -> [green]{escape(c.cleaned_title)}[/green]")
        if ask_yes_no(f"Change these {len(renames)} title(s)?", rule="full_albums",
                      about=f"{len(renames)} title(s) without the full-album words"):
            for c in renames:
                c.song.title = c.cleaned_title

    filed = set_song_kind([c.song for c in marked], SONG_KIND_FULL_ALBUM)
    submit_global_database_session()
    for song in filed:
        show(f'  [cyan]{escape(song_artist_label(song))}[/cyan] - "{escape(song.title)}" had no album - '
              f'filed under "{escape(song.album)}".')

    skipped = [c.song.id for c in candidates if c not in marked]
    if skipped and ask_yes_no(f"Remember the {len(skipped)} unselected song(s) as not albums, so they aren't proposed again?",
                              later=[later(c) for c in candidates if c not in marked]):
        mark_done("full_albums", skipped)
        show(f"Remembered {len(skipped)} song(s).")
    submit_global_database_session()

    show(f"Marked {len(marked)} song(s) as full albums.")
    return len(marked)
