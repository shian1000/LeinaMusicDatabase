"""MusicDatabase's side of the automation log (musicdatabase_core/automation_log.py,
read by MDB Portable through the sharing server): a run of the automation
(auto_resolve_requests.py) recorded around its parts, and its changes - the
request pass's auto_report entries and what the Run all steps' lists took
(prompts.Taken) - as entries naming the run, step, rule and the songs /
album / artist each is about, with their ids and names as they are then."""

from contextlib import contextmanager

from config.constants import AUTOMATION_RULE_LABELS, RUN_ALL_STEP_LABELS
from musicdatabase_core import automation_log as core
from musicdatabase_core.file_tools import now_iso
from utils.common.debug import flog
from utils.database.datatables import Album, Artist, Song

STEP_KEYS = {label: key for key, label in RUN_ALL_STEP_LABELS.items()}
# Where an object's songs / album / artist are found (subject_of())
_HOLDERS = ("song", "songs", "album", "artist", "row", "existing")


def log_path():
    from utils.database.inbox_requests import INBOX_DIR
    return INBOX_DIR / core.LOG_FILE if INBOX_DIR is not None else None


@contextmanager
def logged_run():
    """A core.RunLog for the run inside, started now and ended as it ends:
    "failed" on an exception (re-raised), "app_waiting" when MusicDatabase
    waits to start (the steps stopped), else "done". Without an inbox folder
    nothing is written."""
    from utils.database.app_lock import app_waiting
    path = log_path()
    log = core.RunLog(path)
    log.broken = path is None or not path.parent.is_dir()
    log.start()
    try:
        yield log
    except BaseException as exc:
        log.end(core.FAILED, error=f"{type(exc).__name__}: {exc}")
        raise
    log.end(core.APP_WAITING if app_waiting() else core.DONE)


def subject_of(value) -> dict | None:
    """{"songs", "album", "artist"} of what `value` is about: the Songs,
    Albums and Artists it is or holds (a tuple's items, an object's or a
    dict's song / songs / album / artist / row), as they are now. An album
    and artist missing are taken from the songs when they all share one.
    None when it names none (or a row is gone)."""
    found = {Song: {}, Album: {}, Artist: {}}

    def visit(v, depth):
        if v is None or depth > 3 or isinstance(v, (str, bytes, int, float)):
            return
        for model in found:
            if isinstance(v, model):
                found[model].setdefault(v.id, v)
                return
        if hasattr(v, "__table__"):
            return  # another table's row (a Project's songs would be all of them)
        if isinstance(v, (list, tuple, set, frozenset)):
            for x in v:
                visit(x, depth + 1)
            return
        for name in _HOLDERS:
            visit(v.get(name) if isinstance(v, dict) else getattr(v, name, None), depth + 1)

    try:
        visit(value, 0)
        songs, albums, artists = (list(found[model].values()) for model in (Song, Album, Artist))
        if not (songs or albums or artists):
            return None
        album = albums[0] if albums else None
        if album is None and songs and len({s.album_id for s in songs}) == 1:
            album = songs[0].album_entry
        artist = artists[0] if artists else (album.artist if album is not None and album.artist_id else None)
        if artist is None and songs and len({s.artist_id for s in songs}) == 1:
            artist = songs[0].artist
        return {
            "album": {"id": album.id, "title": album.title, "artist": album.artist.name if album.artist else None}
            if album is not None else None,
            "artist": {"id": artist.id, "name": artist.name} if artist is not None else None,
            "songs": [{"id": s.id, "artist": s.artist.name if s.artist else None, "title": s.title} for s in songs],
        }
    except Exception as exc:  # a row deleted or merged since: the entry keeps its text
        flog(f"Automation log: what an item is about can't be read: {exc!r}")
        return None


def settle(taken) -> None:
    """Each Taken's subject, read while the step's session is still open -
    the songs a list added have their ids only once the step is done."""
    for item in taken:
        if getattr(item, "subject", False) is None and item.item is not None:
            item.subject = subject_of(item.item)


def rule_fields(rule: str | None, owner: str | None) -> dict:
    """The entry's rule: the question's key, and the built-in rule's label or
    the name of the owner's rule (`owner`) that took it."""
    return {"rule": rule, "rule_label": (owner or AUTOMATION_RULE_LABELS.get(rule, rule)) if rule else None,
            "rule_owner": bool(rule and owner)}


def taken_fields(taken) -> dict:
    """What a prompts.Taken adds to its entry."""
    return {**rule_fields(getattr(taken, "rule", None), getattr(taken, "owner", None)),
            **(getattr(taken, "subject", None) or {}), "facts": getattr(taken, "facts", None)}


def step_entries(taken, at: str | None = None) -> list[dict]:
    """The Run all steps' Taken items as entries (kind "clean_up")."""
    at = at or now_iso()
    return [{"at": at, "kind": "clean_up", "step": STEP_KEYS.get(item[0]), "step_label": item[0],
             "text": f"{item[0]}: {item[1]}", **taken_fields(item)} for item in taken]


def request_entries(session, changes: list[dict]) -> list[dict]:
    """The request pass's auto_report entries (AutoResult.changes) as
    entries: step "requests", the rule and subject their "log" holds, else
    the song of their song_id as it is now."""
    entries = []
    for change in changes:
        log = change.get("log") or {}
        entry = {"step": "requests", "step_label": RUN_ALL_STEP_LABELS["requests"], **rule_fields(None, None),
                 **{k: v for k, v in change.items() if k not in ("log", "shown")}, **log}
        if "songs" not in entry and change.get("song_id"):
            try:
                entry.update(subject_of(session.get(Song, change["song_id"])) or {})
            except Exception as exc:  # the change is saved already; its entry keeps the text
                flog(f"Automation log: song {change['song_id']} can't be read: {exc!r}")
        entries.append(entry)
    return entries
