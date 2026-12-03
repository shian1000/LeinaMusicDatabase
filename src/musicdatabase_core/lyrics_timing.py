"""Lyrics timing offsets per recording (lyrics.db's lyrics_offsets, migration
lyrics/0005): how far Leina Radio shifts a song's synced lines for one
recording of it - a library file (files.id) or a YouTube video. The rules:
MDHS's utils/database/lyrics_offsets.py; the phone's side:
docs/handoffs/lyrics-offsets-for-musicdatabaseapp.md. Standard library only:
the sharing server serves them with the lyrics (GET /lyrics/<id>)."""

import hashlib
import sqlite3

RECORDING_SERVER = "server"  # a library file the server plays, by files.id
RECORDING_YOUTUBE = "youtube"  # a YouTube video, by its id
RECORDING_KINDS = (RECORDING_SERVER, RECORDING_YOUTUBE)
# Larger than any real shift: a value past it is a bug on the phone
MAX_OFFSET_MS = 300_000


def synced_hash(text: str | None) -> str | None:
    """The hash an offset is set against: sha256 (lowercase hex) of the synced
    LRC text in UTF-8, its line ends turned into "\\n" and trailing white
    space dropped. None for no text. The phone computes the same value."""
    if not text:
        return None
    text = text.replace("\r\n", "\n").replace("\r", "\n").rstrip()
    return hashlib.sha256(text.encode("utf-8")).hexdigest() if text else None


def recording_key(kind: str, recording_id) -> str:
    """"youtube:<video id>" / "server:<files.id>" - the keys of the answer's "offsets"."""
    return f"{kind}:{recording_id}"


def served_offsets(conn, song_id: int, synced: str | None) -> dict:
    """{recording_key(): offset_ms} of the song's offsets set against the
    synced lines it has now; an offset set against other lines is left out.
    {} without synced lines, or in a lyrics.db from before the table."""
    current = synced_hash(synced)
    if current is None:
        return {}
    try:
        rows = conn.execute("SELECT recording_kind, recording_id, offset_ms FROM lyrics_offsets "
                            "WHERE song_id = ? AND synced_hash = ? ORDER BY recording_kind, recording_id",
                            (song_id, current)).fetchall()
    except sqlite3.OperationalError:
        return {}  # a lyrics.db from before migration 0005
    return {recording_key(kind, recording_id): offset for kind, recording_id, offset in rows}
