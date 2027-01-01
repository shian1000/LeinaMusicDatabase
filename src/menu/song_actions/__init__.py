from googleapiclient.errors import HttpError
import questionary
from utils.ui.prompts import ask_yes_no
from utils.ui.menu_utils import execute_menu_item
from utils.common.debug import slog
from menu.song_actions.copy_songs_from_storage import copy_songs_from_storage
from menu.song_actions.edit_songs import edit_songs_menu
from utils.database.database_getter import extract_db_object_info
from utils.database.datatables import song_categories
from config.constants import NO_VIDEO_SENTINEL
from utils.database.done_checks import forget
from utils.youtube.manage_youtube_playlists import YouTubeLoginError, create_yt_playlist, extract_video_id
from utils.ui.display_utils import display_songs, display_song_links
from utils.ui.artist_change import change_songs_artist, swap_titles_and_artist_names
from utils.database.tags_management import add_tag_to_song
from utils.database.database_sessions import submit_global_database_session
from utils.database.database_management import delete_db_entry
from utils.discoveries.discovery_modules.spotify_fetcher import normalize_spotify_url
from utils.ui.genre_review import set_genre_of_songs
from utils.ui.lyrics_review import lyrics_of_songs
from utils.ui.trim_review import tracklists_of_songs, trims_of_songs
from utils.ui.cover_review import set_covered_artist_of_songs, set_covered_title_of_songs, tick_translated
from utils.ui.version_review import set_version_of_songs
from utils.ui.project_review import set_project_of_songs
from utils.ui.song_kind_prompt import set_kind_of_songs
from utils.ui.song_delete_review import merge_instead_of_deleting, reject_requests_before_deleting

def remove_check_protection(songs_objects):
    """Every clean-up and lookup looks at these songs again (checks.db)."""
    forget([song.id for song in songs_objects])
    submit_global_database_session()
    print(f"{len(songs_objects)} song(s) will be looked at again by every clean-up and lookup.")

def make_yt_playlist_menu(songs_objects):
    print("About to create a playlist with these songs:")
    display_songs(songs_objects)
    playlist_name = input("Enter playlist name: ")
    try:
        create_yt_playlist(songs_objects, playlist_name)
    except HttpError as exc:
        # e.g. "Project ... has been deleted" - .secrets/client_secret.json
        # is from a Google Cloud project that's gone
        print(f"YouTube refused: {exc.reason}")
        print("If it's about the project or credentials: put a Desktop-app OAuth client from the "
              "current Google Cloud project into .secrets/client_secret.json and try again.")
    except YouTubeLoginError as exc:
        print(exc)

def add_tags_menu(song_objects):
    tag = input("What tag do you wish to add to these songs? ").strip()
    if not tag:
        print("Aborted - a tag can't be empty")
        return
    failed = [song for song in song_objects if not add_tag_to_song(song, tag)]
    submit_global_database_session()
    print(f"Added '{tag}' to {len(song_objects) - len(failed)} song(s)")
    for song in failed:
        print(f"  Not added to: {song.artist.name} - {song.title}")


def report_no_yt_video(songs_objects):
    print("About to mark these songs as having no YouTube video:")
    display_songs(songs_objects)
    for song in songs_objects:
        song.youtube_video_id = NO_VIDEO_SENTINEL
    submit_global_database_session()
    print(f"Marked {len(songs_objects)} song(s) with \"{NO_VIDEO_SENTINEL}\" (confirmed no YouTube video).")


def set_youtube_link(songs_objects):
    """Store a YouTube video on the selected songs by hand - for a video
    YouTube's anonymous search never returns (age-restricted, or a title
    like "3some" its filter hides). Playlists and Years' YouTube date lookup
    use a stored video instead of searching."""
    _set_link(songs_objects, "youtube_video_id", "a YouTube link", "YouTube video link",
              extract_video_id, "a YouTube video link", "YouTube video {}")


def set_music_video_link(songs_objects):
    """Store the song's music video (official clip) by hand, apart from the
    YouTube link above - only a link Leina Radio offers to open, never played
    or searched for (Song.music_video_youtube_id)."""
    _set_link(songs_objects, "music_video_youtube_id", "a music video link", "YouTube link of the music video",
              extract_video_id, "a YouTube video link", "music video {}")


def set_spotify_link(songs_objects):
    """Store a Spotify album/track page on the selected songs, for a release
    Spotify's search never surfaces - "Fill missing data -> Years" then reads
    the year straight off it."""
    _set_link(songs_objects, "spotify_url", "a Spotify link", "Spotify album or track link",
              normalize_spotify_url, "a Spotify album or track link", "{}")


def _set_link(songs_objects, field: str, what: str, asked: str, parse, kind: str, done: str) -> None:
    """Ask for a link, `parse` it (None = not `kind`) and store it in the
    songs' `field`; `done` shows the stored value."""
    print(f"About to set {what} for these songs:")
    display_songs(songs_objects)
    url = input(f"{asked} (put nothing to cancel): ").strip()
    if not url:
        print("Aborted")
        return
    value = parse(url)
    if value is None:
        print(f"'{url}' isn't {kind}, nothing changed.")
        return
    for song in songs_objects:
        setattr(song, field, value)
    submit_global_database_session()
    print(f"Set {done.format(value)} on {len(songs_objects)} song(s).")


# Link kind -> the Song attribute holding it, for "Remove links".
_SONG_LINK_FIELDS = {
    "YouTube": "youtube_video_id",
    "Music video": "music_video_youtube_id",
    "Spotify": "spotify_url",
}


def remove_links_from_songs(songs_objects):
    choice = questionary.select(
        "Which links do you want to remove?",
        choices=["All links", *_SONG_LINK_FIELDS, "Cancel"],
    ).ask()
    if choice in (None, "Cancel"):
        print("Aborted")
        return
    kinds = list(_SONG_LINK_FIELDS) if choice == "All links" else [choice]
    label = " and ".join(kinds)

    print(f"About to remove the {label} link(s) from these songs:")
    display_songs(songs_objects)
    confirmation = ask_yes_no(f"Remove the {label} link(s) from {len(songs_objects)} song(s)?")
    if not confirmation:
        print("Aborted")
        return

    for kind in kinds:
        field = _SONG_LINK_FIELDS[kind]
        removed_count = 0
        for song in songs_objects:
            if getattr(song, field):
                setattr(song, field, None)
                removed_count += 1
        print(f"Removed the {kind} link from {removed_count} song(s).")

    submit_global_database_session()


def remove_songs_from_database(songs_objects):
    print("About to delete these songs from the database:")
    display_songs(songs_objects)
    remaining = merge_instead_of_deleting(songs_objects)
    if remaining is None:
        print("Aborted")
        return
    if not remaining:
        submit_global_database_session()
        return
    if len(remaining) < len(songs_objects):
        display_songs(remaining)
    confirmation = ask_yes_no(f"Are you sure you want to delete {len(remaining)} song(s)???")
    if not confirmation:
        # The merges chosen above stay
        submit_global_database_session()
        print("Aborted")
        return

    if not reject_requests_before_deleting(remaining):
        return
    songs_objects = remaining
    for song in songs_objects:
        delete_db_entry(song)

    submit_global_database_session()
    print(f"Deleted {len(songs_objects)} song(s).")


def song_actions(songs_objects):
    slog(songs_objects)
    songs_list = extract_db_object_info(songs_objects, f"{song_categories[1]}, {song_categories[0]}")
    slog(songs_list)

    action_map = {
        "Edit": lambda: edit_songs_menu(songs_objects),
        "Show links": lambda: display_song_links(songs_objects),
        "Add tags": lambda: add_tags_menu(songs_objects),
        "Copy songs from local storage": lambda: copy_songs_from_storage(songs_list),
        "Make YT playlist": lambda: make_yt_playlist_menu(songs_objects),
        "Remove check protection": lambda: remove_check_protection(songs_objects),
        "Report no YouTube video": lambda: report_no_yt_video(songs_objects),
        "Set YouTube link": lambda: set_youtube_link(songs_objects),
        "Set music video link": lambda: set_music_video_link(songs_objects),
        "Set Spotify link": lambda: set_spotify_link(songs_objects),
        "Set genre": lambda: set_genre_of_songs(songs_objects),
        "Lyrics": lambda: lyrics_of_songs(songs_objects),
        "Start and end of recordings": lambda: trims_of_songs(songs_objects),
        "Songs inside a recording": lambda: tracklists_of_songs(songs_objects),
        "Song or full album": lambda: set_kind_of_songs(songs_objects),
        "Set project": lambda: set_project_of_songs(songs_objects),
        "Set covered artist": lambda: set_covered_artist_of_songs(songs_objects),
        "Set covered title": lambda: set_covered_title_of_songs(songs_objects),
        "Set translated cover": lambda: tick_translated(songs_objects),
        "Set version": lambda: set_version_of_songs(songs_objects),
        "Change artist": lambda: change_songs_artist(songs_objects),
        "Swap title and artist names": lambda: swap_titles_and_artist_names(songs_objects),
        "Remove links": lambda: remove_links_from_songs(songs_objects),
        "Remove from the database": lambda: remove_songs_from_database(songs_objects)
    }


    execute_menu_item("What do you want to do with these songs?", action_map, exit_label="Nothing", one_time=True,
                      clear=False)