"""mdcli requests ...: Manage database -> "Resolve new requests" without the
menu. The cases, their checks and the answers offered come from the review
itself (utils/ui/inbox_request_review.py - its choice lists, mapped to
stable keys), the answers go through the same functions it calls, in its
order: dead links, found links, field corrections, whole albums to fetch
(each looked up and its tracks offered in a list the followups answer - rule
"album_tracks"), songs to add (the approved ones through one import, then
the missing albums / years for them), the request files moved,
last the requested songs deleted since."""

import json
import unicodedata
from pathlib import Path

from rich.text import Text

from agent_cli.context import CliError, database, followup, nobody_asked
from config.constants import INBOX_CHECK_MAX_AGE_HOURS
from utils.common.decision_log import plain
from utils.common.song_entry import NEW_ARTIST
from utils.database import inbox_field_corrections as fc
from utils.database import inbox_requests as ir
from utils.database.inbox_album_requests import reject_album_request
from utils.database.inbox_found_links import REJECTED as WRONG_VIDEO
from utils.database.inbox_found_links import apply_found_link_decision
from utils.database.inbox_song_requests import RequestLookups, VideoCheck, settle_as_song
from utils.database.song_request_case import full_album_offer
from utils.database.song_request_rejections import (
    deleted_song_requests,
    reject_deleted_song_request,
    reject_song_request,
)
from utils.ui import inbox_request_review as review
from utils.youtube.manage_youtube_playlists import extract_video_id

SKIP = "skip"
DESCRIPTION_SHOWN = 600  # characters of a video's description in `requests list`


def _plain(markup: str) -> str:
    return Text.from_markup(markup).plain


def _files(case) -> list[str]:
    return sorted({r.file_name for r in case.reports if r.file_name})


def _song(song) -> dict | None:
    if song is None:
        return None
    from utils.common.cover_names import title_with_cover
    from utils.database.song_artists import song_artist_label
    return {"id": song.id, "artist": song_artist_label(song), "title": song.title,
            "shown_as": f"{song_artist_label(song)} - {title_with_cover(song)}",
            "youtube_video_id": song.youtube_video_id}


def case_id(kind: str, case) -> str:
    """A case's id across runs: the key its answer is saved under in
    decisions.json (a dead link's prefixed "dead:")."""
    if kind == "dead_link":
        return f"dead:{case.key}"
    if kind == "deleted_song_request":
        return f"deleted:{case.case.key}"
    return case.key


class _ByCaseId(dict):
    """Answers by case id, compared in NFC: an id typed in composed Hangul
    ("song:john park 존박|falling mv") is the listed one, whose Hangul may be
    stored decomposed into jamo (song_key() keeps the names as sent; it is
    also the id saved in decisions.json, so it isn't changed)."""

    def __setitem__(self, key, value):
        super().__setitem__(_nfc(key), value)

    def __contains__(self, key):
        return super().__contains__(_nfc(key))

    def get(self, key, default=None):
        return super().get(_nfc(key), default)


def _nfc(case_id: str) -> str:
    return unicodedata.normalize("NFC", case_id)


def _option(key: str, label: str, value, /, **params) -> dict:
    return {"key": key, "label": label, "value": value, **({"params": params} if params else {})}


def _options_json(options: list) -> list[dict]:
    return [{k: v for k, v in {**o, "preselected": i == 0}.items() if k != "value"} for i, o in enumerate(options)]


# ==================== links ====================

def _may_keep_main(case) -> bool:
    """Whether the reported link may stay the song's main one."""
    return bool(case.dead_video_id and case.song.youtube_video_id == case.dead_video_id
                and case.dead_still_plays is not False)


def _several_params(case) -> dict:
    together = ir.videos_correct_together(case)
    keep = _may_keep_main(case)
    return {"videos": f"those of {together} that are correct" + (" (default: both)" if len(together) == 2 else ""),
            "main": f"one of the videos - the song's link, the rest additional videos"
                    + (' - or "keep" (the current link stays the main one)' if keep else "")}


def link_options(case, kind: str) -> list[dict]:
    choices = review._choices(case) if kind == "dead_link" else review._found_choices(case)
    together = ir.videos_correct_together(case)
    options = []
    for choice in choices:
        value, label = choice.value, plain(choice.title)
        if value == review._STOP:
            continue
        if value == review._SKIP:
            options.append(_option(SKIP, label, value))
        elif value == review._PASTE:
            options.append(_option("paste_link", label, value, url="a YouTube video link or id"))
        elif value == review._SEVERAL:
            key = "both_links" if len(together) == 2 else "several_links"
            options.append({**_option(key, label, value, **_several_params(case)),
                            "videos": together, "keep_main": _may_keep_main(case)})
        else:
            decision, video_id = value
            key = {ir.USE_VIDEO: f"use:{video_id}", ir.NO_VIDEO: "na", ir.KEEP: "keep",
                   WRONG_VIDEO: "wrong_video"}[decision]
            options.append(_option(key, label, value))
    return options


def _videos(case) -> list[dict]:
    videos = []
    for r in case.replacements:
        videos.append({"video_id": r.video_id, "from": "leina_radio", "title": r.title, "channel": r.channel,
                       "youtube": case.videos.get(r.video_id),
                       "plays": case.plays.get(r.video_id), "stream": r.video_id in case.streams,
                       "also_our_search": r.video_id == case.our_video_id,
                       "names_version_song_isnt": review._unasked_version(case, r.video_id),
                       "version_warning": review._version_warning(case, r.video_id)})
    if case.our_video_id and not any(r.video_id == case.our_video_id for r in case.replacements):
        videos.append({"video_id": case.our_video_id, "from": "our_search", "plays": case.plays.get(case.our_video_id),
                       "stream": case.our_video_id in case.streams, "youtube": case.videos.get(case.our_video_id),
                       "version_warning": review._version_warning(case, case.our_video_id)})
    for r in case.bad_replacements:
        videos.append({"video_id": r.video_id, "from": "leina_radio", "title": r.title, "channel": r.channel,
                       "youtube": case.videos.get(r.video_id),
                       "found_bad_before": case.bad[r.video_id]})
    return videos


def link_case_json(case, kind: str) -> dict:
    return {
        "case_id": case_id(kind, case), "kind": kind, "song": _song(case.song),
        **({"dead_video_id": case.dead_video_id, "dead_confirmed_gone": case.dead_still_plays is False}
           if kind == "dead_link" else {}),
        "request_showed_as": sorted({f"{r.artist} - {r.title}" for r in case.reports}) if case.title_differs else [],
        "videos": _videos(case), "our_search": case.our_video_id, "checked_at": case.checked_at,
        "files": _files(case), "auto_note": case.auto_note,
        "options": _options_json(link_options(case, kind)),
    }


def _link_answer(case, kind: str, answer: dict):
    """(decision, video id, additional video ids) or SKIP."""
    key = answer.get("option")
    options = {o["key"]: o for o in link_options(case, kind)}
    if key not in options:
        raise CliError(f"no option {key!r} for this case (offered: {', '.join(options)})", code="unknown_option")
    value = options[key]["value"]
    if key == SKIP:
        return SKIP
    if key == "paste_link":
        video_id = extract_video_id(str(answer.get("url") or "").strip())
        if not video_id:
            raise CliError(f"{answer.get('url')!r} isn't a YouTube video link", code="bad_answer")
        return ir.USE_VIDEO, video_id, []
    if key in ("both_links", "several_links"):
        together = ir.videos_correct_together(case)
        videos = answer.get("videos") or (together if len(together) == 2 else None)
        if not videos or any(v not in together for v in videos):
            raise CliError(f"videos: pick from {together}", code="bad_answer")
        if len(videos) == 1:
            return ir.USE_VIDEO, videos[0], []
        main = answer.get("main")
        keep = _may_keep_main(case)
        if main == "keep" and keep:
            return ir.KEEP, None, list(videos)
        if main not in videos:
            raise CliError(f"main: one of {videos}" + (' or "keep"' if keep else ""), code="bad_answer")
        return ir.USE_VIDEO, main, [v for v in videos if v != main]
    return (*value, [])


def _apply_link(session, case, kind: str, answer: dict) -> dict:
    from utils.database.additional_videos import additional_video_ids
    from utils.database.database_sessions import submit_global_database_session

    picked = _link_answer(case, kind, answer)
    if picked == SKIP:
        return {"status": "skipped"}
    decision, video_id, additional = picked
    before = case.song.youtube_video_id
    if kind == "dead_link":
        ir.apply_dead_link_decision(case, decision, video_id, additional=additional)
    else:
        apply_found_link_decision(case, decision, video_id, additional=additional)
    submit_global_database_session()
    return {"status": "done", "decision": decision, "song_id": case.song.id,
            "youtube_video_id": {"before": before, "after": case.song.youtube_video_id},
            "additional_videos": additional_video_ids(session, case.song.id)}


# ==================== field corrections ====================

def correction_options(session, case) -> list[dict]:
    options = []
    for choice in review._correction_choices(session, case):
        value, label = choice.value, plain(choice.title)
        if value == review._STOP:
            continue
        if value == review._SKIP:
            options.append(_option(SKIP, label, value))
        elif value == fc.EDIT:
            options.append(_option("edit", label, value, **(
                {"artist": "the artist's name", "artist_id": "which existing artist of that name (when several)",
                 "new": "true = a new artist of that name"} if case.names_artist else
                {"value": "the value to store (empty = none)", "anyway": "true = save despite its warnings"})))
        else:
            decision, target = value
            key = {fc.MOVE_TO_ARTIST: f"move_to_artist:{getattr(target, 'id', None)}", fc.NEW_ARTIST: "new_artist",
                   fc.ACCEPT: "accept", fc.RENAME_ALBUM: "rename_album",
                   fc.MERGE_ARTIST: f"merge_artist:{getattr(target, 'id', None)}", fc.REJECT: "keep"}[decision]
            params = ({"old_artist_role": "main / feat / none / skip, when the artist is already on the song",
                       "emptied_artist": "keep / merge / delete, when the old artist is left without songs"}
                      if decision in (fc.MOVE_TO_ARTIST, fc.NEW_ARTIST) or (case.is_covered_artist and decision == fc.ACCEPT)
                      else {"old_video_wrong": "true = remember the replaced video as wrong for the song"}
                      if fc.replaced_video(case, case.new_value) and decision == fc.ACCEPT else {})
            row = review.song_album_to_rename(case) if decision == fc.RENAME_ALBUM else target
            options.append({**_option(key, label, value, **params), **_target(row)})
    return options


def _target(row) -> dict:
    """The artist or album an option names, apart from its label."""
    if getattr(row, "id", None) is None:
        return {}
    return {"target": {"id": row.id, "name": getattr(row, "name", None) or getattr(row, "title", None),
                       "songs": len(row.songs) if hasattr(row, "songs") else None}}


def _artist_ref(session, artist_id):
    from utils.database.datatables import Artist
    artist = session.get(Artist, artist_id) if isinstance(artist_id, int) else None
    return {"id": artist.id, "name": artist.name} if artist is not None else artist_id


def correction_case_json(session, case) -> dict:
    report = case.latest
    had, now = ((_artist_ref(session, report.old_value), _artist_ref(session, case.current)) if case.names_artist
                else (report.old_value, case.current))
    return {
        "case_id": case.key, "kind": "field_correction", "song": _song(case.song),
        "field": case.label, "table": case.table_name, "column": case.column_name, "row_id": case.row_id,
        "row": _plain(review._row_label(session, case)),
        "request_showed_as": sorted({f"{r.artist} - {r.title}" for r in case.reports}) if case.title_differs else [],
        "leina_radio_had": had, "now": now, "changed_since": case.changed_since,
        "correction": case.new_value if case.is_video and not case.error else report.new_value,
        "error": case.error, "plays": case.plays.get(case.video_id) if case.video_id else None,
        "found_bad_before": case.bad, "earlier_values": case.earlier_values, "not_on_song": case.not_on_song,
        "warnings": [_plain(note) for note in review._value_notes(session, case, case.new_value)],
        "corrected_at": report.corrected_at, "files": _files(case), "auto_note": case.auto_note,
        "options": _options_json(correction_options(session, case)),
    }


def _edited_correction(session, case, answer: dict, script):
    if case.names_artist:
        typed = str(answer.get("artist") or "").strip()
        if not typed:
            raise CliError("edit: give the artist's name (artist)", code="bad_answer")
        problem = fc.covered_artist_error(case, typed)
        if problem:
            raise CliError(problem, code="bad_answer")
        targets = [c.value for c in review._artist_target_choices(session, case, typed)]
        if answer.get("new"):
            return next(t for t in targets if t[0] == fc.NEW_ARTIST)
        existing = [t for t in targets if t[0] == fc.MOVE_TO_ARTIST]
        if answer.get("artist_id") is not None:
            match = [t for t in existing if t[1].id == answer["artist_id"]]
            if not match:
                raise CliError(f"no artist #{answer['artist_id']} called {typed!r}", code="bad_answer")
            return match[0]
        if len(existing) == 1:
            return existing[0]
        if existing:
            raise CliError(f"several artists are called {typed!r} - give artist_id or new: true", code="ambiguous",
                           candidates=[{"id": t[1].id, "name": t[1].name} for t in existing])
        return next(t for t in targets if t[0] == fc.NEW_ARTIST)
    if "value" not in answer:
        raise CliError("edit: give the value to store (value)", code="bad_answer")
    value, problem = fc.coerce_field_value(case.table_name, case.column_name, answer["value"])
    if problem:
        raise CliError(problem, code="bad_answer")
    notes = [_plain(n) for n in review._value_notes(session, case, value)]
    if notes and not followup(script, case.key, "anyway", f"Save {review._plain(value)} anyway? " + " ".join(notes),
                              [True, False], False, answer):
        return SKIP
    return fc.EDIT, value


def _credit(session, case, decision, value, answer: dict, script) -> dict | str:
    """review._credit_to_artist() with its two questions answered."""
    from utils.database.artist_reassignment import is_unused, remove_unused_artist
    from utils.database.song_artists import additional_artist_role

    song = fc.credit_target_song(case)
    old = fc.replaced_artist(case)
    keep_old_as = None
    if decision == fc.MOVE_TO_ARTIST and not case.is_covered_artist and additional_artist_role(song, value):
        role = followup(script, case.key, "old_artist_role",
                        f'"{value.name}" is already on the song: what should "{old.name}" be on it?',
                        ["skip", "main", "feat", "none"], "skip", answer)
        if role == "skip":
            return SKIP
        keep_old_as = None if role == "none" else role
    fc.apply_field_correction(session, case, decision, value, keep_old_as=keep_old_as)
    heir = song.covered_artist if case.is_covered_artist else song.artist
    emptied = None
    if old is not None and heir is not None and old.id != heir.id and is_unused(session, old):
        emptied = followup(script, case.key, "emptied_artist",
                           f'"{old.name}" has no songs left: merge it into "{heir.name}", delete it or keep it?',
                           ["keep", "merge", "delete"], "keep", answer)
        if emptied != "keep":
            remove_unused_artist(session, old, heir, keep_names=emptied == "merge")
    return {"old_artist": {"id": old.id, "name": old.name} if old is not None else None, "emptied_artist": emptied}


def _apply_correction(session, case, answer: dict, script) -> dict:
    from utils.database.database_sessions import submit_global_database_session

    key = answer.get("option")
    options = {o["key"]: o for o in correction_options(session, case)}
    if key not in options:
        raise CliError(f"no option {key!r} for this case (offered: {', '.join(options)})", code="unknown_option")
    if key == SKIP:
        return {"status": "skipped"}
    value = options[key]["value"]
    picked = _edited_correction(session, case, answer, script) if key == "edit" else value
    if picked == SKIP:
        return {"status": "skipped", "why": "its warnings weren't accepted (anyway)"}
    decision, value = picked
    before = (_artist_ref(session, case.current) if case.names_artist else case.current)
    extra = {}
    if decision in (fc.MOVE_TO_ARTIST, fc.NEW_ARTIST) or (case.is_covered_artist and decision == fc.ACCEPT):
        extra = _credit(session, case, decision, value, answer, script)
        if extra == SKIP:
            session.rollback()
            return {"status": "skipped", "why": "old_artist_role: skip"}
    else:
        old_video_wrong = False
        if decision in (fc.ACCEPT, fc.EDIT):
            old = fc.replaced_video(case, case.new_value if decision == fc.ACCEPT else value)
            if old:
                old_video_wrong = bool(followup(
                    script, case.key, "old_video_wrong",
                    f"Also remember the replaced video ({old}) as wrong for this song?", [True, False], False, answer))
        fc.apply_field_correction(session, case, decision, value, old_video_wrong=old_video_wrong)
        extra = {"old_video_wrong": old_video_wrong} if old_video_wrong else {}
    submit_global_database_session()
    after = _artist_ref(session, getattr(case.row, case.column_name, None)) if case.names_artist and case.row is not None \
        else case.current
    return {"status": "done", "decision": decision, "field": case.label,
            "before": before, "after": after, **(extra or {})}


# ==================== songs to add ====================

_ARTIST_ID = "optional: an id of artists_named, or \"new\""


def song_request_options(case) -> list[dict]:
    options = []
    offer = full_album_offer(case)
    for choice in review._song_request_choices(case):
        value, label = choice.value, plain(choice.title)
        if value == review._STOP:
            continue
        if value == review._SKIP:
            options.append(_option(SKIP, label, value))
        elif value == review._ADD_FULL_ALBUM:
            options.append(_option("add_full_album", label, value, artist_id=_ARTIST_ID))
        elif value == review._ADD:
            options.append(_option("add", label, value, artist_id=_ARTIST_ID))
        elif value == review._CORRECT:
            options.append(_option("correct", label, value, artist="artist", title="title", artist_id=_ARTIST_ID,
                                   full_album="true = as a full album / mix" + (
                                       "" if offer is not False else " (not offered by the review: its length "
                                                                     "and title don't read as one)")))
        elif value == review._REJECT_SONG:
            options.append(_option("reject", label, value))
        elif isinstance(value, tuple) and value[0] == review._SAME_SONG:
            options.append(_option(f"same_as:{value[1].id}", label, value))
        else:
            options.append(_option(f"add_as:{case.suggestions.index(value[1])}", label, value,
                                   artist=value[1][0], title=value[1][1], artist_id=_ARTIST_ID))
    return options


def _artists_named(session, case) -> list[dict]:
    """The artists going by a name the request can be added under, with what
    tells them apart: only the owner knows that a "Scandal" isn't the
    database's Japanese one, or which of two "Hey" is meant."""
    from utils.discoveries.import_engine import same_name_artists
    names = dict.fromkeys(name for name in (case.latest.artist, *(artist for artist, _ in case.suggestions)) if name)
    artists = {artist.id: artist for name in names for artist in same_name_artists(name, session)}
    return [{"id": artist.id, "name": artist.name, "origin": artist.origin, "songs": len(artist.songs),
             "some_songs": [song.title for song in artist.songs[:3]]} for artist in artists.values()]


def given_artist_id(session, value) -> int | str | None:
    """The answer's "artist_id" / `song add --artist-id`, checked."""
    from utils.database.datatables import Artist
    if value in (None, NEW_ARTIST):
        return value
    if not str(value).isdecimal() or session.get(Artist, int(value)) is None:
        raise CliError(f"artist_id: no artist #{value} (an artist's id or \"{NEW_ARTIST}\")", code="bad_answer")
    return int(value)


def song_case_json(session, case) -> dict:
    report = case.latest
    metadata = case.metadata()
    return {
        "case_id": case.key, "kind": "song_request",
        "request": {"artist": report.artist, "title": report.title,
                    "also_asked_as": sorted({f"{r.artist} - {r.title}" for r in case.reports}
                                            - {f"{report.artist} - {report.title}"}),
                    "sources": case.sources, "duration_s": case.duration_s, "album": metadata["album"],
                    "year": metadata["year"], "youtube_video_ids": case.youtube_video_ids,
                    "spotify_track_ids": case.spotify_track_ids, "requested_at": report.requested_at},
        "looks_like": [{"artist": a, "title": t} for a, t in case.suggestions],
        "looks_like_from": case.suggested_from,
        "looks_like_doubt": case.reading_doubt,
        "may_be": {**_song(case.possible[0]), "why": case.possible[1]} if case.possible is not None else None,
        "may_be_doubt": case.possible_doubt,
        "artists_named": _artists_named(session, case),
        "full_album_offer": {True: "first", None: "offered", False: "no"}[full_album_offer(case)],
        "files": _files(case), "auto_note": case.auto_note,
        "options": _options_json(song_request_options(case)),
    }


def _song_answer(case, answer: dict):
    """(artist, title, full_album), "reject", SKIP or ("same", song)."""
    key = answer.get("option")
    options = {o["key"]: o for o in song_request_options(case)}
    if key not in options:
        raise CliError(f"no option {key!r} for this case (offered: {', '.join(options)})", code="unknown_option")
    report = case.latest
    if key in (SKIP, "reject"):
        return key
    if key.startswith("same_as:"):
        return "same", options[key]["value"][1]
    if key in ("add", "add_full_album"):
        return report.artist, report.title, key == "add_full_album"
    if key == "correct":
        artist, title = str(answer.get("artist") or "").strip(), str(answer.get("title") or "").strip()
        if not (artist and title):
            raise CliError("correct: both the artist and the title are needed", code="bad_answer")
        # An explicit "full_album": true is the owner's answer even where the
        # review doesn't offer one (it was dropped unsaid, 2026-12-11)
        return artist, title, bool(answer.get("full_album"))
    artist, title = options[key]["value"][1]
    return artist, title, False


# ==================== whole albums to fetch ====================

def album_request_options(case) -> list[dict]:
    keys = {review._FETCH_ALBUM: "fetch", review._CORRECT_ALBUM: "correct", review._REJECT_ALBUM: "reject",
            review._SKIP: SKIP}
    options = []
    for choice in review._album_request_choices(case):
        if choice.value == review._STOP:
            continue
        params = {"artist": "artist", "album": "album"} if choice.value == review._CORRECT_ALBUM else {}
        options.append(_option(keys[choice.value], plain(choice.title), choice.value, **params))
    return options


def album_case_json(case) -> dict:
    report = case.latest
    return {"case_id": case.key, "kind": "album_request",
            "request": {"artist": report.artist, "album": report.album, "year": case.year,
                        "spotify_album_id": case.spotify_album_id, "youtube_playlist_id": case.youtube_playlist_id,
                        "sources": case.sources, "requested_at": report.requested_at},
            "files": _files(case), "options": _options_json(album_request_options(case))}


def _apply_album(session, case, given: dict) -> dict:
    from utils.database.database_sessions import submit_global_database_session
    options = {o["key"] for o in album_request_options(case)}
    key = given.get("option")
    if key not in options:
        raise CliError(f"no option {key!r} for this case (offered: {', '.join(options)})", code="unknown_option")
    if key == SKIP:
        return {"status": "skipped"}
    if key == "reject":
        reject_album_request(session, case)
        submit_global_database_session()
        return {"status": "rejected"}
    artist, album = case.latest.artist, case.latest.album
    if key == "correct":
        artist, album = str(given.get("artist") or "").strip(), str(given.get("album") or "").strip()
        if not (artist and album):
            raise CliError("correct: both the artist and the album are needed", code="bad_answer")
    if not review.fetch_requested_album(session, case, artist, album):
        return {"status": "left_open", "why": "no tracklist found, or nothing of it taken"}
    decision = ir.load_decisions().get(case.key) or {}
    return {"status": "fetched", **decision.get("fetched_as", {})}


def deleted_options() -> list[dict]:
    return [_option("reject", "Reject - Leina Radio won't ask for it again", "reject"),
            _option(SKIP, review._SKIP, SKIP)]


def deleted_case_json(item) -> dict:
    report = item.case.latest
    return {"case_id": case_id("deleted_song_request", item), "kind": "deleted_song_request",
            "request": {"artist": report.artist, "title": report.title,
                        "youtube_video_ids": item.case.youtube_video_ids,
                        "spotify_track_ids": item.case.spotify_track_ids, "requested_at": report.requested_at},
            "added_as": {**item.added_as, "song_id": item.song_id, "deleted_since": True},
            "files": _files(item.case), "options": _options_json(deleted_options())}


# ==================== the commands ====================

def _inbox() -> None:
    if not ir.inbox_available():
        raise CliError(f"The inbox isn't available: {ir.inbox_unavailable_message()}", code="no_inbox")


def status() -> dict:
    """The counts "Resolve new requests" starts with."""
    from utils.database.datatables import RejectedSongRequest

    _inbox()
    with database(write=False) as session:
        return {"new_files": len(ir.new_request_paths()), "review_files": len(ir.review_request_paths()),
                "deleted_requested_songs": len(deleted_song_requests(session)),
                "rejected_requests": session.query(RejectedSongRequest).count(),
                "automatic_changes_not_shown": len(ir.auto_report(unshown_only=True)),
                "menu_count": ir.count_new_requests()}


def auto() -> dict:
    """The automatic pass over new/, as the review runs it first (and the timer)."""
    from utils.database.inbox_auto import auto_resolve

    _inbox()
    with database(write=True) as session:
        if not ir.new_request_paths():
            return {"files": 0, "changes": [], "moved": [], "left": [], "rejected": [], "cases_to_review": 0}
        result = auto_resolve(session, ir.read_new_requests())
        return {"files": len(result.moved) + len(result.left) + len(result.rejected),
                "changes": result.changes, "moved": [r.name for r in result.moved],
                "left": [r.name for r in result.left],
                "rejected": [{"file": r.name, "error": r.error} for r in result.rejected],
                "cases_to_review": result.to_review, "check_stats": result.check_stats}


def _files_report(requests) -> dict:
    return {"unsupported": [{"file": r.name, "format": r.format} for r in requests if not r.error and not r.supported],
            "unknown_tables": [{"file": r.name, "tables": r.unknown_tables} for r in requests
                               if not r.error and r.supported and r.unknown_tables]}


def _check_links(cases: list, what: str, lookups: bool) -> None:
    if lookups:
        review._check(cases, what, save=False)
        ir.save_case_checks(cases, merge=True)
    else:
        ir.load_case_checks(cases, INBOX_CHECK_MAX_AGE_HOURS)


def _check_corrections(cases: list, lookups: bool) -> None:
    if lookups:
        if checked := review.check_corrections(cases):
            ir.save_case_checks(checked, merge=True)
    else:
        ir.load_case_checks(cases, INBOX_CHECK_MAX_AGE_HOURS)


def list_cases(lookups: bool = True) -> dict:
    """Every case the review would ask about, nothing answered: the YouTube
    checks made for it are kept for `answer` (auto_checks.json), nothing is
    saved in music.db (_check_links() mustn't commit: the songs' links
    settling set would go with it, 2026-12-24)."""

    _inbox()
    with database(write=True) as session:
        requests = ir.read_review_requests()
        readable = [r for r in requests if not r.error]
        result = {"new_files_not_checked": len(ir.new_request_paths()), "review_files": len(requests),
                  "unreadable": [{"file": r.name, "error": r.error} for r in requests if r.error],
                  **_files_report(requests), "cases": [], "settled": []}
        if not lookups:
            result["note"] = "no YouTube / MusicBrainz lookups: the options may differ from what answer offers"
        song_lookups = RequestLookups(session)
        cases = dict(review.request_cases(session, readable, song_lookups, fetch=lookups))
        for kind in ("dead_link", "found_link", "field_correction", "song_request", "album_request"):
            result["settled"] += [_settled_json(kind, c) for c in cases[kind] if not c.pending]
        opened = {kind: [c for c in found if c.status == ir.OPEN] for kind, found in cases.items()}
        _check_links(opened["dead_link"], "dead link report(s)", lookups)
        _check_links(opened["found_link"], "song(s) Leina Radio found a link for", lookups)
        _check_corrections(opened["field_correction"], lookups)
        ir.load_case_checks(opened["song_request"], INBOX_CHECK_MAX_AGE_HOURS)
        result["unsupported_fields"] = sorted({f"{c.table_name}.{c.column_name}" for c in cases["field_correction"]
                                               if c.status == fc.UNSUPPORTED})
        for kind in ("dead_link", "found_link"):
            result["cases"] += [link_case_json(c, kind) for c in opened[kind]]
        result["cases"] += [correction_case_json(session, c) for c in opened["field_correction"]]
        for case in opened["song_request"]:
            if lookups:
                song_lookups.suggest(case)
            result["cases"].append(song_case_json(session, case))
        result["cases"] += [album_case_json(c) for c in opened["album_request"]]
        result["cases"] += [deleted_case_json(item) for item in deleted_song_requests(session)]
        _add_facts(session, result["cases"], lookups)
        session.rollback()
        return result


def _add_facts(session, cases: list[dict], lookups: bool) -> None:
    """What tells one recording from another, added to the listed cases: each
    video's length and the start of its description, a request's videos and a
    dead link's, the songs' album, year and length."""
    from utils.database.datatables import Song
    from utils.database.song_request_songs import LibraryFiles
    from utils.database.video_durations import stored_video_durations
    from utils.youtube.manage_youtube_playlists import videos_exist_via_api

    asked = {v for case in cases for v in (case.get("request") or {}).get("youtube_video_ids") or ()}
    asked |= {v["video_id"] for case in cases for v in case.get("videos") or ()}
    asked |= {case["dead_video_id"] for case in cases if case.get("dead_video_id")}
    details, listed = {}, None
    if lookups and asked:
        listed = videos_exist_via_api(sorted(asked), details=details)
    songs = [s for case in cases for s in (case.get("song"), case.get("may_be"), case.get("added_as")) if s]
    lengths = stored_video_durations(session, [*asked, *(s.get("youtube_video_id") for s in songs)])
    files = LibraryFiles(session)

    def about(video_id: str, known: dict | None = None) -> dict | None:
        found = details.get(video_id) or {}
        facts = {"title": found.get("title"), "channel": found.get("channel"), **(known or {}),
                 "duration_s": found.get("duration_s") or lengths.get(video_id),
                 "description": (found.get("description") or "").strip()[:DESCRIPTION_SHOWN] or None}
        return facts if any(facts.values()) else None

    def video(video_id: str) -> dict:
        # Listed isn't proof that it plays; only "gone" is final
        gone = listed is not None and listed.get(video_id) is False
        return {"video_id": video_id, "plays": False if gone else None, "youtube": about(video_id)}

    for case in cases:
        for shown in case.get("videos") or ():
            shown["youtube"] = about(shown["video_id"], shown.get("youtube"))
        if case.get("dead_video_id"):
            case["dead_video"] = {**video(case["dead_video_id"]),
                                  **({"plays": False} if case.get("dead_confirmed_gone") else {})}
        if "youtube_video_ids" in (case.get("request") or {}):
            case["request"]["videos"] = [video(v) for v in case["request"]["youtube_video_ids"]]
    for shown in songs:
        song = session.get(Song, shown.get("id") or shown.get("song_id"))
        if song is not None:
            shown.update(album=song.album, year=song.year, duration_s=lengths.get(song.youtube_video_id)
                         or next(iter(files.lengths(song.id)), None))


def _settled_json(kind: str, case) -> dict:
    song = getattr(case, "existing", None)
    return {"case_id": case_id(kind, case), "kind": kind,
            "status": case.note if kind == "album_request" else case.status,
            **({"song_id": song.id} if song is not None else {})}


def repoint(request_id: int, song_id: int) -> dict:
    """Points one settled request (a settled_song_requests row) at another
    song: a later request like it settles as that one. Nothing else changes -
    not the songs' videos, nor the answer recorded."""
    from utils.database.datatables import SettledSongRequest, Song

    with database(write=True) as session:
        row, new = session.get(SettledSongRequest, request_id), session.get(Song, song_id)
        if row is None:
            raise CliError(f"no settled request #{request_id}", code="not_found")
        if new is None:
            raise CliError(f"no song #{song_id}", code="not_found")
        old = _song(session.get(Song, row.song_id)) or {"id": row.song_id}
        row.song_id = new.id
        return {"request": {"id": row.id, "artist": row.artist, "title": row.title,
                            "youtube_video_id": row.youtube_video_id, "spotify_track_id": row.spotify_track_id},
                "old": old, "new": _song(new)}


def read_answers(path: str) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CliError(f"{path}: can't be read ({exc})", code="bad_answers_file") from exc
    if isinstance(data, list):
        data = {"answers": data}
    if not isinstance(data, dict) or not isinstance(data.get("answers", []), list):
        raise CliError(f"{path}: not an answers file (a JSON object with an \"answers\" list)", code="bad_answers_file")
    for answer in data.get("answers", []):
        if not isinstance(answer, dict) or not answer.get("case_id") or not answer.get("option"):
            raise CliError(f"{path}: every answer needs case_id and option: {answer!r}", code="bad_answers_file")
    return data


def answer(path: str, fill_missing=None) -> dict:
    """Apply an answers file (apply_answers())."""
    return apply_answers(read_answers(path), fill_missing)


def apply_answers(data: dict, fill_missing=None) -> dict:
    """Apply answers ({"answers", "followups", "fill_missing"}, an answers
    file's content) the way the review applies the owner's."""
    from menu.main_menu.enter_database.manage_database.fetch_database_data.fill_missing_data import (
        fill_missing_for_import,
    )
    from utils.database.database_sessions import submit_global_database_session

    wanted = _ByCaseId()
    for given in data.get("answers", []):
        wanted[given["case_id"]] = given
    steps = data.get("fill_missing", True) if fill_missing is None else fill_missing
    steps = ["albums", "years"] if steps is True else [] if not steps else list(steps)
    _inbox()
    results, used = [], set()

    def answered(kind, case, apply):
        cid = case_id(kind, case)
        given = wanted.get(cid)
        if given is None:
            return
        used.add(_nfc(cid))
        try:
            outcome = apply(given)
        except CliError as exc:
            session.rollback()
            outcome = {"status": "error", "error": str(exc), "code": exc.code, **exc.data}
        results.append({"case_id": cid, "kind": kind, "option": given["option"], **outcome})

    # The import's split of joined artist names takes what the menu ticks
    # (a feat. / x credit, every part an artist already), as the owner would
    # by Enter - not the automatic pass's nothing (docs/runbooks/agent-cli.md)
    with database(write=True) as session, nobody_asked(data.get("followups"), ("split_artists",)) as script:
        requests, rejected = ir.set_aside_unreadable(ir.read_review_requests())
        rejected_files = [{"file": request.name, "error": request.error, "moved_to": str(target.parent)}
                          for request, target in rejected]
        lookups = RequestLookups(session)
        approved = []

        def apply_song(case, given):
            picked = _song_answer(case, given)
            if picked == SKIP:
                return {"status": "skipped"}
            if picked == "reject":
                reject_song_request(session, case)
                submit_global_database_session()
                return {"status": "rejected"}
            case.artist_id = given_artist_id(session, given.get("artist_id"))
            if picked[0] == "same":
                settle_as_song(session, case, picked[1], VideoCheck())
                submit_global_database_session()
                return {"status": "settled", "song_id": picked[1].id}
            approved.append((case, *picked))
            return {"status": "approved", "artist": picked[0], "title": picked[1], "full_album": picked[2]}

        apply = {
            "dead_link": lambda case, given: _apply_link(session, case, "dead_link", given),
            "found_link": lambda case, given: _apply_link(session, case, "found_link", given),
            "field_correction": lambda case, given: _apply_correction(session, case, given, script),
            "album_request": lambda case, given: _apply_album(session, case, given),
            "song_request": apply_song,
        }
        all_cases = []
        for kind, cases in review.request_cases(session, requests, lookups):
            all_cases += cases
            asked = [c for c in cases if c.status == ir.OPEN and case_id(kind, c) in wanted]
            if kind == "song_request":
                submit_global_database_session()  # the videos of requested songs found in the database
            elif kind == "field_correction":
                _check_corrections(asked, True)
            elif kind != "album_request" and asked:
                review._check(asked, kind.replace("_", " ") + "(s)")
            for i, case in enumerate(asked, 1):
                if kind == "song_request":
                    # Each may ask yt-dlp and MusicBrainz; to stderr, as every message
                    print(f"[{i}/{len(asked)}] {case.latest.artist} - {case.latest.title}")
                    ir.load_case_checks([case], INBOX_CHECK_MAX_AGE_HOURS)
                    # An answer that names the song itself needs no suggestions: seconds of
                    # MusicBrainz each for an artist music.db doesn't know (16 of 361 took 3 min, 2027-01-01)
                    if wanted.get(case_id(kind, case), {}).get("option") not in ("add", "correct", SKIP):
                        lookups.suggest(case)
                answered(kind, case, lambda given, case=case: apply[kind](case, given))

        imported = {}

        def after_import(result):
            imported["added"] = [song.id for song in result]
            imported["entries"] = sorted(result.entries)
            if steps:
                fill_missing_for_import(result, steps=steps)
        review._add_requested_songs(session, approved, after_import)
        if approved:
            decisions = ir.load_decisions()
            for item in results:
                if item.get("status") != "approved":
                    continue
                case = next(c for c, *_ in approved if c.key == item["case_id"])
                added_as = (decisions.get(case.key) or {}).get("added_as") if not case.pending else None
                item["status"] = "added" if added_as else "left_out"
                if added_as:
                    item["song_id"] = added_as.get("song_id")
                    item["new_song"] = added_as.get("song_id") in imported.get("added", [])
                else:
                    item["why"] = (f"the import left it out{f': {case.left_out}' if case.left_out else ''}"
                                   " - it stays to be resolved")
        submit_global_database_session()

        moved, left = ir.finish_request_files(requests, all_cases)

        for item in deleted_song_requests(session):
            cid = case_id("deleted_song_request", item)
            given = wanted.get(cid)
            if given is None:
                continue
            used.add(_nfc(cid))
            if given["option"] not in ("reject", SKIP):
                results.append({"case_id": cid, "kind": "deleted_song_request", "option": given["option"],
                                "status": "error", "code": "unknown_option", "error": "offered: reject, skip"})
                continue
            if given["option"] == "reject":
                reject_deleted_song_request(session, item)
                submit_global_database_session()
            results.append({"case_id": cid, "kind": "deleted_song_request", "option": given["option"],
                            "status": "rejected" if given["option"] == "reject" else "skipped"})

        unknown = [{"case_id": cid, "error": "not an open case now - answered or settled already, its file gone "
                                             "from review/, or a mistyped id; nothing done"}
                   for cid in wanted if cid not in used]
        return {"results": results, "unknown_cases": unknown,
                "files": {"moved_to_processed": [r.name for r in moved], "left_in_review": [r.name for r in left],
                          "rejected_unreadable": rejected_files},
                "import": imported, "fill_missing": steps if imported else [],
                "followups": script.log, "taken_by_rules": [{"step": s, "item": i} for s, i in script.taken]}
