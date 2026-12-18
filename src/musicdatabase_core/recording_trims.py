"""Where a recording's music starts and ends (Leina Radio's `recording_trims`
requests; app hand-off musicdatabase-recording-trims.md, ours
docs/handoffs/recording-trims-for-musicdatabaseapp.md): the one check of a
trim's values, shared by MDHS's inbox (utils/database/recording_trims.py)
and MDW's vetting. Standard library only."""

import re
from datetime import datetime

from .lyrics_timing import RECORDING_KINDS, RECORDING_SERVER, RECORDING_YOUTUBE

# Longer than any recording: a time past it is a bug on the phone
MAX_TRIM_MS = 24 * 3600 * 1000
VIDEO_ID_RE = re.compile(r"[A-Za-z0-9_-]{11}")
FILE_ID_RE = re.compile(r"[1-9][0-9]{0,17}")


def trim_problem(kind, recording_id, start_ms, end_ms, duration_ms=None, set_at=None) -> str | None:
    """Why the trim can't be stored, or None. Both times None = a cleared
    trim (valid); `set_at`, when given, must be an ISO-8601 time (the
    latest one wins). Never names the values (it goes to logs and the phone)."""
    if set_at is not None:
        try:
            datetime.fromisoformat(set_at)
        except (TypeError, ValueError):
            return "a set_at that isn't an ISO-8601 time"
    if kind not in RECORDING_KINDS:
        return "a kind of recording that isn't youtube / server"
    shape = VIDEO_ID_RE if kind == RECORDING_YOUTUBE else FILE_ID_RE
    if not isinstance(recording_id, str) or not shape.fullmatch(recording_id):
        return f"a {kind} recording id of the wrong shape"
    for name, value in (("start", start_ms), ("end", end_ms), ("length", duration_ms)):
        if value is None:
            continue
        if not isinstance(value, int) or isinstance(value, bool):
            return f"a {name} that isn't whole milliseconds"
        if not 0 <= value <= MAX_TRIM_MS:
            return f"a {name} below zero or past {MAX_TRIM_MS} ms"
    if start_ms is not None and end_ms is not None and end_ms <= start_ms:
        return "an end not after the start"
    if duration_ms and ((start_ms or 0) >= duration_ms or (end_ms is not None and end_ms > duration_ms)):
        return "a time past the recording's length"
    return None


__all__ = ["MAX_TRIM_MS", "RECORDING_SERVER", "RECORDING_YOUTUBE", "trim_problem"]
