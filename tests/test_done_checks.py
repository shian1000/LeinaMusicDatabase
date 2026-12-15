"""checks.db (utils/database/done_checks.py): which step is done with which
song, artist or album - marks saved only when the music session commits,
dropped on a rollback, forgotten when a song, artist or album is renamed,
forget_when_changed(), and the old tag.db markers and data/*.json lists moved
in once. Temp-file SQLite; conftest gives every test its own checks.db."""

import json
import sqlite3
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

repo_root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "src"))

from config.constants import DONE_CHECK_ALBUM, DONE_CHECK_ARTIST
from utils.database import done_checks
from utils.database.datatables import Album, Artist, Base, Song
from utils.database.song_artists import merge_artist_synonyms

# conftest replaces it with a no-op for every test (it reads the owner's data/)
_import_old_marks = done_checks.import_old_marks


@pytest.fixture
def factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'music.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    done_checks.register_done_check_sync(factory)
    return factory


@pytest.fixture
def session(factory):
    s = factory()
    yield s
    s.close()


def _songs(session, *titles, artist="A"):
    artist = Artist(name=artist)
    songs = [Song(title=title, artist=artist) for title in titles]
    session.add_all(songs)
    session.commit()
    return songs


def _stored(step, kind="song") -> set:
    """What checks.db holds, read past any session."""
    return done_checks.done_ids(step, kind, session=_NoSession())


class _NoSession:
    info = {}


def test_marks_reach_the_file_only_when_the_session_commits(session):
    a, b = _songs(session, "One", "Two")
    done_checks.mark_done("covers", [a.id, b.id], session=session)

    assert done_checks.done_ids("covers", session=session) == {a.id, b.id}  # pending ones count
    assert _stored("covers") == set()
    session.commit()
    assert _stored("covers") == {a.id, b.id}


def test_a_rollback_drops_the_marks(session):
    a, = _songs(session, "One")
    done_checks.mark_done("covers", [a.id], session=session)
    session.rollback()
    session.commit()
    assert _stored("covers") == set()


def test_a_session_of_an_unregistered_factory_saves_them_too(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'other.db'}")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    done_checks.mark_done("versions", [7], session=s)
    s.commit()
    assert _stored("versions") == {7}


def test_a_renamed_song_loses_every_mark_but_the_step_renaming_it_keeps_its_own(session):
    a, b = _songs(session, "One", "Two")
    for step in ("covers", "versions", "spell_check"):
        done_checks.mark_done(step, [a.id, b.id], session=session)
    session.commit()

    a.title = "One!"
    done_checks.mark_done("spell_check", [a.id], session=session)  # the step that renamed it
    session.commit()

    assert _stored("covers") == _stored("versions") == {b.id}
    assert _stored("spell_check") == {a.id, b.id}


def test_a_renamed_artist_forgets_itself_and_its_songs(session):
    a, b = _songs(session, "One", "Two")
    other, = _songs(session, "Three", artist="B")
    done_checks.mark_done("covers", [a.id, b.id, other.id], session=session)
    done_checks.mark_done("split_artists", [a.artist.id, other.artist.id], DONE_CHECK_ARTIST, session)
    session.commit()

    a.artist.name = "A2"
    session.commit()

    assert _stored("covers") == {other.id}
    assert _stored("split_artists", DONE_CHECK_ARTIST) == {other.artist.id}


def test_other_names_of_an_artist_forget_only_the_artist(session):
    a, = _songs(session, "One")
    done_checks.mark_done("covers", [a.id], session=session)
    done_checks.mark_done("duplicated_artists", [a.artist.id], DONE_CHECK_ARTIST, session)
    session.commit()

    a.artist.synonyms = "Another"
    session.commit()

    assert _stored("covers") == {a.id}
    assert _stored("duplicated_artists", DONE_CHECK_ARTIST) == set()


def test_a_changed_album_text_forgets_only_the_album_steps(session):
    a, = _songs(session, "One")
    for step in ("soundtracks", "shared_albums", "covers"):
        done_checks.mark_done(step, [a.id], session=session)
    session.commit()

    a.album = "Some OST"
    session.commit()

    assert _stored("soundtracks") == _stored("shared_albums") == set()
    assert _stored("covers") == {a.id}


def test_a_retitled_new_or_deleted_album_forgets_its_marks(session):
    artist = Artist(name="A")
    album = Album(title="First", artist=artist)
    session.add(album)
    session.commit()
    done_checks.mark_done("incomplete_albums", [album.id], DONE_CHECK_ALBUM, session)
    session.commit()

    album.title = "Second"
    session.commit()
    assert _stored("incomplete_albums", DONE_CHECK_ALBUM) == set()

    # An id SQLite may hand out again: a new row never inherits a mark
    done_checks.mark_done("incomplete_albums", [album.id + 1], DONE_CHECK_ALBUM, session)
    session.commit()
    session.add(Album(title="Third", artist=artist))
    session.commit()
    assert _stored("incomplete_albums", DONE_CHECK_ALBUM) == set()


def test_merging_artists_forgets_both_and_their_songs(session):
    a, = _songs(session, "One", artist="Ball & Chain")
    b, = _songs(session, "One", artist="Ball And Chain")
    keep, = _songs(session, "Other", artist="C")
    done_checks.mark_done("spelling_duplicates", [a.id, b.id, keep.id], session=session)
    session.commit()

    merge_artist_synonyms(a.artist, b.artist)
    session.commit()

    assert _stored("spelling_duplicates") == {keep.id}


def test_forget_and_forget_step(session):
    a, b = _songs(session, "One", "Two")
    for step in ("covers", "versions"):
        done_checks.mark_done(step, [a.id, b.id], session=session)
    session.commit()

    done_checks.forget([a.id], session=session)  # every step of one song
    session.commit()
    assert _stored("covers") == _stored("versions") == {b.id}

    done_checks.forget_step("versions")  # at once
    assert _stored("versions") == set() and _stored("covers") == {b.id}


def test_forget_when_changed_keeps_the_marks_while_the_inputs_stay(session):
    a, = _songs(session, "One")
    done_checks.mark_done("clean_names", [a.id], session=session)
    session.commit()
    # None remembered yet: told so (True), nothing forgotten
    assert done_checks.forget_when_changed("clean_names", done_checks.fingerprint(["nfc"])) is True
    assert _stored("clean_names") == {a.id}

    assert done_checks.forget_when_changed("clean_names", done_checks.fingerprint(["nfc"])) is False
    assert _stored("clean_names") == {a.id}
    assert done_checks.forget_when_changed("clean_names", done_checks.fingerprint(["nfc", "whitespace"])) is True
    assert _stored("clean_names") == set()


def test_reading_never_creates_the_file():
    assert done_checks.done_ids("covers", session=_NoSession()) == set()
    assert not Path(done_checks.CHECKS_DB_PATH).exists()


# ==================== questions waiting for the owner ====================

def _question(step, ids, **kw):
    return done_checks.Question(step, ids, f"label {ids}", "What?", **kw)


def test_a_question_waits_for_the_commit_and_its_step_skips_its_items(session):
    a, b, c = _songs(session, "One", "Two", "Three")
    done_checks.ask_later([_question("albums", [a.id], saves="album", proposals=[("X (Google)", "X")]),
                           _question("years", [b.id, c.id])], session=session)

    assert done_checks.done_ids("albums", session=session) == {a.id}  # waiting ones count
    assert done_checks.pending_questions() == []
    session.commit()
    first, second = done_checks.pending_questions()
    assert (first.step, first.ids, first.saves, first.proposals) == ("albums", [a.id], "album", [("X (Google)", "X")])
    assert (second.step, second.ids, second.saves) == ("years", [b.id, c.id], None)
    assert _stored("years") == {b.id, c.id}


def test_asked_again_the_newer_question_keeps_an_older_proposal(session):
    a, = _songs(session, "One")
    done_checks.ask_later([_question("genres", [a.id], proposals=[("rock", "rock")])], session=session)
    session.commit()
    done_checks.ask_later([done_checks.Question("genres", [a.id], "One", "Typed?", typed=True)], session=session)
    session.commit()

    question, = done_checks.pending_questions()
    assert (question.question, question.typed, question.proposals) == ("Typed?", True, [("rock", "rock")])


def test_settling_marks_it_done_and_a_rollback_keeps_it(session):
    a, b = _songs(session, "One", "Two")
    done_checks.ask_later([_question("covers", [a.id]), _question("covers", [b.id])], session=session)
    session.commit()
    first, second = done_checks.pending_questions()

    done_checks.settle(first, session)
    session.rollback()
    assert len(done_checks.pending_questions()) == 2
    done_checks.settle(first, session)
    session.commit()

    assert [q.ids for q in done_checks.pending_questions()] == [[b.id]]
    assert _stored("covers") == {a.id, b.id}  # a done, b waiting


def test_a_renamed_song_or_a_forgotten_step_drops_its_questions(session):
    a, b = _songs(session, "One", "Two")
    done_checks.ask_later([_question("covers", [a.id]), _question("versions", [a.id, b.id]),
                           _question("lyrics", [b.id])], session=session)
    session.commit()

    a.title = "One!"  # asked about as it's named now
    session.commit()
    assert [(q.step, q.ids) for q in done_checks.pending_questions()] == [("lyrics", [b.id])]
    done_checks.forget_step("lyrics")
    assert done_checks.pending_questions() == []


def test_a_checks_db_without_the_table_still_takes_the_marks(session):
    # The automation may run the new code before the app has migrated checks.db
    a, = _songs(session, "One")  # a new artist's commit creates checks.db
    conn = sqlite3.connect(str(done_checks.CHECKS_DB_PATH))
    with conn:
        conn.execute("DROP TABLE pending_questions")
    conn.close()

    done_checks.mark_done("covers", [a.id], session=session)
    done_checks.ask_later([_question("covers", [a.id])], session=session)
    session.commit()

    assert _stored("covers") == {a.id} and done_checks.pending_questions() == []


def test_the_old_markers_and_lists_move_in_once(tmp_path, monkeypatch):
    tag_db, music_db = tmp_path / "tag.db", tmp_path / "music.db"
    tags = sqlite3.connect(tag_db)
    tags.executescript("""
        CREATE TABLE tags (id INTEGER PRIMARY KEY, name TEXT, kind TEXT);
        CREATE TABLE song_tags (id INTEGER PRIMARY KEY, song_id INTEGER, tag_id INTEGER);
        INSERT INTO tags VALUES (1, 'spellchecked', 'marker'), (2, 'year_checked', 'marker'),
                                (3, 'workout', 'marker'), (4, 'Chill', 'mood');
        INSERT INTO song_tags (song_id, tag_id) VALUES (10, 1), (11, 1), (10, 2), (12, 3), (12, 4);
    """)
    tags.commit()
    tags.close()
    music = sqlite3.connect(music_db)
    music.executescript("CREATE TABLE artists (id INTEGER PRIMARY KEY, name TEXT);"
                        "INSERT INTO artists VALUES (5, 'Simon & Garfunkel'), (6, 'Adele');")
    music.close()
    files = {
        "SWAPPED_SONG_IGNORE_FILE": [20, "x"],
        "FULL_ALBUM_IGNORE_FILE": [21],
        "SONGLESS_ARTIST_IGNORE_FILE": [7],
        "SONG_DUPLICATE_IGNORE_FILE": [[22, 23]],
        "SHOWCASE_IGNORE_FILE": [[5, 24], [5]],
        "ALBUM_TRACKS_CHECKED_FILE": {"30": "2026-11-01T10:00:00+01:00"},
        "AUTOMATION_MISSES_FILE": {"lyrics": {"25": "2026-12-01T10:00:00+01:00"}, "unknown": {"26": "x"}},
        "ARTIST_SPLIT_IGNORE_FILE": ["simon garfunkel"],
    }
    for name, value in files.items():
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(value))
        monkeypatch.setattr(done_checks, name, path)
    monkeypatch.setattr(done_checks, "DB_FILES", {**done_checks.DB_FILES, "tag": tag_db, "music": music_db})
    monkeypatch.setattr(done_checks, "import_old_marks", _import_old_marks)

    done_checks.forget_step("anything")  # reading or forgetting never creates it
    done_checks.forget_when_changed("clean_names", "a")  # this does, moving the old marks in

    assert _stored("spell_check") == {10, 11}
    assert _stored("stored_years") == {10}
    assert _stored("swapped_songs") == {20}
    assert _stored("full_albums") == {21}
    assert _stored("songless_artists", DONE_CHECK_ARTIST) == {7}
    assert _stored("duplicated_songs") == {22, 23}
    assert _stored("showcase_artists") == {24}
    assert _stored("incomplete_albums", DONE_CHECK_ALBUM) == {30}
    assert _stored("lyrics") == {25}
    assert _stored("split_artists", DONE_CHECK_ARTIST) == {5}
    # The markers left tag.db; a tag added by hand and the moods stayed
    tags = sqlite3.connect(tag_db)
    assert [n for (n,) in tags.execute("SELECT name FROM tags ORDER BY id")] == ["workout", "Chill"]
    assert tags.execute("SELECT count(*) FROM song_tags").fetchone() == (2,)
    tags.close()


# ==================== answering pending questions by rules ====================

def _rules(monkeypatch, user_rules=(), rules=None):
    from utils.common import automation_settings
    monkeypatch.setattr(automation_settings, "_config",
                        lambda: {"user_rules": list(user_rules), "rules": rules or {}})


def _owner_rule(question, fact, op, value):
    return {"name": "mine", "question": question, "on": True,
            "conditions": [{"fact": fact, "op": op, "value": value}]}


def test_a_question_keeps_its_rule_and_facts_and_a_rule_added_later_answers_it(session, monkeypatch):
    # Asked unattended with no rule taking it: kept with the rule and facts
    # it was asked with (migration 0003), so the owner's rule added later
    # answers it - the timer, the menu and mdcli `pending rules`
    from utils.ui import pending_review, prompts
    near, far = _songs(session, "Near", "Far")
    near.year = far.year = 2020
    session.commit()
    facts = {near.id: {"years_later": 1}, far.id: {"years_later": 30}}
    _rules(monkeypatch)
    with prompts.unattended():
        prompts.tick_items("Fix the years?", [near, far], lambda s: s.title, checked=True, rule="stored_years",
                           facts=lambda s: facts[s.id],
                           later=lambda s: done_checks.Question("stored_years", [s.id], s.title, "Year?",
                                                                proposals=[("2019", 2019)], saves="year_change"))
    asked = {q.label: q for q in done_checks.pending_questions("stored_years")}
    assert (asked["Near"].rule, asked["Near"].facts) == ("stored_years", {"years_later": 1})

    assert pending_review.apply_rules(session) == []  # no rule takes it yet

    _rules(monkeypatch, [_owner_rule("stored_years", "years_later", "<=", 2)])
    answered = pending_review.apply_rules(session)
    session.commit()
    assert [(q.label, value, rule, by) for q, value, rule, by, _ in answered] == [("Near", 2019, "stored_years", "mine")]
    assert (near.year, far.year) == (2019, 2020)
    assert [q.label for q in done_checks.pending_questions("stored_years")] == ["Far"]
    assert near.id in _stored("stored_years")


def test_a_genre_question_takes_what_its_album_shares_by_now(session, monkeypatch):
    # Left while the album's songs were all being looked up at once: the
    # album's genres are read again, the built-in rule taking them when on
    from utils.ui import genre_review, pending_review
    monkeypatch.setattr(genre_review, "load_misses", lambda: {})
    artist = Artist(name="Band")
    album = Album(title="Record", artist=artist)
    songs = [Song(title=t, artist=artist, album="Record", album_entry=album) for t in ("One", "Two", "Three", "Four")]
    session.add_all([album, *songs])
    session.commit()
    done_checks.ask_later([done_checks.Question("genres", [songs[0].id], "Band - One", "Genre?",
                                                proposals=[("pop", "pop")], saves="genre")])
    _rules(monkeypatch, rules={"genres_album_songs": True})
    assert pending_review.apply_rules(session) == []  # the album's songs have no genre yet

    for song in songs[1:]:
        song.genre = "indie rock"
    session.commit()
    answered = pending_review.apply_rules(session)
    session.commit()
    assert [(value, rule, by) for _, value, rule, by, _ in answered] == [("indie rock", "genres_album_songs", None)]
    assert songs[0].genre == "indie rock" and done_checks.pending_questions("genres") == []
