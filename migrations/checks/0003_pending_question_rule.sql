-- checks.db: which automation rule (constants.AUTOMATION_QUESTIONS key) a
-- pending question was asked under, kept with its facts, so the owner's rules
-- made later can still answer it (pending_review.apply_rules()): before, the
-- genres' and lyrics' questions kept neither and waited for the owner whatever
-- rule he added (4,838 genre questions, 2026-12-15). NULL = asked under none.

ALTER TABLE pending_questions ADD COLUMN rule TEXT;
