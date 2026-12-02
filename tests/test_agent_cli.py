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
from agent_cli import request_review as rr
from utils.database import app_lock, database_sessions
from utils.database import inbox_field_corrections as fc
from utils.database import inbox_requests as pr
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

    monkeypatch.setattr(review, "check_link_cases", lambda cases, on_case=None: {"api": True, "blocked": 0})
    monkeypatch.setattr(review, "check_correction_videos", lambda cases: {"api": True, "blocked": 0})
    monkeypatch.setattr("utils.common.text_utils.check_spelling", lambda artist, title: {
        "found": False, "corrected_artist": artist, "corrected_title": title, "corrected": False})
    # MusicBrainz's reading for one case: set per test in `suggestions`
    suggestions = {}

    def suggest(case, matcher, lookups=None):
        if case.latest.title in suggestions:
            case.suggested, case.suggested_from = suggestions[case.latest.title], "MusicBrainz (test)"
    monkeypatch.setattr(rr, "suggest_from_musicbrainz", suggest)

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
    assert song["options"][0]["params"] == {"artist": "Vulfpeck", "title": "Dean Town"}
    # Nothing answered: the file stays, the database as it was
    assert _folder(env, pr.REVIEW) == [FILE]
    assert env["factory"]().get(Song, 4601).year == 2023


# ==================== requests answer ====================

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

    code, result = _run("song", "set", 4601, "year", "--clear")
    assert code == 1 and result["code"] == "bad_arguments"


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
        code, result = _run("song", "show", 4601)  # reading is fine
        assert code == 0 and result["song"]["year"] == 2023
    finally:
        handle.close()
    assert env["factory"]().get(Song, 4601).year == 2023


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
