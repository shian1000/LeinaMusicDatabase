-- Where a library file's music starts and ends, by files.id: the same as
-- music.db's youtube_video_trims (migration music/0030) for the server's
-- files. Private - never in music.db, which would publish the library's file
-- ids. set_by_owner as there (1 = the owner's, never replaced by Leina
-- Radio's). A table of its own, so the library scan never touches it; a moved or
-- renamed file is a new row and loses its trim. utils/database/recording_trims.py.
CREATE TABLE IF NOT EXISTS file_trims (
	file_id  INTEGER PRIMARY KEY NOT NULL,
	start_ms INTEGER,
	end_ms   INTEGER,
	set_at   TEXT NOT NULL,
	set_by_owner INTEGER
);
