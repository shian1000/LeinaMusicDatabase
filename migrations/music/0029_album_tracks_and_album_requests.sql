-- How many tracks an album has in all, every disc counted: what a tracklist
-- lookup (the get_album_tracks() discovery modules) said. NULL = not known
-- yet. Filled by Manage database -> "Fetch albums" and "Fill incomplete
-- albums" (utils/database/album_tracks.py), which also add the album's songs
-- music.db lacks. Published: Leina Radio may show an album as incomplete.
ALTER TABLE albums ADD COLUMN total_tracks INTEGER CHECK (total_tracks > 0);

-- Whole albums Leina Radio asked to have added (the `album_requests` table of
-- a request file, app hand-off musicdatabase-album-requests.md) that the owner
-- turned down, published so the phone doesn't ask for them again. artist /
-- album are as the request had them; the phone compares them normalized.
-- Written by utils/database/inbox_album_requests.py; a later request matching
-- a row is settled without asking.
CREATE TABLE IF NOT EXISTS rejected_album_requests (
	id               INTEGER PRIMARY KEY,
	artist           TEXT NOT NULL,
	album            TEXT NOT NULL,
	spotify_album_id TEXT,
	rejected_at      TEXT NOT NULL DEFAULT (datetime('now'))
);
