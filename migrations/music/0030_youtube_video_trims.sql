-- Where a YouTube video's music starts and ends, set from Leina Radio (its
-- requests' recording_trims, utils/database/recording_trims.py) or by the
-- owner (Song actions -> "Start and end of recordings", mdcli song trim).
-- Keyed by video, not song, like youtube_video_durations: a changed link
-- never brings the old video's trim along, and merges / deletions of songs
-- don't touch it. NULL start = at the very start, NULL end = at the very
-- end. set_by_owner 1 = the owner set it in MusicDatabase: Leina Radio's
-- trims never replace it, and a cleared one stays as a row with neither time
-- (which Leina Radio ignores); NULL = from Leina Radio, whose cleared trim
-- deletes the row. Not in the public copy (NULLed there). Public:
-- only times of a public video (app hand-off musicdatabase-recording-trims.md,
-- docs/handoffs/recording-trims-for-musicdatabaseapp.md).
CREATE TABLE IF NOT EXISTS youtube_video_trims (
	video_id TEXT PRIMARY KEY NOT NULL,
	start_ms INTEGER,
	end_ms   INTEGER,
	set_at   TEXT NOT NULL,
	set_by_owner INTEGER
);
