-- The songs inside one YouTube video (a compilation in one recording,
-- songs.kind = 'full_album'): which song starts when, set from Leina Radio
-- (its requests' recording_tracklists) or by the owner (Song actions ->
-- "Songs inside a recording", mdcli song tracks). By video, like
-- youtube_video_trims. utils/database/recording_tracklists.py, app hand-off
-- musicdatabase-recording-tracklists.md. Public: times and names of a public video.
CREATE TABLE IF NOT EXISTS youtube_video_tracks (
	video_id TEXT NOT NULL,
	start_ms INTEGER NOT NULL,
	song_id  INTEGER,        -- songs.id; NULL = not in music.db (matched again as songs are added)
	title    TEXT NOT NULL,  -- title / artist as typed, not music.db's
	artist   TEXT,
	muted    INTEGER,        -- 1 = the upload has no sound there
	PRIMARY KEY (video_id, start_ms)
);

CREATE INDEX IF NOT EXISTS ix_youtube_video_tracks_song_id ON youtube_video_tracks (song_id);

-- One row per list ever set, so a cleared one (no tracks) is remembered too:
-- an older list arriving later doesn't bring it back. set_by_owner 1 = the
-- owner's, never replaced by Leina Radio's (NULLed in the public copy).
CREATE TABLE IF NOT EXISTS youtube_video_tracklists (
	video_id     TEXT PRIMARY KEY NOT NULL,
	set_at       TEXT NOT NULL,
	set_by_owner INTEGER
);

-- song_id stays a current songs.id: a merged song's entries move to the kept
-- song, a deleted song's keep their names.
CREATE TRIGGER IF NOT EXISTS youtube_video_tracks_follow_songs
AFTER INSERT ON song_id_changes
BEGIN
	UPDATE youtube_video_tracks SET song_id = NEW.new_song_id WHERE song_id = NEW.old_song_id;
END;
