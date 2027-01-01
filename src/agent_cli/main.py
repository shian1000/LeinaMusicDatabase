"""mdcli's command line: argparse, then one command, its answer as one JSON
object on stdout ({"ok": true, "command": ..., ...} or {"ok": false,
"error": ..., "code": ...}); everything the app's functions print goes to
stderr. Exit codes: 0 done, 1 refused / failed (nothing changed by the
failing step), 2 bad arguments, 3 MusicDatabase is open (the lock)."""

import argparse
import json
import os
import sys
from contextlib import redirect_stdout

from agent_cli.context import CliError

EXIT_FAILED, EXIT_USAGE, EXIT_LOCKED = 1, 2, 3


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise CliError(f"{self.prog}: {message}", code="usage")


def build_parser() -> argparse.ArgumentParser:
    from agent_cli.editing import ARTIST_FIELDS, SONG_FIELDS

    parser = _Parser(prog="mdcli", description="MusicDatabase commands for agents and scripts - JSON on stdout. "
                                               "Reference: docs/runbooks/agent-cli.md")
    groups = parser.add_subparsers(dest="group", required=True, parser_class=_Parser)

    requests = groups.add_parser("requests", help="Resolve new requests (the inbox)")
    sub = requests.add_subparsers(dest="action", required=True, parser_class=_Parser)
    sub.add_parser("status", help="counts of new / review files")
    sub.add_parser("auto", help="the automatic pass over new/ (as the review runs it first)")
    listing = sub.add_parser("list", help="every case waiting for review, with its options")
    listing.add_argument("--no-lookups", action="store_true", help="no YouTube / MusicBrainz lookups (fast)")
    answer = sub.add_parser("answer", help="apply an answers file")
    answer.add_argument("answers", help="the answers JSON file")
    answer.add_argument("--no-fill", action="store_true", help="don't fill missing albums / years of added songs")

    repoint = sub.add_parser("repoint", help="a settled request is another song (settled_song_requests, nothing else)")
    repoint.add_argument("id", type=int, help="settled_song_requests.id")
    repoint.add_argument("song_id", type=int)

    pending = groups.add_parser("pending", help="Manage database -> Pending questions (what the steps left)")
    sub = pending.add_subparsers(dest="action", required=True, parser_class=_Parser)
    sub.add_parser("list", help="every question waiting, with its proposals and answers")
    sub.add_parser("answer", help="apply an answers file").add_argument("answers", help="the answers JSON file")
    sub.add_parser("rules", help="answer the questions the automation's rules take by now")

    song = groups.add_parser("song", help="Manual management of songs")
    sub = song.add_subparsers(dest="action", required=True, parser_class=_Parser)
    sub.add_parser("show").add_argument("id", type=int)
    find = sub.add_parser("find", help='song find "<artist>" "<title>" - every word in the artist or the title')
    find.add_argument("words", nargs="+")
    find.add_argument("--limit", type=int, default=50)
    setter = sub.add_parser("set", help=f"one field: {', '.join(SONG_FIELDS)}")
    setter.add_argument("id", type=int)
    setter.add_argument("field", choices=SONG_FIELDS)
    setter.add_argument("value", nargs="?")
    setter.add_argument("--clear", action="store_true", help="empty the field (album: also album row, track, disc; year too)")
    setter.add_argument("--label", help="version: the marker shown (default: the kind's)")
    setter.add_argument("--of", dest="original", help="version: the original song's id, or none")
    artist = sub.add_parser("artist", help="credit the song to another artist (never renames the artist row)")
    artist.add_argument("id", type=int)
    artist.add_argument("name", nargs="?")
    artist.add_argument("--id", dest="artist_id", type=int, help="the artist's id (needed when several share the name)")
    artist.add_argument("--new", action="store_true", help="a new artist of that name")
    artist.add_argument("--old-artist-role", choices=("main", "feat", "none"),
                        help="when the artist is already on the song: what the old one becomes")
    artist.add_argument("--emptied", choices=("keep", "merge", "delete"), default="keep",
                        help="the old artist left without songs (default keep)")
    kind = sub.add_parser("kind")
    kind.add_argument("id", type=int)
    kind.add_argument("kind", choices=("song", "full_album"))
    cover = sub.add_parser("cover", help="covered artist / original title / translated")
    cover.add_argument("id", type=int)
    cover.add_argument("--artist", help="the covered artist's name or id")
    cover.add_argument("--none", action="store_true", help="not a cover of an artist")
    cover.add_argument("--title", help="the original's title ('-' = none)")
    cover.add_argument("--translated", choices=("yes", "no"))
    video = sub.add_parser("add-video", help="an additional YouTube video of the song")
    video.add_argument("id", type=int)
    video.add_argument("video")
    merge = sub.add_parser("merge", help="merge_songs(): fold <dropped> into --into <kept>")
    merge.add_argument("id", type=int)
    merge.add_argument("--into", type=int, required=True)
    feat = sub.add_parser("feat", help="add / remove an additional artist (co-artist or guest)")
    feat.add_argument("id", type=int)
    feat.add_argument("change", choices=("add", "remove"))
    feat.add_argument("name", nargs="?")
    feat.add_argument("--id", dest="artist_id", type=int, help="the artist's id (needed when several share the name)")
    feat.add_argument("--new", action="store_true", help="add: a new artist of that name")
    feat.add_argument("--role", choices=("main", "feat"), default="feat", help="add: main = co-artist, feat = guest")
    trim = sub.add_parser("trim", help="where the music of a song's video / library file starts and ends "
                                       "(no --video / --file: list them)")
    trim.add_argument("id", type=int)
    trim.add_argument("--video", help="the YouTube video (link or id)")
    trim.add_argument("--file", type=int, help="the library file (files.id)")
    trim.add_argument("--start", help="where the music starts, e.g. 0:05.5 ('-' = at the very start)")
    trim.add_argument("--end", help="where it ends, e.g. 3:45 ('-' = at the very end)")
    trim.add_argument("--clear", action="store_true", help="no trim")
    tracks = sub.add_parser("tracks", help="the songs inside a song's video / library file - a compilation in one "
                                           "recording (no --video / --file: list them)")
    tracks.add_argument("id", type=int)
    tracks.add_argument("--video", help="the YouTube video (link or id)")
    tracks.add_argument("--file", type=int, help="the library file (files.id)")
    tracks.add_argument("--set", dest="list_file", help="a text file with the whole list, \"4:38 Artist - Title\" a line")
    tracks.add_argument("--clear", action="store_true", help="no songs listed")
    tracks.add_argument("--replaceable", action="store_true",
                        help="a list set later on Leina Radio may replace it (else it's the owner's for good)")
    remove_video = sub.add_parser("remove-video", help="take an additional YouTube video off the song")
    remove_video.add_argument("id", type=int)
    remove_video.add_argument("video")
    add = sub.add_parser("add", help="add a song through the import (as an approved request is added)")
    add.add_argument("--artist", required=True)
    add.add_argument("--title", required=True)
    add.add_argument("--youtube", help="its YouTube video (link or id)")
    add.add_argument("--artist-id", help="whose song it is when several artists have the name: an artist's id, or "
                                         "\"new\" for another artist of that name")
    add.add_argument("--kind", choices=("song", "full_album"))
    add.add_argument("--followups", help="a JSON file whose \"followups\" answer the import's questions")
    delete = sub.add_parser("delete")
    delete.add_argument("id", type=int)
    delete.add_argument("--requests", choices=("reject", "keep"),
                        help="needed when Leina Radio asked for the song")
    delete.add_argument("--anyway", action="store_true", help="delete although it is used (playlists, moods, ...)")

    album = groups.add_parser("album", help="albums")
    sub = album.add_subparsers(dest="action", required=True, parser_class=_Parser)
    fill = sub.add_parser("fill", help='Manage database -> "Fill incomplete albums" for one album')
    fill.add_argument("id", type=int, help="albums.id")
    fill.add_argument("--followups", help="a JSON file whose \"followups\" answer its questions")

    file = groups.add_parser("file", help="the music library's files (files.db)")
    sub = file.add_subparsers(dest="action", required=True, parser_class=_Parser)
    sub.add_parser("show").add_argument("id", type=int, help="files.id")
    file_setter = sub.add_parser("set", help="the song the file is, kept by every later library index")
    file_setter.add_argument("id", type=int, help="files.id")
    file_setter.add_argument("field", choices=("song",))
    file_setter.add_argument("song_id", type=int, nargs="?")
    file_setter.add_argument("--clear", action="store_true", help="no song of the database")

    artist_group = groups.add_parser("artist", help="Manual management of artists")
    sub = artist_group.add_subparsers(dest="action", required=True, parser_class=_Parser)
    sub.add_parser("show").add_argument("id", type=int)
    sub.add_parser("find").add_argument("name")
    rename = sub.add_parser("rename", help="the artist row, for all its songs")
    rename.add_argument("id", type=int)
    rename.add_argument("name")
    rename.add_argument("--anyway", action="store_true", help="even when another artist has the name")
    rename.add_argument("--merge-into", type=int, help="merge into that artist instead")
    artist_setter = sub.add_parser("set", help=f"one field: {', '.join(ARTIST_FIELDS)}")
    artist_setter.add_argument("id", type=int)
    artist_setter.add_argument("field", choices=ARTIST_FIELDS)
    artist_setter.add_argument("value", nargs="?")
    artist_setter.add_argument("--clear", action="store_true")
    sub.add_parser("delete").add_argument("id", type=int)
    split = sub.add_parser("split", help="Split joined artist names: the proposals for these artists")
    split.add_argument("ids", type=int, nargs="+")
    split.add_argument("--apply", action="store_true", help="split them (without: only show the proposals)")

    run_all = groups.add_parser("run-all", help='Manage database -> "Run all clean-ups and lookups in order"')
    run_all.set_defaults(action="")
    run_all.add_argument("--steps", help="comma-separated step keys (default: those on in Settings)")
    run_all.add_argument("--answers", help="a JSON file whose \"followups\" answer the steps' questions")

    share = groups.add_parser("share", help="Settings -> Server")
    sub = share.add_subparsers(dest="action", required=True, parser_class=_Parser)
    sub.add_parser("submit", help="Submit database for sharing")
    publish = sub.add_parser("publish", help="Public database on GitHub -> Publish now")
    publish.add_argument("--force", action="store_true", help="publish even when the catalog hasn't changed")
    return parser


def _dispatch(args) -> dict:
    from agent_cli import editing
    from agent_cli import request_review as requests

    key = (args.group, args.action)
    if key == ("requests", "status"):
        return requests.status()
    if key == ("requests", "auto"):
        return requests.auto()
    if key == ("requests", "list"):
        return requests.list_cases(lookups=not args.no_lookups)
    if key == ("requests", "answer"):
        return requests.answer(args.answers, fill_missing=False if args.no_fill else None)
    if key == ("requests", "repoint"):
        return requests.repoint(args.id, args.song_id)
    if key[0] == "pending":
        from agent_cli import pending
        if key[1] == "rules":
            return pending.apply_rules()
        return pending.list_questions() if key[1] == "list" else pending.answer(args.answers)
    if key == ("song", "show"):
        return editing.song_show(args.id)
    if key == ("song", "find"):
        return editing.song_find(args.words, args.limit)
    if key == ("song", "set"):
        return editing.song_set(args.id, args.field, args.value, args.clear, args.label, args.original)
    if key == ("song", "artist"):
        return editing.song_artist(args.id, args.name, args.artist_id, args.new, args.old_artist_role, args.emptied)
    if key == ("song", "kind"):
        return editing.song_kind(args.id, args.kind)
    if key == ("song", "cover"):
        return editing.song_cover(args.id, args.artist, args.none, args.title, args.translated)
    if key == ("song", "add-video"):
        return editing.song_add_video(args.id, args.video)
    if key == ("song", "merge"):
        return editing.song_merge(args.id, args.into)
    if key == ("song", "feat"):
        return editing.song_feat(args.id, args.change, args.name, args.artist_id, args.role, args.new)
    if key == ("song", "trim"):
        return editing.song_trim(args.id, args.video, args.file, args.start, args.end, args.clear)
    if key == ("song", "tracks"):
        return editing.song_tracks(args.id, args.video, args.file, args.list_file, args.clear, args.replaceable)
    if key == ("song", "remove-video"):
        return editing.song_remove_video(args.id, args.video)
    if key == ("song", "add"):
        return editing.song_add(args.artist, args.title, args.youtube, args.kind, args.followups, args.artist_id)
    if key == ("song", "delete"):
        return editing.song_delete(args.id, args.requests, args.anyway)
    if key == ("album", "fill"):
        return editing.album_fill(args.id, args.followups)
    if key == ("file", "show"):
        return editing.file_song(args.id)
    if key == ("file", "set"):
        if (args.song_id is None) != args.clear:
            raise CliError("give the song's id, or --clear", code="bad_arguments")
        return editing.file_song(args.id, args.song_id, change=True)
    if key == ("artist", "show"):
        return editing.artist_show(args.id)
    if key == ("artist", "find"):
        return editing.artist_find(args.name)
    if key == ("artist", "rename"):
        return editing.artist_rename(args.id, args.name, args.anyway, args.merge_into)
    if key == ("artist", "set"):
        return editing.artist_set(args.id, args.field, args.value, args.clear)
    if key == ("artist", "delete"):
        return editing.artist_delete(args.id)
    if key == ("artist", "split"):
        return editing.artist_split(args.ids, args.apply)
    if key == ("run-all", ""):
        from agent_cli.run_all import run_all
        return run_all(args.steps, args.answers)
    if key == ("share", "submit"):
        return editing.share_submit()
    if key == ("share", "publish"):
        return editing.share_publish(args.force)
    raise CliError(f"unknown command {' '.join(key)}", code="usage")


def run(argv: list[str]) -> tuple[int, dict]:
    """(exit code, the JSON answer) of one command; what the app's functions
    print goes to stderr."""
    command = " ".join(argv[:2])
    try:
        with redirect_stdout(sys.stderr):
            args = build_parser().parse_args(argv)
            result = _dispatch(args)
    except CliError as exc:
        code = EXIT_LOCKED if exc.code == "locked" else EXIT_USAGE if exc.code == "usage" else EXIT_FAILED
        return code, {"ok": False, "command": command, "error": str(exc), "code": exc.code, **exc.data}
    except SystemExit as exc:  # --help
        return int(exc.code or 0), {"ok": exc.code in (0, None), "command": command}
    return 0, {"ok": True, "command": command, **result}


def main(argv: list[str] | None = None) -> int:
    # The JSON goes to the real stdout; anything else written there - the
    # app's prints, a subprocess (yt-dlp) - to stderr
    out = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8")
    sys.stdout.flush()
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    code, result = run(sys.argv[1:] if argv is None else argv)
    out.write(json.dumps(result, ensure_ascii=False, indent=2, default=str) + "\n")
    out.flush()
    return code
