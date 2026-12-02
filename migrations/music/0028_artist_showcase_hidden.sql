-- Artists Leina Radio keeps off the places it fills by itself (Home's "Nowe w
-- bazie", Odkrywaj): 1 = keep off, a song counting as kept off when any of its
-- artists is. Nothing else changes - search, playlists, moods keep every song.
-- Always the owner's decision (Manage database -> "Find artists to keep off
-- Leina Radio's showcase", utils/database/showcase.py); merges keep it, a
-- divided artist's parts are asked. Published like the other artist columns.
-- The app's hand-off: MusicDatabaseApp docs/handoffs/musicdatabase-showcase-artists.md.
ALTER TABLE artists ADD COLUMN showcase_hidden INTEGER NOT NULL DEFAULT 0;
