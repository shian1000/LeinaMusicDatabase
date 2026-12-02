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
from utils.database.datatables import Artist, Song, artist_categories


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
              "synonyms": artist.synonyms, "songs": count_artist_songs(session, artist.id),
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
               "version", "covered_title", "translated")
_CLEARABLE = {"album", "genre", "other_titles", "title_latin", "youtube", "music_video", "spotify", "version",
              "covered_title"}


def _snapshot(session, song) -> dict:
    return song_json(session, song)


def _changes(before: dict, after: dict) -> dict:
    return {key: {"before": before[key], "after": after[key]} for key in after if before.get(key) != after[key]}


def _set_value(session, song: Song, field: str, value, clear: bool, label: str | None, original) -> None:
    from utils.common.version_names import read_version
    from utils.database.albums import clear_song_albums
    from utils.database.covers import is_marked_cover, set_cover_translated, set_covered_title
    from utils.database.database_management import edit_db_entry
    from utils.database.genres import known_genre_spellings, set_song_genre
    from utils.database.latin_names import set_latin_form
    from utils.database.other_titles import set_other_titles, split_other_titles
    from utils.database.versions import set_version
    from utils.discoveries.discovery_modules.spotify_fetcher import normalize_spotify_url
    from utils.youtube.manage_youtube_playlists import extract_video_id

    if clear and field not in _CLEARABLE:
        raise CliError(f"{field} can't be cleared (the editor can't either)", code="bad_arguments")
    if not clear and value is None:
        raise CliError(f"give a value for {field}, or --clear", code="bad_arguments")
    if field in _EDITOR_FIELDS:
        if clear:  # album only
            clear_song_albums([song])
        elif not edit_db_entry(song, _EDITOR_FIELDS[field], value):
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
        reading = read_version(song.title)
        try:
            set_version([song], value, label, song.original if original is None else original or None)
        except ValueError as exc:
            raise CliError(str(exc), code="bad_value") from exc
        if reading:  # the title loses the marker, as in the editor
            song.title = reading.title
    elif field == "covered_title":
        set_covered_title([song], None if clear or value == "-" else value)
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


ARTIST_FIELDS = ("origin", "name_latin", "synonyms")


def artist_set(artist_id, field: str, value=None, clear: bool = False) -> dict:
    from utils.common.artist_credits import split_synonyms
    from utils.database.database_management import edit_db_entry
    from utils.database.database_sessions import submit_global_database_session
    from utils.database.latin_names import set_latin_form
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
