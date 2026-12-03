-- Lyrics timing per recording (utils/database/lyrics_offsets.py): how far
-- Leina Radio shifts a song's synced lines for one recording of it, sent in
-- its requests' lyrics_offsets table and served with GET /lyrics/<song id>
-- (docs/handoffs/lyrics-offsets-for-musicdatabaseapp.md).
CREATE TABLE lyrics_offsets (
	song_id        INTEGER NOT NULL,    -- music.db songs.id, as lyrics.song_id
	recording_kind TEXT NOT NULL,       -- 'server' (a library file) / 'youtube' (a video)
	recording_id   TEXT NOT NULL,       -- files.id as text / the video id
	offset_ms      INTEGER NOT NULL,    -- + = the lines are shown later than their LRC times
	synced_hash    TEXT NOT NULL,       -- lyrics_timing.synced_hash() of the synced lines it was set against;
	                                    -- served only while lyrics.synced still has that hash
	set_by         TEXT,                -- the MusicDatabase user who sent it; NULL = not logged in
	set_at         TEXT NOT NULL,       -- when the phone set it (the newest wins)
	request_file   TEXT,                -- the inbox file it came in
	PRIMARY KEY (song_id, recording_kind, recording_id)
);

-- Offsets as they came in, until their song and lines are settled: a song
-- not in music.db yet (a song request waiting for the owner), lines Leina
-- Radio took from LRCLIB that MusicDatabase still has to fetch. Tried at
-- every automatic pass over the requests; dropped after LYRICS_OFFSET_WAIT_DAYS.
CREATE TABLE waiting_lyrics_offsets (
	request_file   TEXT NOT NULL,
	recording_kind TEXT NOT NULL,
	recording_id   TEXT NOT NULL,
	song_id        INTEGER,             -- songs.id as sent (followed through merges); NULL = not in music.db
	title          TEXT,                -- the song as Leina Radio showed it
	artist         TEXT,
	offset_ms      INTEGER NOT NULL,
	synced_hash    TEXT NOT NULL,
	lrclib_id      INTEGER,             -- the LRCLIB record the lines came from; NULL = from the server
	set_by         TEXT,
	set_at         TEXT NOT NULL,
	received_at    TEXT NOT NULL,       -- UTC 'YYYY-MM-DD HH:MM:SS'
	PRIMARY KEY (request_file, recording_kind, recording_id)
);
