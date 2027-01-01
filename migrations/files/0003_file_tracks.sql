-- The songs inside one library file, by files.id: the same as music.db's
-- youtube_video_tracks / youtube_video_tracklists (migration music/0031) for
-- the server's files. Private - never in music.db, which would publish the
-- library's file ids. song_id follows merges and deletions through
-- musicdatabase_core/song_id_replay.py. utils/database/recording_tracklists.py.
CREATE TABLE IF NOT EXISTS file_tracks (
	file_id  INTEGER NOT NULL,
	start_ms INTEGER NOT NULL,
	song_id  INTEGER,
	title    TEXT NOT NULL,
	artist   TEXT,
	muted    INTEGER,
	PRIMARY KEY (file_id, start_ms)
);

CREATE INDEX IF NOT EXISTS idx_file_tracks_song_id ON file_tracks (song_id);

CREATE TABLE IF NOT EXISTS file_tracklists (
	file_id      INTEGER PRIMARY KEY NOT NULL,
	set_at       TEXT NOT NULL,
	set_by_owner INTEGER
);
