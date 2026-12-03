-- checks.db: which clean-up or lookup step is done with which song, artist or
-- album, so that step never looks at it again. Built by
-- utils/database/done_checks.py; a new checks.db gets its whole schema from
-- this track (no bootstrap). Never shared with Leina Radio nor published.
-- Replaces tag.db's markers (spellchecked, album_checked, project_checked,
-- cover_checked, version_checked, year_checked) and the data/*.json lists of
-- items a review was told to leave alone, moved here once at the start this
-- migration lands (done_checks.import_old_marks()).

CREATE TABLE done_checks (
	step    TEXT NOT NULL,     -- constants.DONE_CHECK_LABELS key ("spell_check", "covers", ...)
	kind    TEXT NOT NULL,     -- 'song' / 'artist' / 'album'
	item_id INTEGER NOT NULL,  -- music.db songs.id / artists.id / albums.id
	done_at TEXT NOT NULL,     -- UTC 'YYYY-MM-DD HH:MM:SS'
	PRIMARY KEY (step, kind, item_id)
) WITHOUT ROWID;
-- Forgetting every step of one item (a renamed song, Song actions -> "Remove check protection")
CREATE INDEX idx_done_checks_item ON done_checks (kind, item_id);

-- What a step compared against when it marked (a hash of Settings -> "Name
-- cleanup"'s switches, of the showcase word list, ...): when it differs, the
-- step's marks are forgotten and it looks at everything again
-- (done_checks.forget_when_changed()).
CREATE TABLE step_inputs (
	step        TEXT PRIMARY KEY,
	fingerprint TEXT NOT NULL
);
