"""Manage database -> "Resolve new requests" (utils/ui/inbox_request_review.py),
driven end to end through resolve_new_requests() with request files in the
inbox's review/ folder, a temp-file music.db and scripted answers: the start
menu (no inbox, nothing to do, the automatic pass's history), each part's
answers reaching music.db and decisions.json (dead links, links found for
songs without one, field corrections, songs to add), several links marked
correct (the main one asked, the rest additional videos), pasting a link, editing
a value, Skip keeping the file and Stop / Esc leaving the later parts unasked,
songs approved before a stop still imported in one batch, and unreadable
files moved to rejected/. YouTube and the import are faked."""

import json
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

repo_root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "src"))

from utils.database import database_sessions
from utils.database import inbox_field_corrections as fc
from utils.database import inbox_requests as pr
from utils.database import song_request_readings as rd
from utils.database import song_request_case as rc
from utils.database.additional_videos import additional_video_ids
from utils.database.datatables import AdditionalYoutubeVideo, Artist, BadYoutubeVideo, Base, RejectedSongRequest, Song
from utils.discoveries import import_engine as ie
from utils.ui import inbox_request_review as review

REQUEST_SQL = """
CREATE TABLE request (format INTEGER NOT NULL, created_at TEXT NOT NULL, user_name TEXT, app TEXT NOT NULL);
CREATE TABLE dead_youtube_links (
  song_id INTEGER NOT NULL, title TEXT NOT NULL, artist TEXT NOT NULL, dead_video_id TEXT NOT NULL,
  detected_at TEXT NOT NULL, replacement_video_id TEXT, replacement_title TEXT, replacement_channel TEXT,
  replacement_found_at TEXT);
CREATE TABLE found_youtube_links (
  song_id INTEGER NOT NULL, title TEXT NOT NULL, artist TEXT NOT NULL, video_id TEXT NOT NULL,
  video_title TEXT, video_channel TEXT, found_at TEXT NOT NULL);
CREATE TABLE field_corrections (
  table_name TEXT NOT NULL, row_id INTEGER NOT NULL, column_name TEXT NOT NULL, old_value, new_value,
  song_id INTEGER NOT NULL, title TEXT NOT NULL, artist TEXT NOT NULL, corrected_at TEXT NOT NULL);
CREATE TABLE song_requests (
  title TEXT NOT NULL, artist TEXT, album TEXT, year INTEGER, duration_s INTEGER,
  youtube_video_id TEXT, spotify_track_id TEXT, source TEXT NOT NULL, requested_at TEXT NOT NULL);
"""
WHEN = "2026-10-14T09:00:00+02:00"
REVIEW_LABEL = "Review the requests"


class _NoTagSession:
    """tag.db isn't part of these screens; submit_global_database_session() commits it too."""

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


def _title(choice) -> str:
    if isinstance(choice, str):
        return choice
    title = choice.title
    return "".join(text for _, text in title) if isinstance(title, list) else title


class Answers:
    """Scripted questionary answers. A select answer is a piece of the
    choice's title (the first choice containing it is picked), or None for
    Esc / Ctrl+C; a text answer is the typed string. Every select is kept
    as (question, [choice titles])."""

    def __init__(self):
        self.script = []
        self.selects = []
        self.texts = []

    def add(self, *answers):
        self.script.extend(answers)

    def select(self, question, choices, **kwargs):
        titles = [_title(c) for c in choices]
        self.selects.append((question, titles))
        wanted = self.script.pop(0)
        if wanted is None:
            return SimpleNamespace(ask=lambda: None)
        matches = [c for c, t in zip(choices, titles) if wanted in t]
        assert matches, f"no choice with {wanted!r} in {titles}"
        value = matches[0] if isinstance(matches[0], str) else matches[0].value
        return SimpleNamespace(ask=lambda: value)

    def text(self, question, default="", **kwargs):
        self.texts.append(question)
        typed = self.script.pop(0)
        return SimpleNamespace(ask=lambda: typed)


@pytest.fixture
def env(tmp_path, monkeypatch):
    inbox = tmp_path / "Inbox"
    (inbox / pr.REVIEW).mkdir(parents=True)
    for module in (pr, review):
        monkeypatch.setattr(module, "INBOX_DIR", inbox)
        monkeypatch.setattr(module, "inbox_available", lambda: True)
    monkeypatch.setattr(pr, "load_changes", lambda: [])
    monkeypatch.setattr(fc, "load_changes", lambda: [])

    engine = create_engine(f"sqlite:///{tmp_path / 'music.db'}")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    artist = Artist(id=10, name="Elise Trouw")
    songs = [Song(id=4601, title="Chromatic", artist=artist, youtube_video_id="dead0", year=2023),
             Song(id=4602, title="Losing Sleep", artist=artist, youtube_video_id=None, year=2023),
             Song(id=4603, title="Obsession", artist=artist, youtube_video_id="dead2", year=2023)]
    session.add_all(songs)
    session.commit()
    monkeypatch.setattr(database_sessions, "_GLOBAL_DATABASE_SESSION", (session, _NoTagSession()))
    monkeypatch.setattr(database_sessions, "apply_song_id_changes", lambda **kw: None)

    checked = []
    monkeypatch.setattr(review, "check_link_cases",
                        lambda cases, on_case=None: checked.extend(cases) or {"api": True, "blocked": 0})
    monkeypatch.setattr(review, "check_correction_videos", lambda cases: {"api": True, "blocked": 0})
    imported = []

    def fake_import(entries):  # each entry becomes song 900, 901, ...
        for entry in entries:
            entry.song_id = 900 + len(imported)
            imported.append(entry)
        return []
    monkeypatch.setattr(ie, "run_import_batch", fake_import)

    # The review asks MusicBrainz for a suggestion (musicbrainz_suggestion()): never the real one
    monkeypatch.setattr("utils.common.text_utils.check_spelling", lambda artist, title: {
        "found": False, "corrected_artist": artist, "corrected_title": title, "corrected": False})
    answers = Answers()
    monkeypatch.setattr(review.questionary, "select", answers.select)
    monkeypatch.setattr(review.questionary, "text", answers.text)
    yes_no = []
    monkeypatch.setattr(review, "ask_yes_no", lambda question: yes_no.pop(0))
    yield {"inbox": inbox, "session": session, "songs": {s.id: s for s in songs}, "answers": answers,
           "checked": checked, "imported": imported, "yes_no": yes_no}
    session.close()


def _request(inbox: Path, name: str, dead=(), found=(), fields=(), songs=()) -> Path:
    """dead: (song_id, title, dead id, replacement); found: (song_id, title,
    video id[, video title]); fields: (row_id, column, old, new) on songs; songs: (artist, title[, duration_s])."""
    path = inbox / pr.REVIEW / name
    conn = sqlite3.connect(str(path))
    with conn:
        conn.executescript(REQUEST_SQL)
        conn.execute("INSERT INTO request VALUES (1, ?, NULL, 'Leina Radio')", (WHEN,))
        for song_id, title, dead_id, replacement in dead:
            conn.execute("INSERT INTO dead_youtube_links VALUES (?, ?, 'Elise Trouw', ?, ?, ?, NULL, NULL, NULL)",
                         (song_id, title, dead_id, WHEN, replacement))
        for song_id, title, video_id, *video_title in found:
            conn.execute("INSERT INTO found_youtube_links VALUES (?, ?, 'Elise Trouw', ?, ?, 'vc', ?)",
                         (song_id, title, video_id, (video_title or ["vt"])[0], WHEN))
        for row_id, column, old, new in fields:
            conn.execute("INSERT INTO field_corrections VALUES ('songs', ?, ?, ?, ?, ?, 'Chromatic', "
                         "'Elise Trouw', ?)", (row_id, column, old, new, row_id, WHEN))
        for artist, title, *duration in songs:
            conn.execute("INSERT INTO song_requests (title, artist, duration_s, source, requested_at) "
                         "VALUES (?, ?, ?, 'youtube', ?)", (title, artist, (duration or [None])[0], WHEN))
    conn.close()
    return path


def _folder(env, folder: str) -> list:
    directory = env["inbox"] / folder
    return sorted(p.name for p in directory.iterdir() if p.suffix == ".db") if directory.exists() else []


def _decisions(env) -> dict:
    return json.loads((env["inbox"] / pr.DECISIONS_FILE).read_text())


def _questions(env) -> list:
    return [q for q, _ in env["answers"].selects]


# ==================== the start menu ====================

def test_an_unavailable_inbox_asks_nothing(env, monkeypatch, capsys):
    monkeypatch.setattr(review, "inbox_available", lambda: False)
    monkeypatch.setattr(review, "inbox_unavailable_message", lambda: "the data drive isn't mounted")

    review.resolve_new_requests()

    assert "The inbox isn't available: the data drive isn't mounted" in capsys.readouterr().out
    assert env["answers"].selects == []


def test_an_empty_inbox_asks_nothing(env, capsys):
    review.resolve_new_requests()

    assert "No new requests in the inbox." in capsys.readouterr().out
    assert env["answers"].selects == []


def test_the_automatic_history_is_shown_and_marked_seen(env, capsys):
    pr.add_auto_report([{"text": "Chromatic: dead link replaced", "at": "2026-10-14T09:30:00+02:00"}])
    env["answers"].add("Show what the automatic check changed (1)")

    review.resolve_new_requests()

    out = capsys.readouterr().out
    assert "2026-10-14 09:30" in out and "Chromatic: dead link replaced" in out
    assert pr.auto_report(unshown_only=True) == []
    assert env["answers"].selects[0][1] == ["Show what the automatic check changed (1)", "Back"]


def test_back_leaves_the_files_alone(env):
    _request(env["inbox"], "2026-10-14_09-00-00_001.db", dead=[(4601, "Chromatic", "dead0", "new0")])
    env["answers"].add("Back")

    review.resolve_new_requests()

    assert _folder(env, pr.REVIEW) == ["2026-10-14_09-00-00_001.db"]
    assert env["songs"][4601].youtube_video_id == "dead0"


def test_an_unreadable_file_is_moved_to_rejected(env, capsys):
    (env["inbox"] / pr.REVIEW / "2026-10-14_09-00-00_001.db").write_bytes(b"garbage")
    env["answers"].add(REVIEW_LABEL)

    review.resolve_new_requests()

    assert _folder(env, pr.REJECTED) == ["2026-10-14_09-00-00_001.db"]
    assert "isn't a readable request" in capsys.readouterr().out


# ==================== dead links ====================

def test_using_the_suggested_link_saves_it_and_finishes_the_file(env, capsys):
    _request(env["inbox"], "2026-10-14_09-00-00_001.db", dead=[(4601, "Chromatic", "dead0", "new0")])
    env["answers"].add(REVIEW_LABEL, "Use the suggested link (new0)")

    review.resolve_new_requests()

    assert env["songs"][4601].youtube_video_id == "new0"
    assert _decisions(env)["4601:dead0"]["decision"] == pr.USE_VIDEO
    assert _folder(env, pr.REVIEW) == [] and _folder(env, pr.PROCESSED) == ["2026-10-14_09-00-00_001.db"]
    assert [c.song.id for c in env["checked"]] == [4601]  # looked up before the questions
    titles = env["answers"].selects[1][1]
    assert review._KEEP in titles and review._NO_VIDEO in titles and review._PASTE in titles


def test_no_video_stores_the_sentinel(env):
    _request(env["inbox"], "2026-10-14_09-00-00_001.db", dead=[(4601, "Chromatic", "dead0", None)])
    env["answers"].add(REVIEW_LABEL, review._NO_VIDEO)

    review.resolve_new_requests()

    assert env["songs"][4601].youtube_video_id == "N/A"


def test_a_pasted_link_is_used_once_it_is_a_youtube_link(env, capsys):
    _request(env["inbox"], "2026-10-14_09-00-00_001.db", dead=[(4601, "Chromatic", "dead0", "new0")])
    env["answers"].add(REVIEW_LABEL,
                       review._PASTE, "",  # nothing typed: back to the list
                       review._PASTE, "not-a-link",
                       review._PASTE, "https://www.youtube.com/watch?v=Zm4-hmcJk3A")

    review.resolve_new_requests()

    assert env["songs"][4601].youtube_video_id == "Zm4-hmcJk3A"
    assert "'not-a-link' isn't a YouTube video link." in capsys.readouterr().out
    assert len(env["answers"].selects) == 4  # the menu, then the same case three times


def test_skip_keeps_the_file_for_next_time(env, capsys):
    _request(env["inbox"], "2026-10-14_09-00-00_001.db",
             dead=[(4601, "Chromatic", "dead0", "new0"), (4603, "Obsession", "dead2", "new2")])
    env["answers"].add(REVIEW_LABEL, review._SKIP, "Use the suggested link (new2)")

    review.resolve_new_requests()

    assert env["songs"][4601].youtube_video_id == "dead0"
    assert env["songs"][4603].youtube_video_id == "new2"
    assert _folder(env, pr.REVIEW) == ["2026-10-14_09-00-00_001.db"]
    assert "1 request file(s) stay in the inbox for next time." in capsys.readouterr().out


@pytest.mark.parametrize("stop", [review._STOP, None])  # the Stop answer, or Esc
def test_stop_leaves_the_rest_and_the_later_parts_unasked(env, stop):
    _request(env["inbox"], "2026-10-14_09-00-00_001.db",
             dead=[(4601, "Chromatic", "dead0", "new0"), (4603, "Obsession", "dead2", "new2")],
             found=[(4602, "Losing Sleep", "found1")], fields=[(4601, "year", 2023, 2022)],
             songs=[("Vulfpeck", "Dean Town")])
    env["answers"].add(REVIEW_LABEL, stop)

    review.resolve_new_requests()

    assert len(env["answers"].selects) == 2
    assert (env["songs"][4601].youtube_video_id, env["songs"][4603].youtube_video_id) == ("dead0", "dead2")
    assert env["songs"][4602].youtube_video_id is None and env["songs"][4601].year == 2023
    assert env["imported"] == []
    assert _folder(env, pr.REVIEW) == ["2026-10-14_09-00-00_001.db"]


# ==================== found links ====================

def test_a_found_link_is_saved(env):
    _request(env["inbox"], "2026-10-14_09-00-00_001.db", found=[(4602, "Losing Sleep", "found1")])
    env["answers"].add(REVIEW_LABEL, "Use Leina Radio's link (found1)")

    review.resolve_new_requests()

    assert env["songs"][4602].youtube_video_id == "found1"
    assert _folder(env, pr.PROCESSED) == ["2026-10-14_09-00-00_001.db"]


def test_a_wrong_found_link_leaves_the_song_without_one(env):
    _request(env["inbox"], "2026-10-14_09-00-00_001.db", found=[(4602, "Losing Sleep", "found1")])
    env["answers"].add(REVIEW_LABEL, "Wrong video")

    review.resolve_new_requests()

    assert env["songs"][4602].youtube_video_id is None
    assert _folder(env, pr.PROCESSED) == ["2026-10-14_09-00-00_001.db"]


def test_after_the_dead_links_the_found_links_are_asked(env):
    _request(env["inbox"], "2026-10-14_09-00-00_001.db", dead=[(4601, "Chromatic", "dead0", "new0")],
             found=[(4602, "Losing Sleep", "found1")])
    env["answers"].add(REVIEW_LABEL, "Use the suggested link (new0)", "Use Leina Radio's link (found1)")

    review.resolve_new_requests()

    assert (env["songs"][4601].youtube_video_id, env["songs"][4602].youtube_video_id) == ("new0", "found1")


# ==================== several links correct ====================

def _checked_as(monkeypatch, our_video, plays=None, dead_gone=True, streams=(), videos=None):
    def check(cases, on_case=None):
        for case in cases:
            case.our_video_id = our_video
            case.dead_still_plays = False if dead_gone else None
            case.plays = plays or {}
            case.streams = list(streams)
            case.videos = videos or {}
            case.checked_at = WHEN
        return {"api": True, "blocked": 0}
    monkeypatch.setattr(review, "check_link_cases", check)


def test_the_check_saves_the_bad_videos_at_once_unless_told_not_to(env, monkeypatch):
    session = env["session"]
    case = SimpleNamespace(song=env["songs"][4601], checked_at=None, key="dead:4601:dead0")
    monkeypatch.setattr(review, "load_case_checks", lambda cases, hours: None)
    monkeypatch.setattr(review, "check_link_cases", lambda cases, on_case=None: pr.mark_bad_videos(
        session, ["gone1"], "removed") and {"api": True, "blocked": 0})
    for save in (False, True):
        review._check([case], "case(s)", save=save)
        session.rollback()
        assert session.query(BadYoutubeVideo).count() == save


def test_a_remix_leina_radio_found_for_a_song_that_isnt_one_comes_after_our_link(env, monkeypatch, capsys):
    # 2026-11-25: Renman - "Nemreš Bolivit": Leina Radio's "(Space Cat Remix)"
    # was pre-selected over our search's original
    _checked_as(monkeypatch, "ours1", plays={"remix1": True, "ours1": True})
    _request(env["inbox"], "2026-10-14_09-00-00_001.db",
             found=[(4602, "Losing Sleep", "remix1", "Losing Sleep (Space Cat Remix)")])
    env["answers"].add(REVIEW_LABEL, review._SKIP)

    review.resolve_new_requests()

    titles = env["answers"].selects[-1][1]
    assert titles[0] == "Use the link our search found (ours1)"  # questionary's default
    assert "Use Leina Radio's link (remix1) - its title names a remix (Space Cat Remix), the song isn't one" in titles
    assert "names a remix (Space Cat Remix), the song isn't one" in capsys.readouterr().out


def test_a_remix_stays_first_for_a_song_that_is_one(env, monkeypatch):
    env["songs"][4602].version_kind = "remix"
    env["session"].commit()
    _checked_as(monkeypatch, "ours1", plays={"remix1": True, "ours1": True})
    _request(env["inbox"], "2026-10-14_09-00-00_001.db",
             found=[(4602, "Losing Sleep", "remix1", "Losing Sleep (Space Cat Remix)")])
    env["answers"].add(REVIEW_LABEL, review._SKIP)

    review.resolve_new_requests()

    assert env["answers"].selects[-1][1][0] == "Use Leina Radio's link (remix1)"


def test_a_concert_recording_by_its_date_comes_after_our_link(env, monkeypatch, capsys):
    # 2026-12-15: Myslovitz - "Wszystkie narkotyki świata": a fan's concert
    # upload, no "live" in its title, was offered first for the studio song
    _checked_as(monkeypatch, "ours1", plays={"gig1": True, "ours1": True})
    _request(env["inbox"], "2026-10-14_09-00-00_001.db",
             found=[(4602, "Losing Sleep", "gig1", "Band - Losing Sleep - NOWOŚĆ 2021 -  Forty Kleparz 04.07.2021")])
    env["answers"].add(REVIEW_LABEL, review._SKIP)

    review.resolve_new_requests()

    titles = env["answers"].selects[-1][1]
    assert titles[0] == "Use the link our search found (ours1)"
    assert "Use Leina Radio's link (gig1) - its title names a live (04.07.2021), the song isn't one" in titles


def test_a_live_song_puts_first_the_video_naming_it_and_shows_its_marker(env, monkeypatch, capsys):
    # 2026-12-15: Alabama Shakes - "Gimme All Your Love", a live version:
    # our search's "(Official Audio)" looked right, Leina Radio's live one was
    env["songs"][4602].version_kind = "live"
    env["songs"][4602].version_label = "Live from the Artists Den"
    env["session"].commit()
    _checked_as(monkeypatch, "ours1", plays={"live1": True, "ours1": True},
                videos={"ours1": {"title": "Losing Sleep (Official Audio)", "channel": "BandVEVO"}})
    _request(env["inbox"], "2026-10-14_09-00-00_001.db",
             found=[(4602, "Losing Sleep", "live1", "Losing Sleep (Live from the Artists Den)")])
    env["answers"].add(REVIEW_LABEL, review._SKIP)

    review.resolve_new_requests()

    titles = env["answers"].selects[-1][1]
    assert titles[0] == "Use Leina Radio's link (live1)"
    assert ("Use the link our search found (ours1) - its title doesn't say live, the song is that version"
            in titles)
    out = capsys.readouterr().out
    assert "Losing Sleep (Live from the Artists Den)" in out.split("Leina Radio:")[0]
    assert "doesn't say live, the song is that version" in out.split("Our search:")[1]


def test_every_link_shows_its_youtube_title_and_channel(env, monkeypatch, capsys):
    # Owner, 2026-12-03: next to Leina Radio's link only the request's title,
    # next to our search's nothing
    _checked_as(monkeypatch, "ours1", plays={"theirs1": True, "ours1": True},
                videos={"theirs1": {"title": "Losing Sleep (Lyric Video)", "channel": "Band - Topic"},
                        "ours1": {"title": "Losing Sleep [Official]", "channel": "BandVEVO"}})
    _request(env["inbox"], "2026-10-14_09-00-00_001.db", found=[(4602, "Losing Sleep", "theirs1", "As sent")])
    env["answers"].add(REVIEW_LABEL, review._SKIP)

    review.resolve_new_requests()

    out = capsys.readouterr().out
    theirs, ours = out.split("Leina Radio:")[1].split("\n")[0], out.split("Our search:")[1].split("\n")[0]
    assert '"Losing Sleep (Lyric Video)" - Band - Topic' in theirs and "As sent" not in theirs
    assert '"Losing Sleep [Official]" - BandVEVO' in ours


def test_without_youtube_details_the_requests_title_is_shown(env, monkeypatch, capsys):
    _checked_as(monkeypatch, None, plays={"theirs1": True})
    _request(env["inbox"], "2026-10-14_09-00-00_001.db", found=[(4602, "Losing Sleep", "theirs1", "As sent")])
    env["answers"].add(REVIEW_LABEL, review._SKIP)

    review.resolve_new_requests()

    assert '"As sent"' in capsys.readouterr().out.split("Leina Radio:")[1].split("\n")[0]


def test_a_live_stream_isnt_shown_playing_nor_offered_first(env, monkeypatch, capsys):
    # 2026-11-25: LRT OPUS - Ore's 02eMuzRAapY, an ended live stream, "plays here" and pre-selected
    _checked_as(monkeypatch, "ours1", plays={"02eMuzRAapY": None, "ours1": True}, streams=["02eMuzRAapY"])
    _request(env["inbox"], "2026-10-14_09-00-00_001.db", found=[(4602, "Losing Sleep", "02eMuzRAapY")])
    env["answers"].add(REVIEW_LABEL, review._SKIP)

    review.resolve_new_requests()

    assert env["answers"].selects[-1][1][0] == "Use the link our search found (ours1)"
    out = capsys.readouterr().out
    assert "a live stream, or one that ended" in out and "plays here" in out.split("Our search:")[1]
    assert "plays here" not in out.split("Leina Radio:")[1].split("\n")[0]


def test_both_links_correct_asks_the_main_one_and_saves_the_other_as_additional(env, monkeypatch):
    _checked_as(monkeypatch, "ours1")
    _request(env["inbox"], "2026-10-14_09-00-00_001.db", dead=[(4601, "Chromatic", "dead0", "new0")])
    env["answers"].add(REVIEW_LABEL, "Both links are correct (new0, ours1)", "youtu.be/ours1")

    review.resolve_new_requests()

    assert env["songs"][4601].youtube_video_id == "ours1"
    assert additional_video_ids(env["session"], 4601) == ["new0"]
    assert env["session"].get(AdditionalYoutubeVideo, "new0").source == "inbox_review"
    decision = _decisions(env)["4601:dead0"]
    assert decision["video_id"] == "ours1" and decision["additional_video_ids"] == ["new0"]
    assert _folder(env, pr.PROCESSED) == ["2026-10-14_09-00-00_001.db"]
    # YouTube confirmed the reported link gone: it can't stay the main one
    assert not any(review._KEEP_AS_MAIN in title for title in env["answers"].selects[-1][1])


def test_back_from_the_main_link_question_changes_nothing(env, monkeypatch):
    _checked_as(monkeypatch, "ours1")
    _request(env["inbox"], "2026-10-14_09-00-00_001.db", dead=[(4601, "Chromatic", "dead0", "new0")])
    env["answers"].add(REVIEW_LABEL, "Both links are correct", review._BACK, review._SKIP)

    review.resolve_new_requests()

    assert env["songs"][4601].youtube_video_id == "dead0"
    assert additional_video_ids(env["session"], 4601) == []
    assert _folder(env, pr.REVIEW) == ["2026-10-14_09-00-00_001.db"]


def test_a_reported_link_not_confirmed_gone_may_stay_the_main_one(env, monkeypatch):
    _checked_as(monkeypatch, "ours1", dead_gone=False)
    _request(env["inbox"], "2026-10-14_09-00-00_001.db", dead=[(4601, "Chromatic", "dead0", "new0")])
    env["answers"].add(REVIEW_LABEL, "Both links are correct", review._KEEP_AS_MAIN)

    review.resolve_new_requests()

    assert env["songs"][4601].youtube_video_id == "dead0"
    assert additional_video_ids(env["session"], 4601) == ["new0", "ours1"]
    assert _decisions(env)["4601:dead0"]["decision"] == pr.KEEP


def test_both_links_correct_for_a_song_without_a_link(env, monkeypatch):
    _checked_as(monkeypatch, "ours1")
    _request(env["inbox"], "2026-10-14_09-00-00_001.db", found=[(4602, "Losing Sleep", "found1")])
    env["answers"].add(REVIEW_LABEL, "Both links are correct", "youtu.be/found1")

    review.resolve_new_requests()

    assert env["songs"][4602].youtube_video_id == "found1"
    assert additional_video_ids(env["session"], 4602) == ["ours1"]
    assert not any(review._KEEP_AS_MAIN in title for title in env["answers"].selects[-1][1])


def test_several_links_are_not_offered_for_a_video_not_playing_or_of_another_song(env, monkeypatch):
    _request(env["inbox"], "2026-10-14_09-00-00_001.db", dead=[(4601, "Chromatic", "dead0", "new0")])
    _checked_as(monkeypatch, "ours1", plays={"ours1": False})
    env["answers"].add(REVIEW_LABEL, review._SKIP)
    review.resolve_new_requests()
    assert not any("correct" in title for title in env["answers"].selects[-1][1])

    env["songs"][4603].youtube_video_id = "ours1"
    env["session"].commit()
    _checked_as(monkeypatch, "ours1")
    env["answers"].add(REVIEW_LABEL, review._SKIP)
    review.resolve_new_requests()
    assert not any("correct" in title for title in env["answers"].selects[-1][1])


def test_more_than_two_links_are_ticked_first(env, monkeypatch):
    _checked_as(monkeypatch, "ours1")
    _request(env["inbox"], "2026-10-14_09-00-00_001.db", dead=[(4601, "Chromatic", "dead0", "new0")])
    _request(env["inbox"], "2026-10-14_09-00-00_002.db", dead=[(4601, "Chromatic", "dead0", "new1")])
    monkeypatch.setattr(review.questionary, "checkbox",
                        lambda question, choices: SimpleNamespace(ask=lambda: ["new1", "ours1"]))
    env["answers"].add(REVIEW_LABEL, review._SEVERAL, "youtu.be/new1")

    review.resolve_new_requests()

    assert env["songs"][4601].youtube_video_id == "new1"
    assert additional_video_ids(env["session"], 4601) == ["ours1"]


def test_the_main_link_is_not_repeated_among_additional_videos(env, monkeypatch):
    env["session"].add(AdditionalYoutubeVideo(video_id="new0", song_id=4601, source="song_merge"))
    env["session"].commit()
    _checked_as(monkeypatch, "ours1")
    _request(env["inbox"], "2026-10-14_09-00-00_001.db", dead=[(4601, "Chromatic", "dead0", "new0")])
    env["answers"].add(REVIEW_LABEL, "Both links are correct", "youtu.be/new0")

    review.resolve_new_requests()

    assert env["songs"][4601].youtube_video_id == "new0"
    assert additional_video_ids(env["session"], 4601) == ["ours1"]


# ==================== field corrections ====================

def test_a_field_correction_is_saved(env):
    _request(env["inbox"], "2026-10-14_09-00-00_001.db", fields=[(4601, "year", 2023, 2022)])
    env["answers"].add(REVIEW_LABEL, "Save the correction (2022)")

    review.resolve_new_requests()

    assert env["songs"][4601].year == 2022
    assert _folder(env, pr.PROCESSED) == ["2026-10-14_09-00-00_001.db"]


def test_a_covered_artist_is_marked_without_touching_the_title(env, capsys):
    _request(env["inbox"], "2026-10-14_09-00-00_001.db", fields=[(4601, "covered_artist_id", None, "Radiohead")])
    env["answers"].add(REVIEW_LABEL, 'Mark it as a cover of a new artist "Radiohead"')

    review.resolve_new_requests()

    song = env["songs"][4601]
    assert song.covered_artist.name == "Radiohead" and song.title == "Chromatic"
    assert "Now: Elise Trouw - Chromatic (Radiohead cover)" in capsys.readouterr().out


def test_a_typed_covered_artist_cant_be_the_songs_own(env, capsys):
    _request(env["inbox"], "2026-10-14_09-00-00_001.db", fields=[(4601, "covered_artist_id", None, "Radiohed")])
    env["answers"].add(REVIEW_LABEL, "Type another artist", "Elise Trouw",
                       "Type another artist", "Radiohead", 'Mark it as a cover of a new artist "Radiohead"')

    review.resolve_new_requests()

    assert env["songs"][4601].covered_artist.name == "Radiohead"
    assert "the song's own artist" in capsys.readouterr().out


def test_keeping_the_current_value_changes_nothing(env):
    _request(env["inbox"], "2026-10-14_09-00-00_001.db", fields=[(4601, "year", 2023, 2022)])
    env["answers"].add(REVIEW_LABEL, "Keep the current value (2023)")

    review.resolve_new_requests()

    assert env["songs"][4601].year == 2023
    assert _folder(env, pr.PROCESSED) == ["2026-10-14_09-00-00_001.db"]


def test_an_edited_value_is_checked_before_it_is_saved(env, capsys):
    _request(env["inbox"], "2026-10-14_09-00-00_001.db", fields=[(4601, "year", 2023, 2022)])
    env["answers"].add(REVIEW_LABEL,
                       "Edit the value before saving", "nineteen",
                       "Edit the value before saving", None,  # Esc in the text: back to the list
                       "Edit the value before saving", "2021")

    review.resolve_new_requests()

    assert env["songs"][4601].year == 2021
    assert len(env["answers"].texts) == 3
    assert len(env["answers"].selects) == 4


# ==================== songs to add ====================

def test_approved_songs_go_through_one_import_even_after_a_stop(env):
    _request(env["inbox"], "2026-10-14_09-00-00_001.db",
             songs=[("Vulfpeck", "Dean Town"), ("Cory Wong", "Golden")])
    env["answers"].add(REVIEW_LABEL, "Add it to the database (", review._STOP)

    review.resolve_new_requests()

    [entry] = env["imported"]
    asked_first = env["answers"].selects[1][1][0]
    assert f"{entry['artist_name']} - {entry['title']}" in asked_first
    decisions = [d for d in _decisions(env).values() if d.get("decision") == rc.ADD]
    assert [d["added_as"] for d in decisions] == \
        [{"artist": entry["artist_name"], "title": entry["title"], "song_id": 900}]
    assert _folder(env, pr.REVIEW) == ["2026-10-14_09-00-00_001.db"]


def test_a_song_request_shows_why_the_automatic_pass_left_it(env, capsys):
    # Saved in auto_checks.json, it was shown for links and corrections only
    _request(env["inbox"], "2026-10-14_09-00-00_001.db", songs=[("Vulfpeck", "Dean Town")])
    (env["inbox"] / pr.CHECKS_FILE).write_text(json.dumps(
        {f"song:{rc.song_key('Vulfpeck', 'Dean Town')}": {"note": "no rule of yours takes it"}}))
    env["answers"].add(REVIEW_LABEL, review._SKIP)

    review.resolve_new_requests()

    assert "Left for you by the automatic check: no rule of yours takes it" in capsys.readouterr().out


def test_a_song_the_import_left_out_stays_to_be_resolved(env, monkeypatch, capsys):
    # The import skipped it (no song made or found): marked added, it would never
    # be asked about again while Leina Radio still misses it (2026-10-27/31)
    monkeypatch.setattr(ie, "run_import_batch", lambda entries: env["imported"].extend(entries) or [])
    _request(env["inbox"], "2026-10-14_09-00-00_001.db", songs=[("CMB G MONEY", "Soul Glo")])
    env["answers"].add(REVIEW_LABEL, "Add it to the database (")

    review.resolve_new_requests()

    assert len(env["imported"]) == 1
    assert "The import left out 1 of them" in capsys.readouterr().out
    assert not (env["inbox"] / pr.DECISIONS_FILE).exists()
    assert _folder(env, pr.REVIEW) == ["2026-10-14_09-00-00_001.db"]


def test_a_corrected_song_needs_both_the_artist_and_the_title(env, capsys):
    _request(env["inbox"], "2026-10-14_09-00-00_001.db", songs=[("Vulfpek", "Dean Town")])
    env["answers"].add(REVIEW_LABEL,
                       "Correct the artist / title", "  ", "Dean Town",
                       "Correct the artist / title", " Vulfpeck ", " Dean Town ")

    review.resolve_new_requests()

    assert "Both the artist and the title are needed." in capsys.readouterr().out
    [entry] = env["imported"]
    assert (entry["artist_name"], entry["title"]) == ("Vulfpeck", "Dean Town")
    assert _folder(env, pr.PROCESSED) == ["2026-10-14_09-00-00_001.db"]


def test_a_rejected_song_is_published_for_leina_radio(env):
    _request(env["inbox"], "2026-10-14_09-00-00_001.db", songs=[("Vulfpeck", "Dean Town")])
    env["answers"].add(REVIEW_LABEL, "Reject")

    review.resolve_new_requests()

    [rejected] = env["session"].query(RejectedSongRequest).all()
    assert (rejected.artist, rejected.title) == ("Vulfpeck", "Dean Town")
    assert env["imported"] == []
    assert _folder(env, pr.PROCESSED) == ["2026-10-14_09-00-00_001.db"]


def test_a_video_as_long_as_a_mix_is_flagged_with_its_length(env, capsys):
    # Real case 2026-11-21: a 32-minute mix asked for as "<mix name> - After Dark"
    _request(env["inbox"], "2026-10-14_09-00-00_001.db",
             songs=[("Songs that actually match the vibe of Mr. Kitty", "After Dark", 1939),
                    ("Vulfpeck", "Dean Town", 215)])
    env["answers"].add(REVIEW_LABEL, "Skip for now", "Skip for now")

    review.resolve_new_requests()

    out = capsys.readouterr().out
    assert "Length:       32:19" in out and "Length:       3:35" in out
    assert out.count("as long as a full album or a mix") == 1


def test_a_generic_channel_offers_each_credited_artist_and_never_itself(env, monkeypatch, capsys):
    monkeypatch.setattr(rd, "description_credits", lambda case: ["Natalia Przybysz", "Fisz Emade Tworzywo"])
    _request(env["inbox"], "2026-10-26_16-26-30_031.db", songs=[("Release", "Śniadanie")])
    env["answers"].add(REVIEW_LABEL, "Add it as Fisz Emade Tworzywo")

    review.resolve_new_requests()

    out = capsys.readouterr().out
    assert "Looks like:" in out and "credited in the YouTube video's description" in out
    offered = env["answers"].selects[1][1]
    assert offered[:2] == ["Add it as Natalia Przybysz - Śniadanie (feat. Fisz Emade Tworzywo)",
                           "Add it as Fisz Emade Tworzywo - Śniadanie (feat. Natalia Przybysz)"]
    assert not any("Release" in title for title in offered)
    [entry] = env["imported"]
    assert (entry["artist_name"], entry["title"], entry["feat_artists"]) == \
        ("Fisz Emade Tworzywo", "Śniadanie", ["Natalia Przybysz"])


# ==================== songs deleted since they were asked for ====================

def test_requests_of_songs_deleted_since_are_listed_and_can_be_rejected(env, capsys):
    # The real case (2026-11-24): #6969 / #6970, added from these requests on
    # 2026-11-22 and deleted with "Delete it anyway"; nothing waits in review/
    from utils.database.datatables import SongIdChange

    real_file = "shianman_2026-11-22_12-26-15_013.db"
    requests = [("Зе Інтерв'юер", "5'NIZZA. Анонс. Скоро", "D6Jc9-uyQCc", 6969, "5'NIZZA. Анонс"),
                ("Kawa i Awangarda", "The Cure", "GMmTW6I8vjI", 6970,
                 "Muzyka na jesień (The Cure, Talk Talk, Foghorn)")]
    path = env["inbox"] / pr.PROCESSED / real_file
    path.parent.mkdir()
    conn = sqlite3.connect(str(path))
    with conn:
        conn.executescript(REQUEST_SQL)
        conn.execute("INSERT INTO request VALUES (1, ?, 'shianman', 'Leina Radio')", (WHEN,))
        for artist, title, video, _, _ in requests:
            conn.execute("INSERT INTO song_requests (title, artist, youtube_video_id, source, requested_at) "
                         "VALUES (?, ?, ?, 'youtube', ?)", (title, artist, video, WHEN))
    conn.close()
    (env["inbox"] / pr.DECISIONS_FILE).write_text(json.dumps({
        f"song:{rc.song_key(artist, title)}": {
            "decision": rc.ADD, "artist": artist, "title": title, "files": [real_file],
            "added_as": {"artist": artist, "title": added_title, "song_id": song_id}}
        for artist, title, _, song_id, added_title in requests}, ensure_ascii=False))
    env["session"].add_all([SongIdChange(old_song_id=6969, new_song_id=None),
                            SongIdChange(old_song_id=6970, new_song_id=None)])
    env["session"].commit()
    env["answers"].add(REVIEW_LABEL, "Reject", "Skip for now")

    review.resolve_new_requests()

    out = capsys.readouterr().out
    assert "Songs Leina Radio asked for, deleted since: 2" in out
    assert "2 song(s) Leina Radio asked for were deleted since:" in out
    assert "https://youtu.be/D6Jc9-uyQCc" in out and "#6970, deleted since" in out
    assert env["answers"].selects[1][1] == ["Reject - Leina Radio won't ask for it again", review._SKIP,
                                            review._STOP]
    rows = [(r.artist, r.title, r.youtube_video_id) for r in env["session"].query(RejectedSongRequest)]
    assert rows == [requests[0][:3]]

    # The skipped one is asked again next time, and rejected then
    env["answers"].add(REVIEW_LABEL, "Reject")
    review.resolve_new_requests()

    assert "1 song(s) Leina Radio asked for were deleted since:" in capsys.readouterr().out
    rows = [(r.artist, r.title, r.youtube_video_id) for r in env["session"].query(RejectedSongRequest)]
    assert rows == [r[:3] for r in requests]
    assert {d["decision"] for d in _decisions(env).values()} == {rc.REJECT}
    assert _folder(env, pr.PROCESSED) == [real_file]

    # Nothing left to review; the rejections can only be reopened
    env["answers"].add("Back")
    review.resolve_new_requests()
    assert env["answers"].selects[-1][1] == ["Reopen rejected requests (asked again in the next review)", "Back"]



def test_a_skipped_song_keeps_its_file_in_review_while_the_others_are_added(env, capsys):
    # shianman_2026-11-25_13-00-00_014.db: 7 of its songs added, one skipped -
    # the file must stay for the skipped one. And "The Ball And Chain" asked
    # for the song of a duplicate artist "The Ball & Chain": found, not asked
    session = env["session"]
    ball = Artist(id=177, name="The Ball & Chain")
    session.add_all([ball, Artist(id=1248, name="The Ball And Chain"),
                     Song(id=241, title="Don't Tell Me Everything", artist=ball)])
    session.commit()
    _request(env["inbox"], "shianman_2026-11-25_13-00-00_014.db",
             songs=[("Sassja", "Clash"), ("The Ball And Chain", "Don't Tell Me Everything"),
                    ("Mandalay", "Opposites"), ("Metronomy", "The Bay")])
    env["answers"].add(REVIEW_LABEL, "Add it to the database (", review._SKIP, "Add it to the database (")

    review.resolve_new_requests()

    out = capsys.readouterr().out
    assert "#241 The Ball & Chain - Don't Tell Me Everything" in out
    assert [(e["artist_name"], e["title"]) for e in env["imported"]] == [("Sassja", "Clash"), ("Metronomy", "The Bay")]
    assert _folder(env, pr.REVIEW) == ["shianman_2026-11-25_13-00-00_014.db"]
    assert _folder(env, pr.PROCESSED) == []
    assert "song:" + rc.song_key("Mandalay", "Opposites") not in _decisions(env)


# ==================== 2026-11-26 review round ====================

def test_a_request_as_long_as_a_mix_is_offered_as_a_full_album_first(env):
    # Mixes are added, not rejected (owner, 2026-11-26): the Mik4000 mix
    _request(env["inbox"], "shianman_2026-11-25_19-40-20_016.db",
             songs=[("Mik4000", "WINDOWS XP DnB mix", 3600), ("babotokki", "Masayoshi Takanaka mix")])
    env["answers"].add(REVIEW_LABEL, "Add it as a full album / mix", "Add it as a full album / mix")

    review.resolve_new_requests()

    first, second = env["answers"].selects[1][1], env["answers"].selects[2][1]
    assert first[0] == "Add it as a full album / mix (Mik4000 - WINDOWS XP DnB mix)"
    # No length known: offered after adding it as asked
    assert second[0] == "Add it to the database (babotokki - Masayoshi Takanaka mix)"
    assert "Add it as a full album / mix (babotokki - Masayoshi Takanaka mix)" in second
    assert [(e.artist, e.title, e.get("full_album")) for e in env["imported"]] == [
        ("Mik4000", "WINDOWS XP DnB mix", True), ("babotokki", "Masayoshi Takanaka mix", True)]


def test_no_musicbrainz_lookup_before_the_first_case_is_asked(env, monkeypatch):
    # 2026-11-26: 24 requests took ~12 minutes before the first question
    events = []
    monkeypatch.setattr("utils.common.text_utils.check_spelling", lambda artist, title: events.append(
        ("musicbrainz", f"{artist} {title}")) or {"found": False, "corrected_artist": artist, "corrected_title": title})
    _request(env["inbox"], "2026-11-26_09-00-00_001.db",
             songs=[("SomeChannel1", "First Song"), ("SomeChannel2", "Second Song"), ("SomeChannel3", "Third")])
    select = env["answers"].select

    def asked(question, choices, **kwargs):
        events.append(("asked", question))
        return select(question, choices, **kwargs)
    monkeypatch.setattr(review.questionary, "select", asked)
    env["answers"].add(REVIEW_LABEL, "Skip for now", _STOP_LABEL)

    review.resolve_new_requests()

    song_questions = [i for i, e in enumerate(events) if e == ("asked", "What should the database do?")]
    looked_up = [i for i, e in enumerate(events) if e[0] == "musicbrainz"]
    # Each case's lookups right before its question; the third, never shown, none
    assert looked_up and not any("SomeChannel3" in events[i][1] for i in looked_up)
    second = [i for i in looked_up if "SomeChannel2" in events[i][1]]
    assert second and min(second) > song_questions[0]
    assert max(i for i in looked_up if "SomeChannel1" in events[i][1]) < song_questions[0]


_STOP_LABEL = "Stop here"


def test_rejected_requests_are_reopened_from_the_menu(env, monkeypatch, capsys):
    session = env["session"]
    name = "shianman_2026-11-23_17-16-56_213.db"
    (env["inbox"] / pr.PROCESSED).mkdir()
    path = _request(env["inbox"], name, songs=[("babotokki", "Masayoshi Takanaka mix")])
    path.rename(env["inbox"] / pr.PROCESSED / name)
    session.add(RejectedSongRequest(artist="babotokki", title="Masayoshi Takanaka mix",
                                    youtube_video_id="ldzbvjLbz3Y", rejected_at="2026-11-25T18:41:04+01:00"))
    session.commit()
    (env["inbox"] / pr.DECISIONS_FILE).write_text(json.dumps({"song:babotokki|masayoshi takanaka mix": {
        "decision": "rejected", "artist": "babotokki", "title": "Masayoshi Takanaka mix",
        "decided_at": "2026-11-25T18:41:04+01:00", "files": [name]}}))
    shown = []
    monkeypatch.setattr(review, "tick_items", lambda question, items, label, **kw: shown.extend(
        label(i) for i in items) or items)
    env["answers"].add("Reopen rejected requests", REVIEW_LABEL, "Skip for now")

    review.resolve_new_requests()

    assert shown == ["babotokki - Masayoshi Takanaka mix  (https://youtu.be/ldzbvjLbz3Y; rejected 2026-11-25 18:41)"]
    assert session.query(RejectedSongRequest).count() == 0
    assert _decisions(env) == {}
    # Asked about again right away
    assert env["answers"].selects[-1][0] == "What should the database do?"
    assert _folder(env, pr.REVIEW) == [name]


def test_a_corrected_mix_is_asked_whether_its_a_full_album(env):
    _request(env["inbox"], "2026-11-26_09-30-00_001.db", songs=[("Mik4000", "WINDOWS XP", 3600)])
    env["answers"].add(REVIEW_LABEL, "Correct the artist", "Mik4000", "WINDOWS XP DnB Mix")
    env["yes_no"].append(True)

    review.resolve_new_requests()

    assert [(e.title, e.get("full_album")) for e in env["imported"]] == [("WINDOWS XP DnB Mix", True)]
