"""YouTube videos' lengths in music.db's youtube_video_durations (migration
0017), by video id: asked from the YouTube Data API once, since a video's
length never changes. "Find full albums" reads them; Leina Radio joins them
on songs.youtube_video_id (playlist lengths).

A live or upcoming stream says 0 - its length is still to come - and a video
YouTube doesn't list (gone, private) has none, so neither is stored and both
are asked about again next time.
"""
from utils.database.additional_videos import additional_video_ids
from utils.database.datatables import YoutubeVideoDuration
from config.constants import NO_VIDEO_SENTINEL, SONG_REQUEST_FAR_LENGTH_RATIO
from utils.youtube.manage_youtube_playlists import video_durations_via_api

_IN_CHUNK = 500  # SQLite's bound-parameter limit


def stored_video_durations(session, video_ids) -> dict:
    """{video id: seconds} of the given videos music.db already knows."""
    ids = list(dict.fromkeys(v for v in video_ids if v and v != NO_VIDEO_SENTINEL))
    found = {}
    for start in range(0, len(ids), _IN_CHUNK):
        rows = (session.query(YoutubeVideoDuration.video_id, YoutubeVideoDuration.duration_s)
                .filter(YoutubeVideoDuration.video_id.in_(ids[start:start + _IN_CHUNK])))
        found.update(dict(rows))
    return found


def store_video_durations(session, durations: dict, commit: bool = True) -> None:
    """Saves the lengths (0 left out) and commits them; `commit` False leaves
    that to the caller (the inbox's song requests, whose caller commits)."""
    for video_id, seconds in durations.items():
        if video_id and seconds and seconds > 0:
            session.merge(YoutubeVideoDuration(video_id=video_id, duration_s=seconds))
    if commit:
        session.commit()


def nearest_length(session, song, duration_s: int | None, file_lengths=()) -> int | None:
    """The known length of `song` (its videos', `file_lengths` of its library
    files) nearest to `duration_s`; None when either isn't known."""
    videos = stored_video_durations(session, [song.youtube_video_id, *additional_video_ids(session, song.id)])
    known = [length for length in (*videos.values(), *file_lengths) if length]
    return min(known, key=lambda length: abs(length - duration_s)) if duration_s and known else None


def lengths_far_apart(a: int | None, b: int | None) -> bool:
    """Whether two known lengths are too far apart for a clip or an edit of
    one recording: by SONG_REQUEST_FAR_LENGTH_RATIO of the longer or more."""
    return bool(a and b) and abs(a - b) >= SONG_REQUEST_FAR_LENGTH_RATIO * max(a, b)


def video_durations(session, video_ids, commit: bool = True) -> dict | None:
    """{video id: seconds}: music.db's lengths, the YouTube API asked only
    about the rest (and those stored). None when some are unknown and the API
    can't be used or failed - what it gave before failing is still stored."""
    ids = list(dict.fromkeys(v for v in video_ids if v and v != NO_VIDEO_SENTINEL))
    known = stored_video_durations(session, ids)
    missing = [v for v in ids if v not in known]
    if not missing:
        return known
    fetched = video_durations_via_api(missing, on_found=lambda batch: store_video_durations(session, batch, commit))
    if fetched is None:
        return None
    return {**known, **fetched}
