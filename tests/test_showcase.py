"""Artists kept off Leina Radio's showcase (artists.showcase_hidden): the word
matching, the candidates and the remembered "no", the review (never answered
by the automation), merges and splits keeping the flag. In-memory SQLite."""

import sys
from pathlib import Path

import pytest
import questionary
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

repo_root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "src"))

from utils.database import artist_splitting as split
from utils.database import done_checks, showcase
from utils.database.datatables import Artist, Base, Song
from utils.database.song_artists import add_additional_artist, merge_artist_synonyms
from utils.ui import prompts
from utils.ui import showcase_review as review


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def _song(session, title, artist, title_latin=None):
    song = Song(title=title, title_latin=title_latin, artist=artist)
    session.add(song)
    session.flush()
    return song


def _artist(session, name, hidden=0):
    artist = Artist(name=name, showcase_hidden=hidden)
    session.add(artist)
    session.flush()
    return artist


@pytest.mark.parametrize("title, found", [
    ("Smack My Bitch Up", ["bitch"]),
    ("Przepierdoliłem kupę siana", ["przepierdolilem"]),  # a stem inside a word, "ł" read as "l"
    ("Gówno prawda", ["gowno"]),
    ("Talk My Shit", []),  # "shit" and "piss" are off the list (owner, 2026-12-15)
    ("Territorial Pissings", []),
    ("Twoja dupa w Hannoverze", ["dupa"]),
    ("Pe****** D***", ["pe******", "d***"]),  # masked words count
    ("f*ck you", ["f*ck"]),
    ("Sex on Fire", []),
    ("You Sexy Thing", []),
    ("Moby Dick", []),
    ("Assassin", []),  # "ass" only as a whole word
    ("Song*", []),  # a footnote, not a masked word
    ("*PAPIERY AKTUALNE*", []),
])
def test_words_of_the_owners_list(title, found):
    assert showcase.swear_words(title, showcase.load_words()) == found


def test_every_artist_of_a_matching_song_is_a_candidate_marked_ones_left_out(session):
    prodigy, guest, marked = _artist(session, "The Prodigy"), _artist(session, "Guest"), _artist(session, "Marked", 1)
    song = _song(session, "Smack My Bitch Up", prodigy)
    add_additional_artist(song, guest, "feat")
    add_additional_artist(song, marked, "feat")
    _song(session, "Firestarter", prodigy)
    latin = _song(session, "Кто", _artist(session, "Кто-то"), title_latin="Kurwa")

    candidates = showcase.find_showcase_candidates(session)

    assert [(c.artist.name, c.songs) for c in candidates] == [
        ("Guest", [song]), ("The Prodigy", [song]), ("Кто-то", [latin])]


def test_a_declined_artist_is_asked_again_only_for_a_new_song(session):
    artist = _artist(session, "Meredith Brooks")
    old = _song(session, "Bitch", artist)
    (candidate,) = showcase.find_showcase_candidates(session)
    assert candidate.songs == [old]
    assert showcase.find_showcase_candidates(session, skip={old.id}) == []  # looked at already

    new = _song(session, "Bitch (Live)", artist)
    (candidate,) = showcase.find_showcase_candidates(session, skip={old.id})
    assert candidate.songs == [new] and old not in candidate.songs


def _fake_checkbox(monkeypatch, pick):
    class _Prompt:
        def __init__(self, choices):
            self.choices = choices

        def ask(self):
            assert not any(choice.checked for choice in self.choices)  # nothing ticked at first
            return [choice.value for choice in self.choices if pick(choice.title)]
    monkeypatch.setattr(questionary, "checkbox", lambda question, choices: _Prompt(choices))


def _patch_sessions(monkeypatch, session):
    monkeypatch.setattr(review, "open_and_set_global_database_sessions", lambda: (session, None))
    monkeypatch.setattr(review, "submit_global_database_session", session.commit)


def test_ticked_artists_are_marked_unticked_remembered(session, monkeypatch):
    prodigy, brooks = _artist(session, "The Prodigy"), _artist(session, "Meredith Brooks")
    _song(session, "Smack My Bitch Up", prodigy)
    brooks_song = _song(session, "Bitch", brooks)
    _patch_sessions(monkeypatch, session)
    _fake_checkbox(monkeypatch, lambda title: title.startswith("The Prodigy"))

    assert review.review_showcase_artists() == 1

    assert prodigy.showcase_hidden == 1 and brooks.showcase_hidden == 0
    assert brooks_song.id in done_checks.done_ids("showcase_artists")


def test_nobody_answering_marks_nothing_and_leaves_the_question_for_the_owner(session, monkeypatch):
    artist = _artist(session, "The Prodigy")
    song = _song(session, "Smack My Bitch Up", artist)
    _patch_sessions(monkeypatch, session)

    with prompts.unattended() as taken:
        assert review.review_showcase_artists() == 0

    assert artist.showcase_hidden == 0 and taken == []
    # Not done: it waits for the owner in the pending questions
    session.commit()
    assert [q.ids for q in done_checks.pending_questions("showcase_artists")] == [[song.id]]


def test_the_step_runs_in_run_all_and_with_the_clean_ups():
    import importlib
    from config.constants import RUN_ALL_STEP_LABELS

    import menu.main_menu  # noqa: F401 - before manage_database (AGENTS.md: circular import)
    manage = importlib.import_module("menu.main_menu.enter_database.manage_database")
    assert manage.RUN_ALL_STEPS["showcase_artists"] is review.review_showcase_artists
    assert "showcase_artists" in RUN_ALL_STEP_LABELS and "showcase_artists" in manage.CLEAN_UP_STEPS


def test_a_merge_keeps_the_flag_of_either_artist(session):
    kept, dropped = _artist(session, "Dr. Albonista"), _artist(session, "Dr. ALBONista", 1)

    merge_artist_synonyms(kept, dropped)

    assert kept.showcase_hidden == 1


def test_a_split_hands_the_flag_to_its_parts(session):
    joined = _artist(session, "Burdel x Albonista", 1)
    _song(session, "Track", joined)
    (candidate,) = split.find_split_candidates(session, [joined])

    parts = split.apply_artist_split(session, candidate)

    assert [a.showcase_hidden for a in parts] == [1, 1]
    assert candidate.showcase_inherited == parts


def test_the_owner_is_asked_about_each_inherited_artist(session, monkeypatch):
    first, second = _artist(session, "A", 1), _artist(session, "B", 1)
    monkeypatch.setattr(review, "ask_yes_no", lambda question, **k: question.endswith("Keep A off too?"))

    review.confirm_inherited_flags([first, second], "A x B")

    assert (first.showcase_hidden, second.showcase_hidden) == (1, 0)
    with prompts.unattended():
        review.confirm_inherited_flags([second], "A x B")  # unattended: kept as it was, asked nothing
