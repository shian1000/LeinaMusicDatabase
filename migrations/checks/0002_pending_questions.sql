-- checks.db: the questions a step asked about one song / artist / album (or a
-- few together: an album's songs) that the owner left unanswered - "no", an
-- empty answer, an unticked item, a cancelled list, or the automation with no
-- rule taking it. The step doesn't ask about nor look those items up again;
-- they wait in Manage database -> "Pending questions" (mdcli `pending`) until
-- the owner answers (the step's own save, then a done_checks mark) or
-- dismisses one (a mark, nothing saved). Renaming an item, or "Look at
-- everything again" for its step, drops its questions with its marks.
-- Built by utils/database/done_checks.py (ask_later()); only added, nothing
-- existing changes.

CREATE TABLE pending_questions (
	id        INTEGER PRIMARY KEY,
	step      TEXT NOT NULL,      -- constants.DONE_CHECK_LABELS key
	kind      TEXT NOT NULL,      -- 'song' / 'artist' / 'album'
	item_ids  TEXT NOT NULL,      -- JSON list of music.db ids the question is about
	label     TEXT NOT NULL,      -- what it is about, as the step showed it ("Artist - Title")
	question  TEXT NOT NULL,      -- the step's question
	saves     TEXT,               -- how an answer is saved (pending_review.SAVES key); NULL = asked again by its step
	proposals TEXT NOT NULL DEFAULT '[]',  -- JSON [[label, value], ...] the step offered
	typed     INTEGER NOT NULL DEFAULT 0,  -- 1 = a value may be typed instead
	facts     TEXT,               -- JSON facts the automation's rules saw, if any
	asked_at  TEXT NOT NULL,      -- UTC 'YYYY-MM-DD HH:MM:SS'
	UNIQUE (step, kind, item_ids)
);
CREATE INDEX idx_pending_questions_step ON pending_questions (step, kind);
