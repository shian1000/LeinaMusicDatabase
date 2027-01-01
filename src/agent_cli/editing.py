"""mdcli song / artist / share: Manual management's editor and Song / Artist
actions without the menus, through the same functions (edit_db_entry(),
set_primary_artist(), set_song_kind(), set_covered_artist(), merge_songs(),
add_additional_video(), delete_db_entry(), ...). Every change answers with
what it was before and after. Where the menu asks something on the way, the
command takes it as an option and fails, listing what it could be, when it
isn't given (several artists of one name, a song used in playlists or asked
for by Leina Radio)."""

from agent_cli.context import CliError, database
from config.constants import ADDITIONAL_VIDEO_MANUAL, NO_VIDEO_SENTINEL, SONG_KIND_FULL_ALBUM, VERSION_KINDS
from utils.database.datatables import Artist, Project, Song, artist_categories


# ==================== reading ====================

def _artist_brief(artist) -> dict | None:
    return {"id": artist.id, "name": artist.name} if artist is not None else None


def song_json(session, song: Song) -> dict:
    from utils.common.cover_names import title_with_cover
    from utils.common.project_names import song_project_name
    from utils.database.additional_videos import additional_video_ids
    from utils.database.song_artists import additional_artist_role, additional_artists, song_artist_label

    return {
        "id": song.id, "title": song.title, "artist": _artist_brief(song.artist),
        "additional_artists": [{"id": a.id, "name": a.name, "role": additional_artist_role(song, a)}
                               for a in additional_artists(song)],
        "shown_as": f"{song_artist_label(song)} - {title_with_cover(song)}",
        "album": song.album, "album_id": song.album_id, "track_number": song.track_number,
        "disc_number": song.disc_number, "year": song.year, "language": song.language, "genre": song.genre,
        "kind": song.kind, "title_latin": song.title_latin, "other_titles": song.other_titles,
        "youtube_video_id": song.youtube_video_id, "additional_videos": additional_video_ids(session, song.id),
        "music_video_youtube_id": song.music_video_youtube_id, "spotify_url": song.spotify_url,
        "covered_artist": _artist_brief(song.covered_artist), "covered_title": song.covered_title,
        "cover_translated": bool(song.cover_translated),
        "version": {"kind": song.version_kind, "label": song.version_label, "of": song.version_of},
        "project": song_project_name(song),
    }


def artist_json(session, artist: Artist, songs: bool = True) -> dict:
    from utils.database.song_artists import count_artist_songs

    result = {"id": artist.id, "name": artist.name, "name_latin": artist.name_latin, "origin": artist.origin,
              "synonyms": artist.synonyms, "showcase_hidden": bool(artist.showcase_hidden),
              "songs": count_artist_songs(session, artist.id),
              "covered_by": session.query(Song).filter(Song.covered_artist_id == artist.id).count()}
    if songs:
        result["own_songs"] = [{"id": s.id, "title": s.title} for s in
                               session.query(Song).filter(Song.artist_id == artist.id).order_by(Song.title)]
    return result


def _song(session, song_id) -> Song:
    song = session.get(Song, int(song_id))
    if song is None:
        raise CliError(f"no song #{song_id}", code="not_found")
    return song


def _artist(session, artist_id) -> Artist:
    artist = session.get(Artist, int(artist_id))
    if artist is None:
        raise CliError(f"no artist #{artist_id}", code="not_found")
    return artist


def song_show(song_id) -> dict:
    with database(write=False) as session:
        return {"song": song_json(session, _song(session, song_id))}


def song_find(words: list[str], limit: int = 50) -> dict:
    """Song search as the editor's ("name": every word in the artist or the
    title, other titles and Latin forms counted)."""
    from utils.database.database_getter import get_songs_from_db_session
    from utils.database.datatables import search_only_categories

    query = " ".join(w for w in words if w).strip()
    if not query:
        raise CliError("nothing to search for", code="bad_arguments")
    with database(write=False) as session:
        found = get_songs_from_db_session(search_only_categories[0], query)
        return {"query": query, "count": len(found),
                "songs": [song_json(session, s) for s in found[:limit]]}


def artist_show(artist_id) -> dict:
    with database(write=False) as session:
        return {"artist": artist_json(session, _artist(session, artist_id))}


def artist_find(name: str, limit: int = 50) -> dict:
    from utils.database.artist_reassignment import artists_named
    from utils.database.database_getter import get_artists_from_db_session

    with database(write=False) as session:
        exact = artists_named(session, name)
        found = get_artists_from_db_session(artist_categories[0], name)
        return {"query": name, "exact": [artist_json(session, a, songs=False) for a in exact],
                "found": [artist_json(session, a, songs=False) for a in found[:limit]], "count": len(found)}


# ==================== songs ====================

# mdcli field -> the editor's category for edit_db_entry()
_EDITOR_FIELDS = {"title": "title", "album": "album", "year": "year", "language": "language"}
SONG_FIELDS = (*_EDITOR_FIELDS, "genre", "other_titles", "title_latin", "youtube", "music_video", "spotify",
               "version", "covered_title", "translated", "project", "track_number", "disc_number")
_CLEARABLE = {"album", "year", "genre", "other_titles", "title_latin", "youtube", "music_video", "spotify", "version",
              "covered_title", "project", "track_number", "disc_number"}


def _snapshot(session, song) -> dict:
    return song_json(session, song)


def _changes(before: dict, after: dict) -> dict:
    return {key: {"before": before[key], "after": after[key]} for key in after if before.get(key) != after[key]}


def _set_value(session, song: Song, field: str, value, clear: bool, label: str | None, original) -> None:
    from utils.common.version_names import read_version
    from utils.database.covers import is_marked_cover, set_cover_translated, set_covered_title
    from utils.database.database_management import edit_db_entry
    from utils.database.genres import known_genre_spellings, set_song_genre
    from utils.database.latin_names import set_latin_form
    from utils.database.other_titles import set_other_titles, split_other_titles
    from utils.database.projects import project_named, set_song_project
    from utils.database.versions import set_version
    from utils.discoveries.discovery_modules.spotify_fetcher import normalize_spotify_url
    from utils.youtube.manage_youtube_playlists import extract_video_id

    if clear and field not in _CLEARABLE:
        raise CliError(f"{field} can't be cleared (the editor can't either)", code="bad_arguments")
    if not clear and value is None:
        raise CliError(f"give a value for {field}, or --clear", code="bad_arguments")
    if field in _EDITOR_FIELDS:
        if not edit_db_entry(song, _EDITOR_FIELDS[field], None if clear else value):
            raise CliError(f"{field} {value!r} not stored (see the message above)", code="bad_value")
    elif field == "genre":
        set_song_genre(session, song, "" if clear else value, known_genre_spellings(session, exclude=song))
    elif field == "other_titles":
        set_other_titles(song, [] if clear else split_other_titles(value))
    elif field == "title_latin":
        set_latin_form(song, None if clear else value)
    elif field in ("youtube", "music_video"):
        column = "youtube_video_id" if field == "youtube" else "music_video_youtube_id"
        if clear:
            video_id = None
        elif field == "youtube" and value.strip() == NO_VIDEO_SENTINEL:
            video_id = NO_VIDEO_SENTINEL  # Song actions -> "Report no YouTube video"
        else:
            video_id = extract_video_id(value.strip())
            if video_id is None:
                raise CliError(f"{value!r} isn't a YouTube video link", code="bad_value")
        setattr(song, column, video_id)
    elif field == "spotify":
        url = None if clear else normalize_spotify_url(value.strip())
        if not clear and url is None:
            raise CliError(f"{value!r} isn't a Spotify album or track link", code="bad_value")
        song.spotify_url = url
    elif field == "version":
        if clear or value == "-":
            set_version([song], None)
            return
        if value not in VERSION_KINDS:
            raise CliError(f"version: one of {', '.join(VERSION_KINDS)} (or --clear)", code="bad_value")
        title, reading = song.title, read_version(song.title)
        try:
            set_version([song], value, label, song.original if original is None else original or None)
        except ValueError as exc:
            raise CliError(str(exc), code="bad_value") from exc
        if reading and song.title == title:  # the title loses the marker, as in the editor (the label in set_version())
            song.title = reading.title
    elif field == "covered_title":
        set_covered_title([song], None if clear or value == "-" else value)
    elif field == "project":
        project = None if clear else project_named(session, value)
        if project is None and not clear:
            raise CliError(f'no project "{value}" - add it in the menu first', code="not_found",
                           projects=sorted(name for name, in session.query(Project.name)))
        set_song_project([song], project)
    elif field in ("track_number", "disc_number"):
        if not clear and not song.album:
            raise CliError("the song is on no album - set its album first", code="bad_value")
        if not clear and not (value.isascii() and value.isdigit() and int(value) > 0):
            raise CliError(f"{field}: a number from 1, got {value!r}", code="bad_value")
        setattr(song, field, None if clear else int(value))
    elif field == "translated":
        if not is_marked_cover(song):
            raise CliError("not marked as a cover - set its covered artist or title first", code="bad_value")
        if str(value).lower() not in ("yes", "no", "true", "false", "1", "0"):
            raise CliError("translated: yes or no", code="bad_value")
        set_cover_translated([song], str(value).lower() in ("yes", "true", "1"))
    else:
        raise CliError(f"no field {field!r}; one of {', '.join(SONG_FIELDS)}", code="bad_arguments")


def song_set(song_id, field: str, value=None, clear: bool = False, label: str | None = None,
             original_id=None) -> dict:
    from utils.database.database_sessions import submit_global_database_session

    with database(write=True) as session:
        song = _song(session, song_id)
        original = None
        if original_id is not None:
            original = False if str(original_id).lower() == "none" else _song(session, original_id)
        before = _snapshot(session, song)
        _set_value(session, song, field, value, clear, label, original)
        submit_global_database_session()
        return {"song_id": song.id, "changes": _changes(before, _snapshot(session, song))}


def _target_artist(session, name: str | None, artist_id, new: bool) -> tuple[Artist, bool]:
    """The artist the song goes to: by id, a new one of `name`, or the one
    artist going by `name` (artists_named(): its name or Latin form, after
    normalize()) - several or none fail, listing what there is."""
    from utils.database.artist_reassignment import artists_named
    from utils.database.database_getter import get_artists_from_db_session

    if artist_id is not None:
        return _artist(session, artist_id), False
    name = (name or "").strip()
    if not name:
        raise CliError("give the artist's name, or --id", code="bad_arguments")
    if new:
        return Artist(name=name), True
    exact = artists_named(session, name)
    if len(exact) == 1:
        return exact[0], False
    if exact:
        raise CliError(f'several artists go by "{name}" - pick one with --id, or --new for another',
                       code="ambiguous", candidates=[artist_json(session, a, songs=False) for a in exact])
    similar = get_artists_from_db_session(artist_categories[0], name)[:10]
    raise CliError(f'no artist called "{name}" - --new to add one, or --id', code="not_found",
                   similar=[artist_json(session, a, songs=False) for a in similar])


def _emptied(session, old: Artist, heir: Artist, what: str | None) -> str | None:
    """offer_removing_emptied() answered: the old artist left without songs is
    kept (the menu's cancel), merged into `heir` or deleted."""
    from utils.database.artist_reassignment import is_unused, remove_unused_artist

    if old is None or heir is None or old.id == heir.id or not is_unused(session, old):
        return None
    what = what or "keep"
    if what != "keep":
        remove_unused_artist(session, old, heir, keep_names=what == "merge")
    return what


def song_artist(song_id, name: str | None, artist_id=None, new: bool = False, old_artist_role: str | None = None,
                emptied: str | None = None) -> dict:
    """The editor's "artist": credit the song to another artist (never
    renaming the shared row) - change_songs_artist() with its questions
    given as options."""
    from utils.database.artist_reassignment import set_primary_artist
    from utils.database.database_management import add_db_entry
    from utils.database.database_sessions import submit_global_database_session
    from utils.database.song_artists import additional_artist_role

    with database(write=True) as session:
        song = _song(session, song_id)
        target, is_new = _target_artist(session, name, artist_id, new)
        if not is_new and target.id == song.artist_id:
            raise CliError(f'"{song.title}" already is by "{target.name}"', code="nothing_to_do")
        keep_old_as = None
        if not is_new and additional_artist_role(song, target):
            if old_artist_role not in ("main", "feat", "none"):
                raise CliError(f'"{target.name}" is already on the song ({additional_artist_role(song, target)}) - '
                               f'say what "{song.artist.name}" becomes: --old-artist-role main|feat|none',
                               code="needs_answer")
            keep_old_as = None if old_artist_role == "none" else old_artist_role
        if is_new:
            target = add_db_entry(target)
        before = _snapshot(session, song)
        old = song.artist
        set_primary_artist(session, song, target, keep_old_as)
        removed = _emptied(session, old, target, emptied)
        submit_global_database_session()
        return {"song_id": song.id, "new_artist": is_new, "artist": _artist_brief(target),
                "changes": _changes(before, _snapshot(session, song)),
                **({"old_artist": {**_artist_brief(old), "left_without_songs": removed}} if removed else {})}


def song_kind(song_id, kind: str) -> dict:
    from utils.database.database_sessions import submit_global_database_session
    from utils.database.song_kinds import set_song_kind

    kinds = {"song": None, "full_album": SONG_KIND_FULL_ALBUM}
    if kind not in kinds:
        raise CliError("kind: song or full_album", code="bad_arguments")
    with database(write=True) as session:
        song = _song(session, song_id)
        before = _snapshot(session, song)
        set_song_kind([song], kinds[kind])
        submit_global_database_session()
        return {"song_id": song.id, "changes": _changes(before, _snapshot(session, song))}


def song_cover(song_id, artist: str | None = None, none: bool = False, title: str | None = None,
               translated: str | None = None) -> dict:
    """Song actions -> "Set covered artist" / "Set covered title" /
    "Set translated cover"."""
    from utils.database.covers import artist_named, set_cover_translated, set_covered_artist, set_covered_title
    from utils.database.database_sessions import submit_global_database_session

    if artist is None and not none and title is None and translated is None:
        raise CliError("give --artist, --none, --title or --translated", code="bad_arguments")
    with database(write=True) as session:
        song = _song(session, song_id)
        before = _snapshot(session, song)
        try:
            if none:
                set_covered_artist([song], None)
            elif artist is not None:
                covered = _artist(session, artist) if str(artist).isdigit() else artist_named(session, artist)
                set_covered_artist([song], covered)
            if title is not None:
                set_covered_title([song], None if title in ("", "-") else title)
            if translated is not None:
                set_cover_translated([song], translated == "yes")
        except ValueError as exc:
            session.rollback()
            raise CliError(str(exc), code="bad_value") from exc
        submit_global_database_session()
        return {"song_id": song.id, "changes": _changes(before, _snapshot(session, song))}


def song_add_video(song_id, video: str) -> dict:
    from utils.database.additional_videos import add_additional_video, song_for_video
    from utils.database.database_sessions import submit_global_database_session
    from utils.youtube.manage_youtube_playlists import extract_video_id

    video_id = extract_video_id(video.strip())
    if video_id is None:
        raise CliError(f"{video!r} isn't a YouTube video link", code="bad_value")
    with database(write=True) as session:
        song = _song(session, song_id)
        before = _snapshot(session, song)
        if not add_additional_video(session, song, video_id, ADDITIONAL_VIDEO_MANUAL):
            owner = song_for_video(session, video_id)
            raise CliError(f"{video_id} not added: " + (f"it is song #{owner.id}'s video already" if owner is not None
                                                         else "not a video id"), code="nothing_to_do")
        submit_global_database_session()
        return {"song_id": song.id, "video_id": video_id, "changes": _changes(before, _snapshot(session, song))}


def song_merge(dropped_id, kept_id) -> dict:
    """merge_songs(): `dropped` folded into `kept` - its empty fields filled
    from the dropped song, references moved."""
    from utils.database.database_sessions import submit_global_database_session
    from utils.database.song_duplicates import merge_songs

    if int(dropped_id) == int(kept_id):
        raise CliError("a song can't be merged into itself", code="bad_arguments")
    with database(write=True) as session:
        dropped, kept = _song(session, dropped_id), _song(session, kept_id)
        dropped_was = _snapshot(session, dropped)
        before = _snapshot(session, kept)
        merge_songs(session, kept, dropped)
        submit_global_database_session()
        return {"kept_id": kept.id, "dropped": dropped_was, "changes": _changes(before, _snapshot(session, kept))}


def song_delete(song_id, requests: str | None = None, anyway: bool = False) -> dict:
    """The editor's delete: a song used in playlists, moods, the library or
    Leina Radio's requests is refused unless `anyway` (merge it instead:
    `song merge`, candidates listed); one Leina Radio asked for needs
    `requests` - "reject" (Leina Radio won't ask again) or "keep" (its track
    stays outside the database for good)."""
    from utils.database.database_management import delete_db_entry
    from utils.database.database_sessions import submit_global_database_session
    from utils.database.song_duplicates import merge_candidates
    from utils.database.song_references import song_uses
    from utils.ui.song_delete_review import SongsToDelete, reject_requests_before_deleting

    with database(write=True) as session:
        song = _song(session, song_id)
        uses = song_uses(song.id)
        used = {"playlists": uses.playlists, "moods": uses.moods, "library_files": uses.files,
                "leina_radio_requests": uses.requests}
        if uses and not anyway:
            raise CliError("the song is used - deleting leaves them without it; merge it into its duplicate instead "
                           "(song merge), or --anyway", code="in_use", uses=used,
                           merge_candidates=[song_json(session, c) for c in merge_candidates(session, song)])
        if uses.requests and requests not in ("reject", "keep"):
            raise CliError("Leina Radio asked for this song: --requests reject (it won't ask again) or keep (its "
                           "track stays outside the database for good)", code="needs_answer", uses=used)
        deleted = song_json(session, song)
        to_delete = SongsToDelete([song], [song.id] if requests == "reject" and uses.requests else [])
        if not reject_requests_before_deleting(to_delete):
            raise CliError("decisions.json can't be written - nothing deleted", code="inbox_file")
        delete_db_entry(song)
        submit_global_database_session()
        return {"deleted": deleted, "uses": used, "requests_rejected": bool(to_delete.reject_requests)}


# ==================== albums ====================

def album_fill(album_id, followups_file: str | None = None) -> dict:
    """Manage database -> "Fill incomplete albums" for this one album, done
    before or not. Its list of changes (rule "album_tracks") is answered from
    `followups_file`, else takes what the menu ticks: all of them, or none on
    an album that may be a compilation - which then waits in the pending
    questions, as after the menu's."""
    from agent_cli.context import nobody_asked
    from utils.database.album_tracks import is_compilation
    from utils.database.datatables import Album
    from utils.ui.album_tracks_review import fill_albums

    followups = _followups(followups_file)
    with database(write=True) as session:
        album = session.get(Album, int(album_id))
        if album is None:
            raise CliError(f"no album #{album_id}", code="not_found")
        if album.artist is None or is_compilation(album):
            raise CliError(f'"{album.title}" is a compilation or an album of several artists - never filled in, its '
                           "songs keep the albums they came out on", code="compilation")
        with nobody_asked(followups, ("split_artists", "album_tracks")) as script:
            looked = fill_albums([album])
        plan = looked.get(album.id)
        if plan is None:
            raise CliError("no tracklist found" if looked else
                           "no tracklist source could be asked (or none is on in Settings) - try again later",
                           code="not_found" if looked else "lookup_failed", **_question_log(script))
        session.refresh(album)
        return {"album": {"id": album.id, "title": album.title, "artist": _artist_brief(album.artist),
                          "type": album.type, "year": album.year, "total_tracks": album.total_tracks},
                "source": plan.match.source,
                # `was`: before the command; `song`: as it is now, None = not added
                "tracks": [{"disc": item.track.disc_number, "track": item.track.track_number,
                            "title": item.track.title, "was": item.state,
                            "song": item.song and {key: value for key, value in song_json(session, item.song).items()
                                                   if key in ("id", "title", "album", "track_number", "disc_number")}}
                           for item in plan.tracks],
                "other_artists": [track.title for track in plan.other_artists], **_question_log(script)}


# ==================== library files ====================

def file_song(file_id, song_id=None, change: bool = False) -> dict:
    """A file of the library index (files.db) and the song it is; `change`:
    pinned to `song_id` - None = to no song - by link_file_to_song(), so no
    later index puts another there."""
    from utils.database.files_index import LibraryFile, ensure_files_db, files_db_session, link_file_to_song

    def described(session) -> dict:
        with files_db_session(ensure_files_db()) as files:
            row = files.get(LibraryFile, int(file_id))
            if row is None:
                raise CliError(f"no library file #{file_id} (song trim <song id> lists a song's files)",
                               code="not_found")
            song = session.get(Song, row.song_id) if row.song_id is not None else None
            return {"id": row.id, "path": row.path, "tag_artist": row.artist, "tag_title": row.title,
                    "duration_s": row.duration_s, "match_source": row.match_source,
                    "song": song and {"id": song.id, "title": song.title, "artist": _artist_brief(song.artist)}}

    with database(write=change) as session:
        before = described(session)
        if not change:
            return {"file": before}
        link_file_to_song(before["path"], _song(session, song_id).id if song_id is not None else None)
        after = described(session)
        return {"file": after, "changes": _changes(before, after)}


# ==================== artists ====================

def artist_rename(artist_id, new_name: str, anyway: bool = False, merge_into=None) -> dict:
    """Artist actions -> Edit -> artist name (all its songs): onto a name
    another artist has, refused unless `anyway` (two artists of one name) or
    `merge_into` (that artist's id: merged, as the editor offers)."""
    from utils.database.artist_reassignment import artists_named
    from utils.database.database_management import edit_db_entry, merge_artists_in_db
    from utils.database.database_sessions import submit_global_database_session

    new_name = (new_name or "").strip()
    if not new_name:
        raise CliError("give the new name", code="bad_arguments")
    with database(write=True) as session:
        artist = _artist(session, artist_id)
        before = artist_json(session, artist, songs=False)
        if merge_into is not None:
            twin = _artist(session, merge_into)
            if twin.id == artist.id:
                raise CliError("an artist can't be merged into itself", code="bad_arguments")
            merge_artists_in_db(artist, twin)
            submit_global_database_session()
            return {"merged": before, "into": artist_json(session, twin, songs=False)}
        twins = artists_named(session, new_name, exclude=artist)
        if twins and not anyway:
            raise CliError(f'another artist is called "{new_name}" - --merge-into its id, or --anyway',
                           code="ambiguous", candidates=[artist_json(session, a, songs=False) for a in twins])
        if not edit_db_entry(artist, artist_categories[0], new_name):
            raise CliError("not renamed (see the message above)", code="bad_value")
        submit_global_database_session()
        after = artist_json(session, artist, songs=False)
        return {"artist_id": artist.id, "changes": _changes(before, after),
                **({"latin_form_kept": artist.name_latin} if artist.name_latin else {})}


# showcase_hidden: 1 / 0 - kept off Leina Radio's showcase (the owner's decision, utils/database/showcase.py)
ARTIST_FIELDS = ("origin", "name_latin", "synonyms", "showcase_hidden")


def artist_set(artist_id, field: str, value=None, clear: bool = False) -> dict:
    from utils.common.artist_credits import split_synonyms
    from utils.database.database_management import edit_db_entry
    from utils.database.database_sessions import submit_global_database_session
    from utils.database.latin_names import set_latin_form
    from utils.database.showcase import set_showcase_hidden
    from utils.database.song_artists import set_artist_synonyms

    if field not in ARTIST_FIELDS:
        raise CliError(f"no field {field!r}; one of {', '.join(ARTIST_FIELDS)} (rename: artist rename)",
                       code="bad_arguments")
    if not clear and value is None:
        raise CliError(f"give a value for {field}, or --clear", code="bad_arguments")
    with database(write=True) as session:
        artist = _artist(session, artist_id)
        before = artist_json(session, artist, songs=False)
        if field == "origin":
            if clear:
                raise CliError("origin can't be cleared (the editor can't either)", code="bad_arguments")
            if not edit_db_entry(artist, artist_categories[1], value):
                raise CliError("not stored (see the message above)", code="bad_value")
        elif field == "name_latin":
            set_latin_form(artist, None if clear else value)
        elif field == "showcase_hidden":
            if clear or value not in ("0", "1"):
                raise CliError("showcase_hidden is 1 (kept off) or 0", code="bad_arguments")
            set_showcase_hidden([artist], value == "1")
        else:
            set_artist_synonyms(artist, [] if clear else split_synonyms(value))
        submit_global_database_session()
        return {"artist_id": artist.id, "changes": _changes(before, artist_json(session, artist, songs=False))}


def artist_delete(artist_id) -> dict:
    from menu.song_actions.edit_songs import HAS_SONGS_HINT
    from utils.database.database_management import ArtistHasSongsError, delete_db_entry
    from utils.database.database_sessions import submit_global_database_session

    with database(write=True) as session:
        artist = _artist(session, artist_id)
        deleted = artist_json(session, artist, songs=False)
        try:
            delete_db_entry(artist)
        except ArtistHasSongsError as exc:
            raise CliError(f"not deleted: {exc}. {HAS_SONGS_HINT}", code="in_use") from exc
        submit_global_database_session()
        return {"deleted": deleted}


# ==================== sharing ====================

def share_submit() -> dict:
    """Settings -> Server -> "Submit database for sharing"."""
    from utils.database.moods import apply_global_mood_changes_quietly
    from utils.database.sharing import SharingUnavailableError, share_databases

    with database(write=True):
        applied = apply_global_mood_changes_quietly()
        try:
            published = share_databases()
        except SharingUnavailableError as exc:
            raise CliError(f"Not shared: {exc}", code="sharing_unavailable") from exc
        return {"global_mood_changes_applied": len(applied), "shared": [str(p) for p in published]}


def share_publish(force: bool = False) -> dict:
    """Settings -> Server -> "Public database on GitHub" -> "Publish now":
    the phones' global mood changes applied first, as the menu does, then
    public_database.publish(). Unchanged catalog: status "unchanged", nothing
    uploaded - `force` publishes anyway (the menu's "Publish it anyway?")."""
    from utils.database import public_database
    from utils.database.moods import apply_global_mood_changes_quietly

    missing = public_database.missing_setup()
    if missing:
        raise CliError(f"Not set up yet: {' and '.join(missing)} missing in .env (Settings -> Server -> Public "
                       f"database on GitHub -> How to set it up)", code="not_set_up", missing=missing)
    with database(write=True):
        applied = apply_global_mood_changes_quietly()
        result = public_database.publish(force=force)
        answer = {"status": result.status, "message": result.message, "url": result.url,
                  "global_mood_changes_applied": len(applied)}
        if result.status in (public_database.FAILED, public_database.SKIPPED):
            raise CliError(f"Not published: {result.message}", code="publish_failed", **answer)
        if result.status == public_database.UNCHANGED:
            answer["hint"] = "nothing uploaded - --force publishes anyway"
        return answer


# ==================== artist split, song credits, videos, adding ====================

def _candidate_json(candidate) -> dict:
    proposal = candidate.proposal
    return {"artist": _artist_brief(candidate.artist), "main": list(proposal.main), "feat": list(proposal.feat),
            "existing": {name: artist.id for name, artist in candidate.existing.items()},
            "songs": candidate.song_count, "preselected": bool(candidate.preselected)}


def artist_split(artist_ids: list, apply: bool = False) -> dict:
    """Manage database -> "Split joined artist names" for the artists given:
    find_split_candidates() for them (as the menu proposes them), and with
    `apply` apply_artist_split() to each - the songs moved onto the parts
    (existing artists reused, new ones made), the joined artist deleted once
    unused. Without `apply` only the proposals."""
    from utils.database.artist_splitting import apply_artist_split, find_split_candidates
    from utils.database.database_sessions import submit_global_database_session

    with database(write=apply) as session:
        artists = [_artist(session, artist_id) for artist_id in dict.fromkeys(int(i) for i in artist_ids)]
        candidates = find_split_candidates(session, artists)
        proposed = {c.artist.id for c in candidates}
        result = {"candidates": [_candidate_json(c) for c in candidates],
                  "not_proposed": [_artist_brief(a) for a in artists if a.id not in proposed], "applied": apply}
        if not apply:
            return result
        created, split = {}, []
        for candidate in candidates:
            joined = _artist_brief(candidate.artist)
            parts = apply_artist_split(session, candidate, created)
            split.append({"artist": joined, "into": [_artist_brief(a) for a in parts],
                          # kept off Leina Radio's showcase like the joined artist (Manage database -> "Artists
                          # kept off Leina Radio's showcase" shows them again)
                          "showcase_hidden": [_artist_brief(a) for a in candidate.showcase_inherited or []]})
        submit_global_database_session()
        result["split"] = split
        return result


ROLES = ("main", "feat")


def song_feat(song_id, action: str, name: str | None = None, artist_id=None, role: str = "feat",
              new: bool = False) -> dict:
    """The editor's "additional artists": `add` credits an artist (by name -
    the one going by it, `new` for a new one - or `artist_id`) as `role`
    (main = co-artist, feat = guest; an artist already credited gets the
    role changed), `remove` drops one (the artist row stays)."""
    from config.constants import ADDITIONAL_ARTIST_ROLE_FEAT, ADDITIONAL_ARTIST_ROLE_MAIN
    from utils.database.database_management import add_db_entry
    from utils.database.database_sessions import submit_global_database_session
    from utils.database.song_artists import (
        add_additional_artist,
        additional_artist_role,
        remove_additional_artist,
        set_additional_artist_role,
    )

    if action not in ("add", "remove"):
        raise CliError("song feat <id> add|remove", code="bad_arguments")
    if role not in ROLES:
        raise CliError(f"--role {'|'.join(ROLES)}", code="bad_arguments")
    if action == "remove" and new:
        raise CliError("--new only adds", code="bad_arguments")
    wanted_role = {"main": ADDITIONAL_ARTIST_ROLE_MAIN, "feat": ADDITIONAL_ARTIST_ROLE_FEAT}[role]
    with database(write=True) as session:
        song = _song(session, song_id)
        target, is_new = _target_artist(session, name, artist_id, new)
        before = _snapshot(session, song)
        try:
            if action == "remove":
                remove_additional_artist(song, target)
            elif not is_new and additional_artist_role(song, target):
                if additional_artist_role(song, target) == wanted_role:
                    raise CliError(f'"{target.name}" is credited as {wanted_role} already', code="nothing_to_do")
                set_additional_artist_role(song, target, wanted_role)
            else:
                if is_new:
                    target = add_db_entry(target)
                add_additional_artist(song, target, wanted_role)
        except ValueError as exc:
            session.rollback()
            raise CliError(str(exc), code="bad_value") from exc
        submit_global_database_session()
        return {"song_id": song.id, "artist": _artist_brief(target), "new_artist": is_new,
                "changes": _changes(before, _snapshot(session, song))}


def song_remove_video(song_id, video: str) -> dict:
    """An additional YouTube video taken off the song (drop_additional_videos(),
    as the review does with a video found wrong for it). Not the song's own
    link - `song set <id> youtube` changes or clears that."""
    from utils.database.additional_videos import additional_video_ids, drop_additional_videos
    from utils.database.database_sessions import submit_global_database_session
    from utils.youtube.manage_youtube_playlists import extract_video_id

    video_id = extract_video_id(video.strip())
    if video_id is None:
        raise CliError(f"{video!r} isn't a YouTube video link", code="bad_value")
    with database(write=True) as session:
        song = _song(session, song_id)
        if video_id == song.youtube_video_id:
            raise CliError(f"{video_id} is the song's own link - song set {song.id} youtube <other> (or --clear)",
                           code="bad_arguments")
        if video_id not in additional_video_ids(session, song.id):
            raise CliError(f"{video_id} isn't an additional video of song #{song.id}", code="not_found",
                           additional_videos=additional_video_ids(session, song.id))
        before = _snapshot(session, song)
        drop_additional_videos(session, [video_id], song.id)
        submit_global_database_session()
        return {"song_id": song.id, "video_id": video_id, "changes": _changes(before, _snapshot(session, song))}


def _followups(path: str | None) -> list | None:
    if not path:
        return None
    from agent_cli.request_review import read_answers
    return read_answers(path).get("followups")


def _question_log(script) -> dict:
    return {"followups": script.log, "taken_by_rules": [{"step": s, "item": i} for s, i in script.taken]}


def song_add(artist: str, title: str, youtube: str | None = None, kind: str | None = None,
             followups_file: str | None = None, artist_id: str | None = None) -> dict:
    """A song added the way the review adds an approved request: one entry
    through run_import_batch() (the artist found or made, a similar song or
    artist asked about, joined names offered for splitting), names as typed -
    no cleanup, as for any name typed by hand. Its questions are answered
    from `followups_file` (the answers file's "followups" format), else as
    `requests answer` answers them; all are in the output."""
    from config.constants import LANGUAGE_UNKNOWN
    from utils.common.song_entry import SongEntry
    from utils.database.additional_videos import song_for_video
    from utils.database.database_sessions import submit_global_database_session
    from utils.database.video_durations import video_durations
    from utils.discoveries import import_engine
    from utils.youtube.manage_youtube_playlists import extract_video_id
    from agent_cli.context import nobody_asked
    from agent_cli.request_review import given_artist_id

    artist, title = (artist or "").strip(), (title or "").strip()
    if not artist or not title:
        raise CliError("give --artist and --title", code="bad_arguments")
    if kind not in (None, "song", "full_album"):
        raise CliError("--kind song|full_album", code="bad_arguments")
    video_id = None
    if youtube:
        video_id = extract_video_id(youtube.strip())
        if video_id is None:
            raise CliError(f"{youtube!r} isn't a YouTube video link", code="bad_value")
    followups = _followups(followups_file)
    with database(write=True) as session:
        if video_id and (owner := song_for_video(session, video_id)) is not None:
            raise CliError(f"{video_id} is song #{owner.id}'s video already", code="in_use",
                           song=song_json(session, owner))
        entry = SongEntry({"artist_name": artist, "title": title, "feat_artists": [], "album": None, "year": None,
                           "language": LANGUAGE_UNKNOWN, "origin": None, "youtube_video_id": video_id})
        if kind == "full_album":
            entry["full_album"] = True
        entry.typed = True
        entry.artist_id = given_artist_id(session, artist_id)
        if video_id:
            entry.duration_s = (video_durations(session, [video_id], commit=False) or {}).get(video_id)
        with nobody_asked(followups, ("split_artists",)) as script:
            result = import_engine.run_import_batch([entry])
        submit_global_database_session()
        log = _question_log(script)
        if entry.song_id is None:
            raise CliError("the import left it out (its summary on stderr says why)", code="left_out", **log)
        song = _song(session, entry.song_id)
        return {"song_id": song.id, "new_song": song.id in [s.id for s in result], "song": song_json(session, song),
                **log}


def _recording_key(video: str | None, file_id: int | None) -> tuple[str, str]:
    from musicdatabase_core.lyrics_timing import RECORDING_SERVER, RECORDING_YOUTUBE
    from utils.youtube.manage_youtube_playlists import extract_video_id
    if (video is None) == (file_id is None):
        raise CliError("give one of --video / --file", code="bad_arguments")
    if video is None:
        return RECORDING_SERVER, str(file_id)
    video_id = extract_video_id(video.strip())
    if video_id is None:
        raise CliError(f"{video!r} isn't a YouTube video link", code="bad_value")
    return RECORDING_YOUTUBE, video_id


def _recording_of(recordings: list[dict], key: tuple, song_id: int) -> dict:
    for recording in recordings:
        if (recording["kind"], recording["id"]) == key:
            return recording
    raise CliError(f"{' '.join(key)} isn't a recording of song #{song_id}", code="not_found", recordings=recordings)


def song_tracks(song_id, video: str | None = None, file_id: int | None = None, list_file: str | None = None,
                clear: bool = False, replaceable: bool = False) -> dict:
    """The songs inside one of the song's recordings (recording_tracklists.py).
    Without --video / --file: every recording's. --set: replace the whole list
    with a text file's; --clear: none. Set here = the owner's: a list from
    Leina Radio never replaces it, unless `replaceable`."""
    from utils.database.database_sessions import submit_global_database_session
    from utils.database.recording_tracklists import (
        keep_song_ids,
        parse_tracklist,
        recording_tracklist,
        store_tracklist,
    )
    from utils.database.recording_trims import format_ms, song_recordings

    def recordings_json(session, song):
        result = []
        for r in song_recordings(session, song):
            stored = recording_tracklist(session, r["kind"], r["id"])
            tracks = [{"start": format_ms(t["start_ms"]), **t} for t in stored["tracks"]]
            result.append({"kind": r["kind"], "id": r["id"], "what": r["what"], **stored, "tracks": tracks,
                           "without_song": sum(t["song_id"] is None for t in tracks)})
        return result

    if not (list_file or clear):
        if replaceable:
            raise CliError("--replaceable goes with --set / --clear", code="bad_arguments")
        with database(write=False) as session:
            song = _song(session, song_id)
            recordings = recordings_json(session, song)
            if video is not None or file_id is not None:
                recordings = [_recording_of(recordings, _recording_key(video, file_id), song.id)]
            return {"song_id": song.id, "recordings": recordings}
    if list_file and clear:
        raise CliError("--clear takes no --set", code="bad_arguments")
    key = _recording_key(video, file_id)
    tracks = []
    if list_file:
        try:
            with open(list_file, encoding="utf-8") as file:
                tracks = parse_tracklist(file.read())
        except (OSError, UnicodeDecodeError) as exc:
            raise CliError(f"{list_file}: can't be read ({exc})", code="bad_value") from exc
        if not tracks:
            raise CliError(f"{list_file}: no line has a time and a song", code="bad_value")
    with database(write=True) as session:
        song = _song(session, song_id)
        before = _recording_of(recordings_json(session, song), key, song.id)
        try:
            store_tracklist(session, *key, keep_song_ids(tracks, before["tracks"]), replaceable=replaceable)
        except ValueError as exc:
            raise CliError(str(exc), code="bad_value") from exc
        submit_global_database_session()
        return {"song_id": song.id, "recording": _recording_of(recordings_json(session, song), key, song.id),
                "before": before}


def song_trim(song_id, video: str | None = None, file_id: int | None = None, start: str | None = None,
              end: str | None = None, clear: bool = False) -> dict:
    """Where the music of one of the song's recordings starts and ends
    (recording_trims.py). Without --video / --file: the song's recordings and
    their trims. --start / --end: a time ("3:45.5", "-" = none, left out =
    unchanged); --clear: no trim. Set here = the owner's: a trim from Leina
    Radio never replaces it (a cleared one too)."""
    from utils.database.database_sessions import submit_global_database_session
    from utils.database.recording_trims import format_ms, parse_ms, song_recordings, store_trim

    def recordings_json(session, song):
        return [{**r, "start": format_ms(r["start_ms"]), "end": format_ms(r["end_ms"])}
                for r in song_recordings(session, song)]

    if video is None and file_id is None and start is None and end is None and not clear:
        with database(write=False) as session:
            song = _song(session, song_id)
            return {"song_id": song.id, "recordings": recordings_json(session, song)}
    key = _recording_key(video, file_id)
    if clear and (start is not None or end is not None):
        raise CliError("--clear takes no --start / --end", code="bad_arguments")
    with database(write=True) as session:
        song = _song(session, song_id)
        current = _recording_of(recordings_json(session, song), key, song.id)
        times = {}
        for name, text in (("start_ms", start), ("end_ms", end)):
            try:
                times[name] = None if clear or text == "-" else current[name] if text is None else parse_ms(text)
            except ValueError as exc:
                raise CliError(str(exc), code="bad_value") from exc
        try:
            store_trim(session, *key, times["start_ms"], times["end_ms"])
        except ValueError as exc:
            raise CliError(str(exc), code="bad_value") from exc
        submit_global_database_session()
        return {"song_id": song.id, "recording": _recording_of(recordings_json(session, song), key, song.id),
                "before": {"start": current["start"], "end": current["end"]}}
