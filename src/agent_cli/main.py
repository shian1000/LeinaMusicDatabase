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
    setter.add_argument("--clear", action="store_true", help="empty the field (album: also album row, track, disc)")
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
    delete = sub.add_parser("delete")
    delete.add_argument("id", type=int)
    delete.add_argument("--requests", choices=("reject", "keep"),
                        help="needed when Leina Radio asked for the song")
    delete.add_argument("--anyway", action="store_true", help="delete although it is used (playlists, moods, ...)")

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

    share = groups.add_parser("share", help="Settings -> Server")
    sub = share.add_subparsers(dest="action", required=True, parser_class=_Parser)
    sub.add_parser("submit", help="Submit database for sharing")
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
    if key == ("song", "delete"):
        return editing.song_delete(args.id, args.requests, args.anyway)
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
    if key == ("share", "submit"):
        return editing.share_submit()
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
