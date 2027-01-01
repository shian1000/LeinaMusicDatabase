"""mdcli (src/agent_cli/, mdcli.py): the agent's commands instead of the
menus, run through agent_cli.main.run() on a temp-file music.db and a temp
inbox. requests list: a case per kind with its option keys and the one
pre-selected; requests answer: add / add_as / correct / reject / skip /
paste_link / a field correction reaching music.db and decisions.json like
the review's answers, files moved, unknown case ids reported, follow-up
questions (the import's, a menu's own picker, the old artist left without
songs) answered by default without blocking and listed - or taken from the
answers file; the editing commands: song set / clear album, song artist with
several artists of one name failing, song merge; a command refused while the
app holds its lock; prompts.scripted() itself; the editor's "-" album.
YouTube, MusicBrainz and the import are faked."""

import fcntl
import importlib
import json
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import questionary
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

repo_root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "src"))

import menu.main_menu  # noqa: F401 - imported first, as main.py does
from agent_cli import editing
from agent_cli import main as cli
from utils.database import app_lock, database_sessions
from utils.database import inbox_field_corrections as fc
from utils.database import inbox_requests as pr
from utils.database import inbox_song_requests as sr
from utils.database.additional_videos import additional_video_ids
from utils.database.albums import register_album_sync
from utils.database.datatables import Album, Artist, Base, RejectedSongRequest, Song
from utils.discoveries import import_engine as ie
from utils.ui import inbox_request_review as review
from utils.ui import prompts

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
FILE = "2026-10-14_09-00-00_001.db"


class _NoTagSession:
    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


@pytest.fixture
def env(tmp_path, monkeypatch):
    inbox = tmp_path / "Inbox"
    (inbox / pr.REVIEW).mkdir(parents=True)
    for module in (pr, review):
        monkeypatch.setattr(module, "INBOX_DIR", inbox)
        monkeypatch.setattr(module, "inbox_available", lambda: True)
    monkeypatch.setattr(pr, "load_changes", lambda: [])
    monkeypatch.setattr(fc, "load_changes", lambda: [])
    monkeypatch.setattr(app_lock, "LOCK_FILE", tmp_path / ".musicdatabase.lock")
    monkeypatch.setattr(app_lock, "WAITING_FILE", tmp_path / ".musicdatabase.waiting")
    monkeypatch.setattr(app_lock, "WRITER_FILE", tmp_path / ".musicdatabase.writer")
    monkeypatch.setattr("agent_cli.context.MDCLI_LOCK_WAIT_SECONDS", 0.3)

    engine = create_engine(f"sqlite:///{tmp_path / 'music.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    register_album_sync(factory)
    session = factory()
    artist = Artist(id=10, name="Elise Trouw")
    session.add_all([Song(id=4601, title="Chromatic", artist=artist, youtube_video_id="dead0", year=2023),
                     Song(id=4602, title="Losing Sleep", artist=artist, youtube_video_id=None, year=2023),
                     Song(id=4603, title="Obsession", artist=Artist(id=11, name="Solo One"), year=2023)])
    session.commit()
    session.close()
    # Every command opens the menus' global sessions: on this file
    monkeypatch.setattr(database_sessions, "_GLOBAL_DATABASE_SESSION", None)
    monkeypatch.setattr(database_sessions, "open_database_sessions", lambda: (factory(), _NoTagSession()))
    monkeypatch.setattr(database_sessions, "apply_song_id_changes", lambda **kw: None)
    # Not the shared test folder's music.db, which another test may leave there empty
    monkeypatch.setattr("utils.database.migrations.has_pending_migrations", lambda name: False)

    monkeypatch.setattr(review, "check_link_cases", lambda cases, on_case=None: {"api": True, "blocked": 0})
    monkeypatch.setattr(review, "check_correction_videos", lambda cases: {"api": True, "blocked": 0})
    monkeypatch.setattr("utils.common.text_utils.check_spelling", lambda artist, title: {
        "found": False, "corrected_artist": artist, "corrected_title": title, "corrected": False})
    # MusicBrainz's reading for one case: set per test in `suggestions`
    suggestions = {}

    def suggest(case, matcher, lookups=None):
        if case.latest.title in suggestions:
            case.suggested, case.suggested_from = suggestions[case.latest.title], "MusicBrainz (test)"
    monkeypatch.setattr(sr, "suggest_from_musicbrainz", suggest)

    imported = []

    def fake_import(entries):  # each entry becomes song 900, 901, ...
        added = []
        for entry in entries:
            entry.song_id = 900 + len(imported)
            imported.append(entry)
            added.append(SimpleNamespace(id=entry.song_id))
        return ie.ImportResult(added, {})
    monkeypatch.setattr(ie, "run_import_batch", fake_import)
    yield {"inbox": inbox, "factory": factory, "imported": imported, "suggestions": suggestions, "tmp": tmp_path}


def _request(inbox: Path, name: str = FILE, dead=(), found=(), fields=(), songs=()) -> Path:
    path = inbox / pr.REVIEW / name
    conn = sqlite3.connect(str(path))
    with conn:
        conn.executescript(REQUEST_SQL)
        conn.execute("INSERT INTO request VALUES (1, ?, NULL, 'Leina Radio')", (WHEN,))
        for song_id, title, dead_id, replacement in dead:
            conn.execute("INSERT INTO dead_youtube_links VALUES (?, ?, 'Elise Trouw', ?, ?, ?, NULL, NULL, NULL)",
                         (song_id, title, dead_id, WHEN, replacement))
        for song_id, title, video_id in found:
            conn.execute("INSERT INTO found_youtube_links VALUES (?, ?, 'Elise Trouw', ?, 'vt', 'vc', ?)",
                         (song_id, title, video_id, WHEN))
        for row_id, column, old, new in fields:
            conn.execute("INSERT INTO field_corrections VALUES ('songs', ?, ?, ?, ?, ?, 'Chromatic', "
                         "'Elise Trouw', ?)", (row_id, column, old, new, row_id, WHEN))
        for artist, title in songs:
            conn.execute("INSERT INTO song_requests (title, artist, source, requested_at) "
                         "VALUES (?, ?, 'youtube', ?)", (title, artist, WHEN))
    conn.close()
    return path


def _run(*argv):
    code, result = cli.run([str(a) for a in argv])
    json.dumps(result, ensure_ascii=False)  # always JSON
    return code, result


def _answer(env, answers, **extra):
    path = env["tmp"] / "answers.json"
    path.write_text(json.dumps({"answers": answers, **extra}), encoding="utf-8")
    return _run("requests", "answer", path)


def _folder(env, folder: str) -> list:
    directory = env["inbox"] / folder
    return sorted(p.name for p in directory.iterdir() if p.suffix == ".db") if directory.exists() else []


def _case(result, case_id):
    return next(c for c in result["cases"] if c["case_id"] == case_id)


def _keys(case) -> list:
    return [o["key"] for o in case["options"]]


# ==================== requests list ====================

def test_list_gives_every_case_with_its_option_keys(env):
    from agent_cli import request_review as rr
    env["suggestions"]["Dean Town Live"] = ("Vulfpeck", "Dean Town")
    _request(env["inbox"], dead=[(4601, "Chromatic", "dead0", "new0")], found=[(4602, "Losing Sleep", "found1")],
             fields=[(4601, "year", 2023, 2022)], songs=[("Vulfpeck", "Dean Town Live")])

    code, result = _run("requests", "list")

    assert code == 0 and result["ok"] and result["review_files"] == 1
    dead = _case(result, "dead:4601:dead0")
    assert dead["kind"] == "dead_link" and dead["song"]["id"] == 4601
    assert _keys(dead) == ["use:new0", "paste_link", "na", "keep", "skip"]
    assert [o["preselected"] for o in dead["options"]] == [True, False, False, False, False]
    assert dead["options"][1]["params"] == {"url": "a YouTube video link or id"}
    found = _case(result, "found:4602")
    assert _keys(found) == ["use:found1", "paste_link", "na", "wrong_video", "skip"]
    field = _case(result, "field:songs:4601:year")
    assert field["leina_radio_had"] == 2023 and field["correction"] == 2022 and field["now"] == 2023
    assert _keys(field) == ["accept", "edit", "keep", "skip"]
    song = _case(result, "song:vulfpeck|dean town live")
    assert song["looks_like"] == [{"artist": "Vulfpeck", "title": "Dean Town"}]
    assert _keys(song) == ["add_as:0", "add", "correct", "reject", "skip"]
    assert song["options"][0]["params"] == {"artist": "Vulfpeck", "title": "Dean Town",
                                             "artist_id": rr._ARTIST_ID}
    # Nothing answered: the file stays, the database as it was
    assert _folder(env, pr.REVIEW) == [FILE]
    assert env["factory"]().get(Song, 4601).year == 2023


# ==================== requests answer ====================

def test_list_leaves_the_songs_as_they_were_and_answer_keeps_its_checks(env, monkeypatch):
    # 2026-12-24: the link check committed what settling a request had set
    # on a song, before the listing's rollback
    from utils.database.datatables import BadYoutubeVideo, SettledSongRequest
    from utils.youtube import manage_youtube_playlists as yt
    monkeypatch.setattr(review, "check_link_cases", pr.check_link_cases)
    monkeypatch.setattr(yt, "search_video_ytdlp", lambda *a, **kw: None)
    monkeypatch.setattr(yt, "videos_exist_via_api", lambda ids, **kw: {v: v != "dead0" for v in ids})
    monkeypatch.setattr(yt, "video_playability", lambda video_id: False)
    path = _request(env["inbox"], dead=[(4601, "Chromatic", "dead0", "new0")], songs=[("Elise Trouw", "Losing Sleep")])
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE song_requests SET youtube_video_id = 'asked0'")
    conn.close()

    def stored():
        with env["factory"]() as s:
            return ({i: v for i, v in s.query(Song.id, Song.youtube_video_id)}, s.query(SettledSongRequest).count(),
                    {v for (v,) in s.query(BadYoutubeVideo.video_id)})
    before = stored()

    _, result = _run("requests", "list")

    assert [c["song_id"] for c in result["settled"]] == [4602]
    assert _case(result, "dead:4601:dead0")["videos"][0]["plays"] is False
    assert stored() == before
    _answer(env, [{"case_id": "dead:4601:dead0", "option": "skip"}])
    assert stored() == ({**before[0], 4602: "asked0"}, 1, {"dead0", "new0"})


def test_repoint_changes_only_the_settled_requests_song(env):
    from utils.database.datatables import SettledSongRequest
    with env["factory"]() as s:
        s.add(SettledSongRequest(id=7, artist="Solo One", title="Obsession", youtube_video_id="v1", song_id=4601,
                                 settled_at=WHEN))
        s.commit()

    assert _run("requests", "repoint", 7, 999)[1]["code"] == "not_found"
    assert _run("requests", "repoint", 8, 4603)[1]["code"] == "not_found"
    code, result = _run("requests", "repoint", 7, 4603)

    assert code == 0 and (result["old"]["id"], result["new"]["id"]) == (4601, 4603)
    with env["factory"]() as s:
        row = s.get(SettledSongRequest, 7)
        assert (row.song_id, row.settled_at, row.title) == (4603, WHEN, "Obsession")
        assert s.get(Song, 4603).youtube_video_id is None and s.get(Song, 4601).youtube_video_id == "dead0"
    assert not (env["inbox"] / "decisions.json").exists()


def test_an_answer_naming_the_song_itself_looks_no_suggestion_up(env, monkeypatch):
    """The lookup costs seconds of MusicBrainz a case; only add_as / same_as need what it finds."""
    asked = []
    monkeypatch.setattr(sr, "suggest_from_musicbrainz",
                        lambda case, matcher, lookups=None: asked.append(case.latest.title))
    _request(env["inbox"], songs=[("Cory Wong", "Golden"), ("Vulfpek", "Animal Spirits"), ("Nobody", "Junk"),
                                  ("Somebody", "Later")])

    _, result = _answer(env, [
        {"case_id": "song:cory wong|golden", "option": "add"},
        {"case_id": "song:vulfpek|animal spirits", "option": "correct", "artist": "Vulfpeck",
         "title": "Animal Spirits"},
        {"case_id": "song:somebody|later", "option": "skip"},
        {"case_id": "song:nobody|junk", "option": "reject"},
    ], fill_missing=False)

    assert asked == ["Junk"]
    assert [r["status"] for r in result["results"]] == ["added", "added", "rejected", "skipped"]


def test_answers_reach_the_database_and_finish_the_file(env):
    env["suggestions"]["Dean Town Live"] = ("Vulfpeck", "Dean Town")
    _request(env["inbox"], dead=[(4601, "Chromatic", "dead0", "new0")], found=[(4602, "Losing Sleep", "found1")],
             fields=[(4601, "year", 2023, 2022)],
             songs=[("Vulfpeck", "Dean Town Live"), ("Cory Wong", "Golden"), ("Vulfpek", "Animal Spirits"),
                    ("Nobody", "Junk")])

    code, result = _answer(env, [
        {"case_id": "dead:4601:dead0", "option": "paste_link", "url": "https://youtu.be/pastedLink1"},
        {"case_id": "found:4602", "option": "use:found1"},
        {"case_id": "field:songs:4601:year", "option": "accept"},
        {"case_id": "song:vulfpeck|dean town live", "option": "add_as:0"},
        {"case_id": "song:cory wong|golden", "option": "add"},
        {"case_id": "song:vulfpek|animal spirits", "option": "correct", "artist": "Vulfpeck",
         "title": "Animal Spirits"},
        {"case_id": "song:nobody|junk", "option": "reject"},
    ], fill_missing=False)

    assert code == 0, result
    by_id = {r["case_id"]: r for r in result["results"]}
    assert by_id["dead:4601:dead0"].get("youtube_video_id") == {"before": "dead0", "after": "pastedLink1"}, by_id
    assert by_id["field:songs:4601:year"]["before"] == 2023 and by_id["field:songs:4601:year"]["after"] == 2022
    assert [(e["artist_name"], e["title"]) for e in env["imported"]] == [
        ("Vulfpeck", "Dean Town"), ("Cory Wong", "Golden"), ("Vulfpeck", "Animal Spirits")]
    assert by_id["song:vulfpeck|dean town live"]["status"] == "added"
    assert by_id["song:vulfpeck|dean town live"]["song_id"] == 900
    assert by_id["song:nobody|junk"]["status"] == "rejected"
    s = env["factory"]()
    assert (s.get(Song, 4601).youtube_video_id, s.get(Song, 4601).year) == ("pastedLink1", 2022)
    assert s.get(Song, 4602).youtube_video_id == "found1"
    assert s.query(RejectedSongRequest).one().title == "Junk"
    assert result["files"]["moved_to_processed"] == [FILE] and _folder(env, pr.PROCESSED) == [FILE]
    decisions = json.loads((env["inbox"] / pr.DECISIONS_FILE).read_text())
    assert decisions["song:vulfpek|animal spirits"]["added_as"] == {
        "artist": "Vulfpeck", "title": "Animal Spirits", "song_id": 902}


def test_a_skipped_or_unanswered_case_keeps_its_file_and_unknown_ids_are_reported(env):
    _request(env["inbox"], dead=[(4601, "Chromatic", "dead0", "new0")], songs=[("Cory Wong", "Golden")])

    code, result = _answer(env, [
        {"case_id": "dead:4601:dead0", "option": "skip"},
        {"case_id": "song:nobody|never sent", "option": "add"},
        {"case_id": "song:cory wong|golden", "option": "add_as:3"},
    ])

    assert code == 0
    by_id = {r["case_id"]: r for r in result["results"]}
    assert by_id["dead:4601:dead0"]["status"] == "skipped"
    assert by_id["song:cory wong|golden"]["status"] == "error"
    assert by_id["song:cory wong|golden"]["code"] == "unknown_option"
    assert [u["case_id"] for u in result["unknown_cases"]] == ["song:nobody|never sent"]
    assert env["imported"] == [] and _folder(env, pr.REVIEW) == [FILE]
    assert env["factory"]().get(Song, 4601).youtube_video_id == "dead0"


def test_a_case_id_typed_in_composed_hangul_is_the_listed_decomposed_one(env):
    # 2026-12-18: 'song:john park 존박|falling mv' typed (NFC) was reported
    # unknown: the listed id, from the names as sent, had the Hangul in jamo (NFD)
    import unicodedata
    sent = unicodedata.normalize("NFD", "John Park(존박)")
    _request(env["inbox"], songs=[(sent, "Falling Again")])
    _, listed = _run("requests", "list")
    assert _case(listed, f"song:{unicodedata.normalize('NFD', 'john park 존박')}|falling again")

    code, result = _answer(env, [{"case_id": "song:john park 존박|falling again", "option": "reject"}])

    assert code == 0 and result["unknown_cases"] == [], result
    assert [r["status"] for r in result["results"]] == ["rejected"]


def test_both_links_take_the_main_one_and_keep_the_other_as_additional(env, monkeypatch):
    def check(cases, on_case=None):
        for case in cases:
            case.our_video_id, case.dead_still_plays, case.checked_at = "ours1", False, WHEN
        return {"api": True, "blocked": 0}
    monkeypatch.setattr(review, "check_link_cases", check)
    _request(env["inbox"], dead=[(4601, "Chromatic", "dead0", "new0")])

    _, listed = _run("requests", "list")
    assert "both_links" in _keys(_case(listed, "dead:4601:dead0"))
    code, result = _answer(env, [{"case_id": "dead:4601:dead0", "option": "both_links", "main": "ours1"}])

    assert code == 0 and result["results"][0]["additional_videos"] == ["new0"]
    s = env["factory"]()
    assert s.get(Song, 4601).youtube_video_id == "ours1" and additional_video_ids(s, 4601) == ["new0"]


def test_follow_up_questions_get_the_unattended_default_and_are_listed(env, monkeypatch):
    # The import asks about a similar song (prompts) and one of its pickers
    # asks questionary directly: neither may wait for a keyboard
    def asking_import(entries):
        prompts.ask_yes_no("Do you wish to use the song already in the database?", rule="import_existing_song")
        picked = questionary.select("Which artist is it?", choices=["A (#1)", "B (#2)"]).ask()
        for entry in entries:
            entry.song_id = 950
        return ie.ImportResult([SimpleNamespace(id=950)], {950: entries[0]}) if picked is None else []
    monkeypatch.setattr(ie, "run_import_batch", asking_import)
    filled = []
    fill_package = importlib.import_module(
        "menu.main_menu.enter_database.manage_database.fetch_database_data.fill_missing_data")
    monkeypatch.setattr(fill_package, "fill_missing_for_import", lambda result, steps=None: filled.append(steps))
    # songs.artist_id onto an existing artist: the old one is left without songs
    _request(env["inbox"], fields=[(4603, "artist_id", 11, "Elise Trouw")], songs=[("Cory Wong", "Golden")])

    code, result = _answer(env, [{"case_id": "field:songs:4603:artist_id", "option": "move_to_artist:10"},
                                 {"case_id": "song:cory wong|golden", "option": "add"}])

    assert code == 0, result
    asked = [(f["prompt"], f["answer"], f["source"]) for f in result["followups"]]
    assert ("yes_no", False, "default") in asked
    assert ("select", None, "default (cancelled)") in asked
    assert ("followup", "keep", "default") in asked
    assert filled == [["albums", "years"]]  # what the menu ticks at first
    s = env["factory"]()
    assert s.get(Song, 4603).artist_id == 10 and s.get(Artist, 11) is not None  # kept: the menu's cancel
    assert {r["case_id"]: r["status"] for r in result["results"]} == {
        "field:songs:4603:artist_id": "done", "song:cory wong|golden": "added"}


def test_follow_up_answers_come_from_the_answers_file(env, monkeypatch):
    asked = []

    def asking_import(entries):
        asked.append(prompts.ask_yes_no("Do you wish to use the song already in the database?",
                                        rule="import_existing_song"))
        asked.append(questionary.select("Which artist is it?", choices=["A (#1)", "B (#2)"]).ask())
        for entry in entries:
            entry.song_id = 950
        return ie.ImportResult([SimpleNamespace(id=950)], {})
    monkeypatch.setattr(ie, "run_import_batch", asking_import)
    _request(env["inbox"], fields=[(4603, "artist_id", 11, "Elise Trouw")], songs=[("Cory Wong", "Golden")])

    code, result = _answer(env, [
        {"case_id": "field:songs:4603:artist_id", "option": "move_to_artist:10", "emptied_artist": "merge"},
        {"case_id": "song:cory wong|golden", "option": "add"},
    ], followups=[{"kind": "import_existing_song", "answer": True}, {"question": "which artist", "answer": "B"}],
        fill_missing=False)

    assert code == 0, result
    assert asked == [True, "B (#2)"]
    assert {(f["prompt"], f["source"]) for f in result["followups"]} >= {
        ("yes_no", "answers"), ("select", "answers"), ("followup", "case")}
    s = env["factory"]()
    assert s.get(Artist, 11) is None and "Solo One" in (s.get(Artist, 10).synonyms or "")


def test_an_unreadable_answers_file_changes_nothing(env):
    _request(env["inbox"], dead=[(4601, "Chromatic", "dead0", "new0")])
    path = env["tmp"] / "answers.json"
    path.write_text('{"answers": [{"case_id": "dead:4601:dead0"}]}')

    code, result = _run("requests", "answer", path)

    assert code == 1 and result["code"] == "bad_answers_file"
    assert _folder(env, pr.REVIEW) == [FILE]


# ==================== editing ====================

def _song_with_album(env):
    s = env["factory"]()
    song = s.get(Song, 4601)
    song.album, song.track_number, song.disc_number = "Chromatic Remixes", 3, 1
    s.commit()
    album_id = song.album_id
    s.close()
    return album_id


def test_song_set_stores_a_field_and_clears_the_album(env):
    album_id = _song_with_album(env)
    assert album_id is not None

    code, result = _run("song", "set", 4601, "year", "2021")
    assert code == 0 and result["changes"] == {"year": {"before": 2023, "after": 2021}}

    code, result = _run("song", "set", 4601, "album", "--clear")
    assert code == 0, result
    assert result["changes"]["album"] == {"before": "Chromatic Remixes", "after": None}
    assert result["changes"]["track_number"] == {"before": 3, "after": None}
    song = env["factory"]().get(Song, 4601)
    assert (song.album, song.album_id, song.track_number, song.disc_number) == (None, None, None, None)

    # A cover's original's year, a live version's studio album's (2026-12-18)
    code, result = _run("song", "set", 4601, "year", "--clear")
    assert code == 0 and result["changes"]["year"] == {"before": 2021, "after": None}
    assert env["factory"]().get(Song, 4601).year is None
    code, result = _run("song", "set", 4601, "language", "--clear")
    assert code == 1 and result["code"] == "bad_arguments"


def test_song_set_project(env):
    from utils.database.projects import add_project
    s = env["factory"]()
    add_project(s, "ESCAPE Series", aliases="ESCAPE")
    s.commit()

    code, result = _run("song", "set", 4601, "project", "escape")
    assert code == 0 and result["changes"] == {"project": {"before": None, "after": "ESCAPE Series"}}
    code, result = _run("song", "set", 4601, "project", "Nobody's")
    assert code == 1 and (result["code"], result["projects"]) == ("not_found", ["ESCAPE Series"])
    code, result = _run("song", "set", 4601, "project", "--clear")
    assert code == 0 and result["changes"]["project"]["after"] is None


def test_a_request_two_artists_share_the_name_of_says_why_it_is_left_out(env, monkeypatch, capsys):
    monkeypatch.setattr(ie, "run_import_batch", lambda entries: ie.ImportResult(skipped=[
        (ie._entry_label(entries[0]), 'Several artists go by "Hey", none picked')]))
    _request(env["inbox"], songs=[("Hey", "Teksański")])

    code, result = _answer(env, [{"case_id": "song:hey|teksanski", "option": "add"}])

    [item] = result["results"]
    assert (item["status"], 'Several artists go by "Hey"' in item["why"]) == ("left_out", True), result
    assert "[1/1] Hey - Teksański" in capsys.readouterr().err


def test_stdout_holds_only_the_json_in_a_real_process(tmp_path):
    # 2026-12-18: `song set ... title` showed edit_db_entry()'s "Updated title
    # for ..." before the JSON - in a tool merging stdout and stderr; in a
    # process of its own (pytest's capture would hide it) stdout is the JSON alone
    import subprocess
    import sys
    script = tmp_path / "child.py"
    script.write_text(f"""
import sys
sys.path.insert(0, {str(Path(__file__).resolve().parents[1] / "src")!r})
from pathlib import Path
from utils.common import debug  # its logs in the temp folder, as conftest does
debug.DEBUG_LOG_FILE, debug.DEBUG_FILE = Path({str(tmp_path)!r}) / "debug.log", Path({str(tmp_path)!r}) / ".debug"
debug.VERBOSITY_LEVEL, debug.DEBUG_ENABLED = 0, False
import menu.main_menu
import agent_cli.main as m
from utils.database.database_management import edit_db_entry
from utils.database.datatables import Artist, Song

def dispatch(args):
    edit_db_entry(Song(title="Chromatic", artist=Artist(name="Elise Trouw")), "title", "Chromatic X")
    import os; os.system("echo a subprocess too")
    return {{"changes": {{"title": "Chromatic X"}}}}
m._dispatch = dispatch
sys.exit(m.main(["song", "set", "1", "title", "Chromatic X"]))
""", encoding="utf-8")
    done = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=120)
    assert json.loads(done.stdout)["changes"] == {"title": "Chromatic X"}, done.stderr
    assert "Updated title for 'Chromatic' by 'Elise Trouw'" in done.stderr and "a subprocess too" in done.stderr


def test_song_artist_with_several_of_that_name_fails_and_lists_them(env):
    s = env["factory"]()
    s.add_all([Artist(id=20, name="Rondo"), Artist(id=21, name="Rondo", origin="Serbia")])
    s.commit()

    code, result = _run("song", "artist", 4602, "Rondo")
    assert code == 1 and result["code"] == "ambiguous"
    assert sorted(c["id"] for c in result["candidates"]) == [20, 21]
    assert env["factory"]().get(Song, 4602).artist_id == 10

    code, result = _run("song", "artist", 4602, "--id", 21)
    assert code == 0 and result["artist"] == {"id": 21, "name": "Rondo"}
    assert env["factory"]().get(Song, 4602).artist_id == 21

    code, result = _run("song", "artist", 4602, "Nobody Yet")
    assert code == 1 and result["code"] == "not_found"
    code, result = _run("song", "artist", 4602, "Nobody Yet", "--new")
    assert code == 0 and result["new_artist"] is True


def test_song_merge_folds_the_dropped_song_into_the_kept_one(env):
    s = env["factory"]()
    s.add(Song(id=4610, title="Chromatic (Visualiser)", artist_id=10, genre="funk", youtube_video_id="dup1"))
    s.commit()

    code, result = _run("song", "merge", 4610, "--into", 4601)

    assert code == 0, result
    assert result["dropped"]["id"] == 4610 and result["changes"]["genre"] == {"before": None, "after": "funk"}
    s = env["factory"]()
    assert s.get(Song, 4610) is None and additional_video_ids(s, 4601) == ["dup1"]


def test_song_delete_of_a_requested_song_needs_the_requests_flag(env, monkeypatch):
    from utils.database.song_references import SongUses
    monkeypatch.setattr("utils.database.song_references.song_uses", lambda song_id: SongUses(requests=1))

    code, result = _run("song", "delete", 4602, "--anyway")
    assert code == 1 and result["code"] == "needs_answer"
    assert env["factory"]().get(Song, 4602) is not None

    code, result = _run("song", "delete", 4602, "--anyway", "--requests", "keep")
    assert code == 0 and result["deleted"]["id"] == 4602
    assert env["factory"]().get(Song, 4602) is None


def test_artist_rename_onto_another_artists_name_is_refused(env):
    code, result = _run("artist", "rename", 11, "Elise Trouw")
    assert code == 1 and result["code"] == "ambiguous" and result["candidates"][0]["id"] == 10

    code, result = _run("artist", "rename", 11, "Solo Two")
    assert code == 0 and result["changes"]["name"] == {"before": "Solo One", "after": "Solo Two"}


def test_a_writing_command_is_refused_while_the_app_is_open(env):
    handle = open(app_lock.LOCK_FILE, "a")
    fcntl.flock(handle, fcntl.LOCK_SH)  # what main.py holds
    try:
        code, result = _run("song", "set", 4601, "year", "2021")
        assert code == cli.EXIT_LOCKED and result["code"] == "locked"
        assert "MusicDatabase is open" in result["error"]
        code, result = _run("song", "show", 4601)  # reading is fine
        assert code == 0 and result["song"]["year"] == 2023
    finally:
        handle.close()
    assert env["factory"]().get(Song, 4601).year == 2023


def test_a_writing_command_refused_while_another_writer_runs_says_so(env):
    handle = app_lock.try_exclusive_lock()  # what the automatic pass, mdcli or a script holds
    try:
        assert app_lock.lock_holder() == app_lock.WRITER
        code, result = _run("song", "set", 4601, "year", "2021")
        assert code == cli.EXIT_LOCKED and "MusicDatabase is open" not in result["error"]
        assert "the automation, mdcli or a script" in result["error"]
    finally:
        handle.close()
    assert app_lock.lock_holder() is None


def test_a_writing_command_waits_for_another_writer_to_finish(env, monkeypatch, capsys):
    import threading
    monkeypatch.setattr("agent_cli.context.MDCLI_LOCK_WAIT_SECONDS", 10)
    handle = app_lock.try_exclusive_lock()
    threading.Timer(0.4, handle.close).start()
    code, result = _run("song", "set", 4601, "year", "2021")
    assert code == 0 and result["ok"]
    assert env["factory"]().get(Song, 4601).year == 2021


# ==================== prompts.scripted() ====================

def test_scripted_answers_by_kind_or_question_and_logs_the_rest():
    with prompts.scripted([{"kind": "import_existing_artist", "answer": True},
                           {"question": "pick a colour", "answer": "blue"},
                           {"kind": "test_agent_cli.helper", "answer": "all"}]) as script:
        assert prompts.ask_yes_no("Use the artist already in the database?", rule="import_existing_artist") is True
        assert prompts.ask_yes_no("Delete everything?") is False  # unattended: no
        assert prompts.choose("Pick a colour", ["red", "blue"]) == "blue"

        def helper():
            return prompts.tick_items("Which?", [1, 2], str, checked=lambda i: i == 1)
        assert helper() == [1, 2]
    assert [(e["prompt"], e["answer"], e["source"]) for e in script.log] == [
        ("yes_no", True, "answers"), ("yes_no", False, "default"), ("choose", "blue", "answers"),
        ("tick", ["1", "2"], "answers")]
    assert script.log[3]["menu_default"] == ["1"]
    assert not prompts.unattended_now()


# ==================== the editor ====================

def test_the_editor_clears_the_album_with_a_dash(env, monkeypatch, capsys):
    from menu.song_actions import edit_songs

    _song_with_album(env)
    s = env["factory"]()
    monkeypatch.setattr(database_sessions, "_GLOBAL_DATABASE_SESSION", (s, _NoTagSession()))
    song = s.get(Song, 4601)
    monkeypatch.setattr(edit_songs.questionary, "select", lambda message, choices: SimpleNamespace(
        ask=lambda: next(c for c in choices if c.startswith("album"))))
    prompts_seen = []
    monkeypatch.setattr("builtins.input", lambda prompt="": prompts_seen.append(prompt) or "-")

    edit_songs.edit_entry_menu(db_object=song)

    assert "'-' = no album" in prompts_seen[0]
    fresh = env["factory"]().get(Song, 4601)
    assert (fresh.album, fresh.album_id, fresh.track_number) == (None, None, None)
    assert "Cleared the album" in capsys.readouterr().out
    assert env["factory"]().query(Album).count() == 1  # the row stays, like any album nobody is on


def test_the_editor_clears_the_year_with_a_dash(env, monkeypatch, capsys):
    from menu.song_actions import edit_songs

    s = env["factory"]()
    monkeypatch.setattr(database_sessions, "_GLOBAL_DATABASE_SESSION", (s, _NoTagSession()))
    song = s.get(Song, 4601)
    assert song.year is not None
    monkeypatch.setattr(edit_songs.questionary, "select", lambda message, choices: SimpleNamespace(
        ask=lambda: next(c for c in choices if c.startswith("year"))))
    prompts_seen = []
    monkeypatch.setattr("builtins.input", lambda prompt="": prompts_seen.append(prompt) or "-")

    edit_songs.edit_entry_menu(db_object=song)

    assert "'-' = no year" in prompts_seen[0]
    assert env["factory"]().get(Song, 4601).year is None
    assert "Cleared the year" in capsys.readouterr().out


def test_song_kind_cover_and_additional_video(env):
    code, result = _run("song", "kind", 4602, "full_album")
    assert code == 0 and result["changes"]["kind"] == {"before": None, "after": "full_album"}

    code, result = _run("song", "cover", 4601, "--artist", "Solo One", "--title", "Obsession")
    assert code == 0, result
    assert result["changes"]["covered_artist"]["after"] == {"id": 11, "name": "Solo One"}

    code, result = _run("song", "add-video", 4601, "https://youtu.be/otherUpld12")
    assert code == 0 and result["changes"]["additional_videos"]["after"] == ["otherUpld12"]
    code, result = _run("song", "add-video", 4602, "otherUpld12")  # another song's video already
    assert code == 1 and "4601" in result["error"]


# ==================== requests status / auto ====================

def test_status_and_the_automatic_pass(env):
    (env["inbox"] / pr.NEW).mkdir()
    (env["inbox"] / pr.NEW / "2026-10-15_09-00-00_002.db").write_bytes(b"not a database")
    _request(env["inbox"])

    code, result = _run("requests", "status")
    assert code == 0 and (result["new_files"], result["review_files"]) == (1, 1)

    code, result = _run("requests", "auto")
    assert code == 0, result
    assert [r["file"] for r in result["rejected"]] == ["2026-10-15_09-00-00_002.db"]
    assert _folder(env, pr.REJECTED) == ["2026-10-15_09-00-00_002.db"]


def test_an_edited_value_and_an_artist_typed_by_hand(env):
    s = env["factory"]()
    s.add_all([Artist(id=20, name="Rondo"), Artist(id=21, name="Rondo", origin="Serbia")])
    s.commit()
    _request(env["inbox"], fields=[(4601, "year", 2023, 2022), (4602, "artist_id", 10, "Rondo")])

    _, listed = _run("requests", "list", "--no-lookups")
    assert "move_to_artist:20" in _keys(_case(listed, "field:songs:4602:artist_id"))
    code, result = _answer(env, [
        {"case_id": "field:songs:4601:year", "option": "edit", "value": "2019"},
        {"case_id": "field:songs:4602:artist_id", "option": "edit", "artist": "Rondo"},
    ])

    assert code == 0
    by_id = {r["case_id"]: r for r in result["results"]}
    assert by_id["field:songs:4601:year"]["after"] == 2019
    assert by_id["field:songs:4602:artist_id"]["code"] == "ambiguous"  # two of that name: never guessed
    assert sorted(c["id"] for c in by_id["field:songs:4602:artist_id"]["candidates"]) == [20, 21]
    s = env["factory"]()
    assert (s.get(Song, 4601).year, s.get(Song, 4602).artist_id) == (2019, 10)
    assert _folder(env, pr.REVIEW) == [FILE]  # the artist correction is still open


# ==================== 2026-12-02: Leina Radio's 59 songs ====================

def test_the_import_split_question_takes_the_menus_ticks_in_requests_answer(env, monkeypatch):
    # "Mezo & Tabb feat. Kasia Wilk" stayed one artist: the unattended default ticked nothing
    split = []

    def splitting_import(entries):
        split.append(prompts.tick_items("Select the names to split (space toggles, enter confirms):",
                                        ["Mezo & Tabb feat. Kasia Wilk", "Earth, Wind & Fire"], str,
                                        checked=lambda name: "feat." in name, rule="split_artists"))
        for entry in entries:
            entry.song_id = 950
        return ie.ImportResult([SimpleNamespace(id=950)], {})
    monkeypatch.setattr(ie, "run_import_batch", splitting_import)
    _request(env["inbox"], songs=[("Mezo & Tabb feat. Kasia Wilk", "Ważne")])

    code, result = _answer(env, [{"case_id": "song:mezo tabb feat kasia wilk|wazne", "option": "add"}],
                           fill_missing=False)

    assert code == 0, result
    assert split == [["Mezo & Tabb feat. Kasia Wilk"]]
    [asked] = [f for f in result["followups"] if f["prompt"] == "tick"]
    assert asked["source"] == "menu default" and asked["answer"] == ["Mezo & Tabb feat. Kasia Wilk"]


def test_a_split_list_outside_requests_answer_keeps_the_unattended_default():
    with prompts.scripted() as script:
        assert prompts.tick_items("Split?", ["A feat. B"], str, checked=True, rule="split_artists") == []
    assert script.log[0]["source"] == "default"


def test_the_similar_song_question_names_its_songs_and_can_be_answered_for_one():
    # A blanket "use the song already in the database" folded Ewa Farna's
    # Czech "Ticho (Fraction)" into her "Cicho"
    about = {"Ticho": "Ewa Farna - Ticho (Fraction): the song already in the database, #7 Ewa Farna - Cicho",
             "Wiadomość": "Ewa Farna - Wiadomość!: the song already in the database, #8 Ewa Farna - Wiadomość"}
    with prompts.scripted([{"kind": "import_existing_song", "question": "Wiadomość!", "answer": True}]) as script:
        answers = {name: prompts.ask_yes_no("Do you wish to use the song already in the database?",
                                            rule="import_existing_song", about=text,
                                            facts={"title_similarity": 0.5})
                   for name, text in about.items()}
    assert answers == {"Ticho": False, "Wiadomość": True}
    assert [(e["about"], e["source"]) for e in script.log] == [(about["Ticho"], "default"),
                                                                (about["Wiadomość"], "answers")]
    assert script.log[0]["facts"] == {"title_similarity": 0.5}


def test_a_request_that_may_be_a_song_offers_it_first_and_settles_as_it(env):
    s = env["factory"]()
    band = Artist(id=40, name="Defekt Muzgó")
    s.add_all([band, Song(id=4700, title="Defekt Muzgó", artist=band)])
    s.commit()
    s.close()
    _request(env["inbox"], songs=[("Defekt Muzgó", "Defekt mózgu")])

    code, listed = _run("requests", "list", "--no-lookups")
    case = _case(listed, "song:defekt muzgo|defekt mozgu")
    assert _keys(case)[0] == "same_as:4700" and case["options"][0]["preselected"]
    assert case["may_be"]["id"] == 4700

    code, result = _answer(env, [{"case_id": "song:defekt muzgo|defekt mozgu", "option": "same_as:4700"}])

    assert code == 0, result
    assert result["results"][0]["status"] == "settled" and result["results"][0]["song_id"] == 4700
    assert env["imported"] == [] and _folder(env, pr.PROCESSED) == [FILE]


def test_song_feat_adds_changes_and_removes_a_credit(env):
    code, result = _run("song", "feat", 4601, "add", "Solo One")
    assert code == 0, result
    assert result["changes"]["additional_artists"]["after"] == [{"id": 11, "name": "Solo One", "role": "feat"}]
    code, result = _run("song", "feat", 4601, "add", "--id", 11, "--role", "main")
    assert code == 0 and result["changes"]["additional_artists"]["after"][0]["role"] == "main"
    code, result = _run("song", "feat", 4601, "add", "Nobody Known")
    assert code == 1 and result["code"] == "not_found"
    code, result = _run("song", "feat", 4601, "add", "Kasia Wilk", "--new")
    assert code == 0 and result["new_artist"]
    code, result = _run("song", "feat", 4601, "remove", "Solo One")
    assert code == 0, result
    s = env["factory"]()
    assert [a.name for a in s.get(Song, 4601).additional_artist_links and
            [link.artist for link in s.get(Song, 4601).additional_artist_links]] == ["Kasia Wilk"]
    code, result = _run("song", "feat", 4601, "remove", "Solo One")
    assert code == 1 and result["code"] == "bad_value"


def test_song_remove_video_takes_an_additional_video_off(env):
    assert _run("song", "add-video", 4601, "extraVideo1")[0] == 0
    code, result = _run("song", "remove-video", 4601, "https://youtu.be/extraVideo1")
    assert code == 0, result
    assert result["changes"]["additional_videos"] == {"before": ["extraVideo1"], "after": []}
    s = env["factory"]()
    s.get(Song, 4601).youtube_video_id = "ownLinkVid1"
    s.commit()
    code, result = _run("song", "remove-video", 4601, "ownLinkVid1")
    assert code == 1 and result["code"] == "bad_arguments"
    code, result = _run("song", "remove-video", 4601, "otherVideo1")
    assert code == 1 and result["code"] == "not_found"


def test_song_trim_lists_sets_and_clears_a_video_s_trim(env):
    s = env["factory"]()
    s.get(Song, 4601).youtube_video_id = "ownLinkVid1"
    s.commit()
    code, result = _run("song", "trim", 4601)
    assert code == 0 and [(r["kind"], r["id"], r["start"]) for r in result["recordings"]] == [
        ("youtube", "ownLinkVid1", "")]
    code, result = _run("song", "trim", 4601, "--video", "ownLinkVid1", "--start", "0:05.5", "--end", "3:45")
    assert code == 0, result
    assert (result["recording"]["start_ms"], result["recording"]["end_ms"]) == (5500, 225_000)
    code, result = _run("song", "trim", 4601, "--video", "ownLinkVid1", "--end", "-")
    assert (result["recording"]["start_ms"], result["recording"]["end_ms"]) == (5500, None)
    assert _run("song", "trim", 4601, "--video", "ownLinkVid1", "--start", "4:00", "--end", "1:00")[1]["code"] \
        == "bad_value"
    assert _run("song", "trim", 4601, "--video", "otherVideo1", "--start", "1")[1]["code"] == "not_found"
    code, result = _run("song", "trim", 4601, "--video", "ownLinkVid1", "--clear")
    assert code == 0 and (result["recording"]["start_ms"], result["recording"]["end_ms"]) == (None, None)
    assert result["recording"]["by_owner"]  # kept, so Leina Radio's trims don't replace it


def test_song_tracks_sets_lists_and_clears_the_songs_inside_a_video(env, tmp_path):
    s = env["factory"]()
    s.get(Song, 4601).youtube_video_id = "ownLinkVid1"
    s.commit()
    path = tmp_path / "list.txt"
    path.write_text("* = muted\n0:20 Elise Trouw - Losing Sleep\n* 4:38 Nobody - Unknown\n")
    code, result = _run("song", "tracks", 4601, "--video", "ownLinkVid1", "--set", path, "--replaceable")
    assert code == 0, result
    assert [(t["start"], t["song_id"], t["muted"]) for t in result["recording"]["tracks"]] == [
        ("0:20", 4602, False), ("4:38", None, True)]
    assert result["recording"]["without_song"] == 1 and not result["recording"]["by_owner"]
    code, result = _run("song", "tracks", 4601)
    assert code == 0 and len(result["recordings"][0]["tracks"]) == 2
    path.write_text("nothing here")
    assert _run("song", "tracks", 4601, "--video", "ownLinkVid1", "--set", path)[1]["code"] == "bad_value"
    assert _run("song", "tracks", 4601, "--video", "otherVideo1", "--clear")[1]["code"] == "not_found"
    assert _run("song", "tracks", 4601, "--clear")[1]["code"] == "bad_arguments"
    code, result = _run("song", "tracks", 4601, "--video", "ownLinkVid1", "--clear")
    assert code == 0 and result["recording"]["tracks"] == [] and result["recording"]["by_owner"]


def test_song_add_goes_through_the_import(env, monkeypatch):
    entries_seen = []

    def adding_import(entries):  # makes the song, as the import would
        from utils.database.database_sessions import open_and_set_global_database_sessions
        session = open_and_set_global_database_sessions()[0]
        for entry in entries:
            entries_seen.append(entry)
            song = Song(id=900, title=entry.title, artist=session.get(Artist, 10), youtube_video_id=entry.youtube_video_id)
            session.add(song)
            session.flush()
            entry.song_id = song.id
        return ie.ImportResult([song], {})
    monkeypatch.setattr(ie, "run_import_batch", adding_import)
    code, result = _run("song", "add", "--artist", "Cory Wong", "--title", "Golden", "--youtube", "goldenVid01",
                        "--kind", "full_album", "--artist-id", "10")
    assert code == 0, result
    [entry] = entries_seen
    assert (entry.artist, entry.title, entry.youtube_video_id, entry["full_album"], entry.artist_id) == (
        "Cory Wong", "Golden", "goldenVid01", True, 10)
    assert result["song_id"] == 900 and result["new_song"] and result["followups"] == []
    code, result = _run("song", "add", "--artist", "X", "--title", "Y", "--youtube", "goldenVid01")
    assert code == 1 and result["code"] == "in_use" and result["song"]["id"] == 900


def test_song_add_answers_the_imports_questions_from_a_file(env, monkeypatch):
    def asking_import(entries):
        prompts.ask_yes_no("Do you wish to use the song already in the database?", rule="import_existing_song",
                           about="Elise Trouw - Chromatic (Live): the song already in the database, #4601 "
                                 "Elise Trouw - Chromatic")
        return ie.ImportResult([], {})
    monkeypatch.setattr(ie, "run_import_batch", asking_import)
    path = env["tmp"] / "followups.json"
    path.write_text(json.dumps({"followups": [{"question": "#4601", "answer": True}]}), encoding="utf-8")

    code, result = _run("song", "add", "--artist", "Elise Trouw", "--title", "Chromatic (Live)", "--followups", path)

    assert code == 1 and result["code"] == "left_out"
    assert [(f["answer"], f["source"]) for f in result["followups"]] == [(True, "answers")]


def test_artist_split_shows_and_applies_the_proposal(env):
    s = env["factory"]()
    s.add_all([Artist(id=50, name="Kasia Wilk"),
               Song(id=4800, title="Ważne", artist=Artist(id=51, name="Mezo feat. Kasia Wilk"))])
    s.commit()
    s.close()

    code, result = _run("artist", "split", 51, 10)
    assert code == 0, result
    [candidate] = result["candidates"]
    assert (candidate["main"], candidate["feat"], candidate["existing"]) == (["Mezo"], ["Kasia Wilk"], {"Kasia Wilk": 50})
    assert result["not_proposed"] == [{"id": 10, "name": "Elise Trouw"}] and not result["applied"]
    assert env["factory"]().get(Artist, 51) is not None

    code, result = _run("artist", "split", 51, "--apply")
    assert code == 0, result
    assert [a["name"] for a in result["split"][0]["into"]] == ["Mezo", "Kasia Wilk"]
    s = env["factory"]()
    song = s.get(Song, 4800)
    assert s.get(Artist, 51) is None and song.artist.name == "Mezo"
    assert [(link.artist_id, link.role) for link in song.additional_artist_links] == [(50, "feat")]


def test_share_publish_publishes_and_says_when_nothing_changed(env, monkeypatch, tmp_path):
    from test_public_database import FakeGithub, _run_migrations
    from utils.database import public_database as pd
    from utils.database.github_release import GithubReleaseClient

    music, tag = tmp_path / "pub" / "music.db", tmp_path / "pub" / "tag.db"
    music.parent.mkdir()
    _run_migrations(music, "music")
    _run_migrations(tag, "tag")
    fake = FakeGithub()
    try:
        monkeypatch.setattr(pd, "PUBLIC_DB_STATE_FILE", str(tmp_path / "state" / "public_database.json"))
        monkeypatch.setattr(pd, "DB_FILES", {"music": music, "tag": tag})
        monkeypatch.setattr(pd.Settings, "github_db_repo", "o/r")
        monkeypatch.setattr(pd.Settings, "github_db_token", "token123")
        monkeypatch.setattr(pd, "GithubReleaseClient", lambda repo, token: GithubReleaseClient(repo, token,
                                                                                                api_url=fake.url))
        monkeypatch.setattr("utils.database.moods.apply_global_mood_changes_quietly", lambda: [])

        code, result = _run("share", "publish")
        assert code == 0, result
        assert result["status"] == "published" and result["url"].startswith(fake.url)
        code, result = _run("share", "publish")
        assert code == 0 and result["status"] == "unchanged" and "--force" in result["hint"]
        fake.log.clear()
        code, result = _run("share", "publish", "--force")
        assert code == 0 and result["status"] == "published" and fake.log

        monkeypatch.setattr(pd.Settings, "github_db_token", "")
        code, result = _run("share", "publish")
        assert code == 1 and result["code"] == "not_set_up"
    finally:
        fake.server.shutdown()
        fake.server.server_close()


def test_run_all_runs_the_steps_in_order_and_logs_each_ones_questions(env, monkeypatch):
    md = importlib.import_module("menu.main_menu.enter_database.manage_database")
    ran = []

    def genres():
        ran.append("genres")
        prompts.tick_items("Save these genres:", ["Ewa Farna - Ticho: pop rock"], str, checked=True,
                           rule="genres_artist")

    def years():
        ran.append("years")
        raise RuntimeError("no network")
    monkeypatch.setattr(md, "RUN_ALL_STEPS", {**md.RUN_ALL_STEPS, "genres": genres, "years": years})

    code, result = _run("run-all", "--steps", "genres,years")
    assert code == 0, result
    assert ran == ["years", "genres"]  # the run's order, not the one given
    years_step, genres_step = result["steps"]
    assert (years_step["step"], years_step["status"]) == ("years", "failed") and "no network" in years_step["error"]
    assert genres_step["status"] == "done" and genres_step["questions"][0]["answer"] == []
    assert result["unanswered"] == 1

    path = env["tmp"] / "followups.json"
    path.write_text(json.dumps({"followups": [{"question": "Save these genres", "answer": "all"}]}), encoding="utf-8")
    code, result = _run("run-all", "--steps", "genres", "--answers", path)
    assert code == 0 and result["steps"][0]["questions"][0]["answer"] == ["Ewa Farna - Ticho: pop rock"]
    assert result["unanswered"] == 0

    code, result = _run("run-all", "--steps", "genres,nonsense")
    assert code == 1 and result["code"] == "bad_arguments"


# ==================== pending questions ====================

def test_pending_list_and_answer_go_through_the_menus_answers(env):
    from utils.database.done_checks import Question, ask_later, done_ids, pending_questions
    ask_later([Question("albums", [4602], "Elise Trouw - Losing Sleep", "Album?", saves="album", typed=True,
                        proposals=[("Losing Sleep EP (Google)", "Losing Sleep EP")]),
               Question("stored_years", [4603], "Solo One - Obsession", "Change to 1999?", saves="year_change",
                        typed=True, proposals=[("1999", 1999)]),
               Question("years", [4602], "Elise Trouw - Losing Sleep", "Year?", saves="year"),  # it has one now
               Question("swapped_songs", [4601], "Elise Trouw - Chromatic", "Swapped?"),
               Question("genres", [9999], "Gone - Song", "Genre?", saves="genre")])  # its song is gone

    code, listed = _run("pending", "list")
    assert code == 0 and listed["count"] == 3, listed
    ids = {q["step"]: q["id"] for q in listed["questions"]}
    swapped = next(q for q in listed["questions"] if q["step"] == "swapped_songs")
    assert swapped["answers"] == ["dismiss", "again"] and not swapped["typed"]

    bad = env["tmp"] / "bad.json"
    for answers in ([{"id": ids["stored_years"], "answer": {"value": "nineteen"}}],
                    [{"id": ids["swapped_songs"], "answer": {"value": "x"}}],
                    [{"id": 12345, "answer": "dismiss"}]):
        bad.write_text(json.dumps(answers))
        code, result = _run("pending", "answer", bad)
        assert code == 1 and result["code"] == "bad_answer", result
    assert len(pending_questions()) == 5  # nothing applied

    good = env["tmp"] / "good.json"
    good.write_text(json.dumps([{"id": ids["albums"], "answer": {"pick": "EP"}},
                                {"id": ids["stored_years"], "answer": {"value": "1999"}},
                                {"id": ids["swapped_songs"], "answer": "dismiss"}]))
    code, result = _run("pending", "answer", good)
    assert code == 0 and [r["done"] for r in result["answered"]] == ["saved", "saved", "dismissed"]

    session = env["factory"]()
    assert (session.get(Song, 4602).album, session.get(Song, 4603).year) == ("Losing Sleep EP", 1999)
    assert pending_questions() == []  # the gone song's and the filled year's settled on their own
    assert 4602 in done_ids("albums", session=session) and 4601 in done_ids("swapped_songs", session=session)


def test_pending_again_lets_the_step_ask_once_more(env):
    from utils.database.done_checks import Question, ask_later, done_ids, mark_done
    mark_done("covers", [4601])
    ask_later([Question("covers", [4601], "Elise Trouw - Chromatic", "Mark it as a cover?")])
    code, listed = _run("pending", "list")
    answers = env["tmp"] / "again.json"
    answers.write_text(json.dumps({"answers": [{"id": listed["questions"][0]["id"], "answer": "again"}]}))

    code, result = _run("pending", "answer", answers)

    assert code == 0 and result["answered"][0]["done"].startswith("asked again")
    assert 4601 not in done_ids("covers", session=env["factory"]())


# ==================== album fill, track numbers ====================

@pytest.fixture
def tracklist(env, monkeypatch):
    """Album #5 of Elise Trouw with "Chromatic" on it; the tracklist lookup
    answers `search`, the import adds each entry as her song."""
    from utils.discoveries import discoveries_manager as dm
    from utils.discoveries.discovery_result import AlbumTrack
    from utils.ui import album_tracks_review as tracks_review

    session = env["factory"]()
    session.add(Album(id=5, title="Unraveling", artist=session.get(Artist, 10)))
    session.flush()
    session.get(Song, 4601).album = "Unraveling"
    session.commit()
    assert session.get(Song, 4601).album_id == 5
    session.close()
    state = {"search": dm.TracklistSearch(dm.TracklistMatch(
        "Unraveling", [AlbumTrack("Chromatic", 1), AlbumTrack("Losing Sleep", 2), AlbumTrack("Awake", 3)],
        2017, "album", {}, "test"))}
    monkeypatch.setattr(tracks_review, "_modules", lambda: ["module"])
    monkeypatch.setattr(dm, "discover_album_tracks", lambda *args, **kwargs: state["search"])
    monkeypatch.setattr(tracks_review, "mark_done", lambda *args, **kwargs: None)
    left = state["left"] = []
    monkeypatch.setattr(prompts, "leave_for_later", lambda questions: left.extend(q for q in questions if q))

    def adding_import(entries):
        session = database_sessions.require_global_database_sessions()[0]
        added = []
        for entry in entries:
            song = Song(title=entry.title, artist=session.get(Artist, entry.artist_id), album=entry.album)
            session.add(song)
            session.flush()
            entry.song_id = song.id
            added.append(song)
        return ie.ImportResult(added, {})
    monkeypatch.setattr(ie, "run_import_batch", adding_import)
    return state


def _on_album(env) -> list:
    songs = env["factory"]().query(Song).filter(Song.album_id == 5)
    return sorted((song.track_number or 0, song.title) for song in songs)


def test_album_fill_puts_the_tracklist_on_one_album(env, tracklist):
    code, result = _run("album", "fill", 5)

    assert code == 0, result
    assert _on_album(env) == [(1, "Chromatic"), (2, "Losing Sleep"), (3, "Awake")]
    assert result["album"]["total_tracks"] == 3 and result["source"] == "test"
    assert [(t["title"], t["song"]["track_number"]) for t in result["tracks"]] == [
        ("Chromatic", 1), ("Losing Sleep", 2), ("Awake", 3)]
    assert [(q["rule"], q["source"], len(q["options"])) for q in result["followups"]] == [
        ("album_tracks", "menu default", 3)]
    assert tracklist["left"] == []


def test_album_fill_takes_the_changes_the_followups_name(env, tracklist):
    path = env["tmp"] / "followups.json"
    path.write_text(json.dumps({"followups": [{"kind": "album_tracks", "answer": ["Losing Sleep"]}]}),
                    encoding="utf-8")
    code, result = _run("album", "fill", 5, "--followups", path)
    assert code == 0, result
    assert _on_album(env) == [(0, "Chromatic"), (2, "Losing Sleep")]
    assert result["tracks"][2]["song"] is None
    assert len(tracklist["left"]) == 2  # wait in the pending questions, as after the menu's


def test_album_fill_says_why_nothing_was_filled(env, tracklist):
    from utils.discoveries import discoveries_manager as dm
    tracklist["search"] = dm.TracklistSearch(None)
    code, result = _run("album", "fill", 5)
    assert code == 1 and result["code"] == "not_found"
    tracklist["search"] = dm.TracklistSearch(None, failed=True)
    code, result = _run("album", "fill", 5)
    assert code == 1 and result["code"] == "lookup_failed"
    session = env["factory"]()
    session.get(Album, 5).type = "compilation"
    session.commit()
    code, result = _run("album", "fill", 5)
    assert code == 1 and result["code"] == "compilation"
    code, result = _run("album", "fill", 77)
    assert code == 1 and result["code"] == "not_found"


def test_song_set_track_and_disc_number(env):
    _song_with_album(env)
    code, result = _run("song", "set", 4601, "track_number", "7")
    assert code == 0 and result["changes"] == {"track_number": {"before": 3, "after": 7}}
    code, result = _run("song", "set", 4601, "disc_number", "2")
    assert code == 0 and result["changes"]["disc_number"]["after"] == 2
    code, result = _run("song", "set", 4601, "disc_number", "--clear")
    assert code == 0 and result["changes"]["disc_number"]["after"] is None
    for value in ("0", "A1"):
        code, result = _run("song", "set", 4601, "track_number", value)
        assert code == 1 and result["code"] == "bad_value"
    code, result = _run("song", "set", 4603, "track_number", "1")  # on no album
    assert code == 1 and result["code"] == "bad_value"


# ==================== file show / set ====================

def test_file_set_pins_a_library_file_which_the_next_index_keeps(env, monkeypatch):
    from utils.database import files_index
    from utils.database.files_index import LibraryFile

    library = env["tmp"] / "library"
    library.mkdir()
    (library / "a.mp3").write_bytes(b"x")
    path = files_index.ensure_files_db(env["tmp"] / "files.db")
    monkeypatch.setattr(files_index, "FILES_DB_PATH", path)
    monkeypatch.setattr(files_index, "_read_tags", lambda file: ("Elise Trouw", "Chromatic", 200))
    monkeypatch.setattr("utils.database.song_references.load_changes", lambda: [])

    def index() -> tuple:
        session = env["factory"]()
        files_index.scan_library(session, root=library, db_path=path)
        session.close()
        with files_index.files_db_session(path) as files:
            row = files.query(LibraryFile).one()
            return row.id, row.song_id, row.match_source

    file_id, song_id, source = index()
    assert (song_id, source) == (4601, "auto")
    code, result = _run("file", "show", file_id)
    assert code == 0 and (result["file"]["path"], result["file"]["song"]["id"]) == ("a.mp3", 4601)

    code, result = _run("file", "set", file_id, "song", 4602)
    assert code == 0, result
    assert result["changes"]["song"]["after"]["id"] == 4602
    (library / "a.mp3").write_bytes(b"changed")  # read again, and still not rematched
    assert index() == (file_id, 4602, "manual")

    code, result = _run("file", "set", file_id, "song", "--clear")
    assert code == 0 and result["file"]["song"] is None
    (library / "a.mp3").write_bytes(b"changed again")
    assert index() == (file_id, None, "manual")

    for argv, wanted in ((("show", 99), "not_found"), (("set", file_id, "song", 99), "not_found"),
                         (("set", file_id, "song"), "bad_arguments")):
        code, result = _run("file", *argv)
        assert code == 1 and result["code"] == wanted


def test_a_request_lists_the_artists_of_its_name_and_the_answer_says_which(env):
    # Two "Hey": the answer couldn't tell which one, so the song was left out (2026-12-30)
    with env["factory"]() as s:
        s.add_all([Artist(id=20, name="Hey", songs=[Song(id=5000, title="Teksański")]), Artist(id=21, name="HEY")])
        s.commit()
    _request(env["inbox"], songs=[("Hey", "Moja i twoja nadzieja"), ("Hey", "[sic!]"), ("Hey", "Zazdrość")])
    code, listed = _run("requests", "list")
    cases = {case["request"]["title"]: case for case in listed["cases"]}
    assert [(a["id"], a["songs"], a["some_songs"]) for a in cases["Zazdrość"]["artists_named"]] == [
        (20, 1, ["Teksański"]), (21, 0, [])]

    code, result = _answer(env, [
        {"case_id": cases["Zazdrość"]["case_id"], "option": "add", "artist_id": 20},
        {"case_id": cases["Moja i twoja nadzieja"]["case_id"], "option": "correct", "artist": "Hey",
         "title": "Moja i twoja nadzieja", "artist_id": "new"},
        {"case_id": cases["[sic!]"]["case_id"], "option": "add", "artist_id": 999}])
    assert {entry.title: entry.artist_id for entry in env["imported"]} == {
        "Zazdrość": 20, "Moja i twoja nadzieja": ie.NEW_ARTIST}
    assert [item["code"] for item in result["results"] if item["status"] == "error"] == ["bad_answer"]


def test_song_set_version_takes_the_given_label_out_of_the_title(env):
    # "Jump (High Tone)" kept its marker in the title next to the label (2026-12-30)
    with env["factory"]() as s:
        s.get(Song, 4601).title = "Chromatic (Night Shift)"
        s.commit()
    code, result = _run("song", "set", 4601, "version", "other", "--label", "Night Shift")
    assert code == 0, result
    song = env["factory"]().get(Song, 4601)
    assert (song.title, song.version_kind, song.version_label) == ("Chromatic", "other", "Night Shift")
