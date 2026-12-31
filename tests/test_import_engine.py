"""The import engine shared by the mp3 and YouTube playlist imports
(utils/discoveries/import_engine.py run_import_batch()), end to end on a
temp-file music.db: new artists and songs created, existing ones reused
(case-insensitively; "Song" is "Song (Remastered)"), a YouTube link filled in
for a song that had none, entries without an artist or title skipped, one new
artist per name in a batch, similar songs and MusicBrainz-corrected artists
asked about only after the whole batch (once per artist name), late entries,
full albums kept apart from tracks, and only the batch's new artists offered
for splitting, and the trace in debug.log (one [Entry] line per entry, the
phases). MusicBrainz, the split and album reviews are faked."""

import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

repo_root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "src"))

from config.constants import SONG_KIND_FULL_ALBUM
from utils.database import database_sessions
from utils.database.datatables import Artist, Base, Song
from utils.common.song_entry import SongEntry
from utils.discoveries import import_engine as ie


@pytest.fixture
def env(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'music.db'}")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    monkeypatch.setattr(database_sessions, "_GLOBAL_DATABASE_SESSION", (session, None))
    monkeypatch.setattr(ie, "_SPELL_CHECK_CACHE", {})
    monkeypatch.setattr(ie, "_VIDEO_CHANNELS", {})
    monkeypatch.setattr(ie.spellcheck_cache, "save", lambda: None)

    spelling = {}  # artist (or (artist, title)) -> what MusicBrainz "corrects" it to
    spell_calls = []

    def check_spelling(artist, title):
        spell_calls.append((artist, title))
        found = spelling.get((artist, title)) or spelling.get(artist)
        return found or {"found": False}

    monkeypatch.setattr(ie, "check_spelling", check_spelling)
    answers, questions = [], []

    def ask_yes_no(question, **kwargs):
        questions.append(question)
        return answers.pop(0)

    monkeypatch.setattr(ie, "ask_yes_no", ask_yes_no)
    split_offers, album_offers = [], []
    monkeypatch.setattr(ie, "review_artist_splits", lambda artists: split_offers.append(list(artists)))
    monkeypatch.setattr(ie, "offer_album_resolution", lambda songs: album_offers.append(list(songs)))
    yield {"session": session, "spelling": spelling, "spell_calls": spell_calls, "answers": answers,
           "questions": questions, "split_offers": split_offers, "album_offers": album_offers}
    session.close()


def _artist(session, name, *titles, **kw):
    artist = Artist(name=name, **kw)
    session.add(artist)
    for title in titles:
        session.add(Song(title=title, artist=artist))
    session.commit()
    return artist


def _entry(artist, title, **kw):
    return {"artist_name": artist, "title": title, **kw}


def _songs(session):
    return sorted((s.artist.name, s.title) for s in session.query(Song))


# ==================== creating and reusing ====================

def test_a_new_artist_and_song_are_created(env):
    session = env["session"]

    added = ie.run_import_batch([_entry("Rammstein", "Sonne", album="Mutter", year="2001", origin="Germany",
                                        language="de", youtube_video_id="StZcUAPRRac")])

    [song] = added
    assert (song.title, song.album, song.year, song.language, song.youtube_video_id) == (
        "Sonne", "Mutter", 2001, "deu", "StZcUAPRRac")
    assert (song.artist.name, song.artist.origin) == ("Rammstein", "Germany")
    assert song.kind is None
    assert env["split_offers"] == [[song.artist]]
    assert env["album_offers"] == [[song]]
    assert env["questions"] == []


def test_feat_artists_are_credited_on_the_new_song(env):
    session = env["session"]
    _artist(session, "Bruno Mars", "Grenade")

    [song] = ie.run_import_batch([_entry("Travie McCoy", "Billionaire", feat_artists=["Bruno Mars", "Someone New"])])

    assert song.title == "Billionaire"
    assert [(link.artist.name, link.role) for link in song.additional_artist_links] == [
        ("Bruno Mars", "feat"), ("Someone New", "feat")]
    assert session.query(Artist).filter(Artist.name == "Bruno Mars").count() == 1


def test_a_year_that_isnt_a_number_is_left_empty(env):
    [song] = ie.run_import_batch([_entry("Rammstein", "Sonne", year="2001?")])

    assert song.year is None


def test_an_existing_artist_is_reused_whatever_the_case(env):
    rammstein = _artist(env["session"], "Rammstein", "Engel")

    [song] = ie.run_import_batch([_entry("RAMMSTEIN", "Sonne")])

    assert song.artist is rammstein
    assert env["session"].query(Artist).count() == 1
    assert env["split_offers"] == []  # only the batch's new artists are offered


@pytest.mark.parametrize("title", ["Engel", "engel", "Engel (Remastered)"])
def test_an_existing_song_is_skipped_and_gets_the_link_it_lacked(env, title, capsys):
    session = env["session"]
    _artist(session, "Rammstein", title)

    added = ie.run_import_batch([_entry("Rammstein", "Engel", youtube_video_id="x2rQzv8OWEY")])

    assert added == []
    [song] = session.query(Song).all()
    assert song.youtube_video_id == "x2rQzv8OWEY"
    assert "Rammstein - Engel (reason - Song already exists)" in capsys.readouterr().out


# Real case (2026-11-12): "Drzewa" was taken for "Dlaczego drzewa nic nie
# mówią" - any title containing the entry's counted - and a folder playlist
# gave the song another song's video. Only a bracket or trailing junk more counts
@pytest.mark.parametrize("entry, stored, same", [
    ("Engel", "Engel (Remastered)", True),
    ("Pay Your Respect", "Pay Your Respect - Official Video", True),
    ("Drzewa", "Dlaczego drzewa nic nie mówią", False),
    ("Love", "Lovely", False),
    ("Song", "Song Two", False),
])
def test_an_entry_is_an_existing_song_only_with_brackets_or_junk_more(entry, stored, same):
    song = Song(title=stored, artist=Artist(name="X"))
    assert (ie.find_existing_song(entry, [song]) is song) is same


def test_an_existing_link_is_never_overwritten(env):
    session = env["session"]
    rammstein = _artist(session, "Rammstein")
    session.add(Song(title="Engel", artist=rammstein, youtube_video_id="old"))
    session.commit()

    ie.run_import_batch([_entry("Rammstein", "Engel", youtube_video_id="new")])

    assert session.query(Song).one().youtube_video_id == "old"


def test_entries_without_an_artist_or_title_are_skipped_with_the_callers_skips(env, capsys):
    added = ie.run_import_batch(
        [_entry("", "Sonne"), _entry("Rammstein", None, _label="track03.mp3"), _entry("Rammstein", "Sonne")],
        pre_skipped=[("broken.mp3", "No tags")])

    assert [s.title for s in added] == ["Sonne"]
    out = capsys.readouterr().out
    assert "Skipped 3 songs:" in out
    assert "broken.mp3 (reason - No tags)" in out
    assert " - Sonne (reason - Missing artist or title)" in out
    assert "track03.mp3 (reason - Missing artist or title)" in out


def test_one_new_artist_per_name_in_a_batch(env):
    added = ie.run_import_batch([_entry("Rammstein", "Sonne"), _entry("rammstein", "Engel")])

    assert env["session"].query(Artist).count() == 1
    assert {s.artist.name for s in added} == {"Rammstein"}


def test_the_added_songs_come_back_by_artist_and_title(env):
    added = ie.run_import_batch([_entry("Rammstein", "Sonne"), _entry("AURORA", "Runaway"),
                                 _entry("Rammstein", "Engel")])

    assert [(s.artist.name, s.title) for s in added] == [("AURORA", "Runaway"), ("Rammstein", "Engel"),
                                                         ("Rammstein", "Sonne")]


# ==================== similar songs ====================

@pytest.mark.parametrize("use_existing", [True, False])
def test_a_similar_song_is_asked_about_after_the_batch(env, use_existing, capsys):
    session = env["session"]
    _artist(session, "Rammstein", "Du hast")
    env["answers"].append(use_existing)

    added = ie.run_import_batch([_entry("Rammstein", "Du hasst", youtube_video_id="W3q8Od5qJio"),
                                 _entry("Rammstein", "Sonne")])

    out = capsys.readouterr().out
    # every entry went through before the question
    assert out.index("Rammstein - Sonne") < out.index("REVIEW: 1 song(s) found a similar match")
    assert env["questions"] == ["Do you wish to use the song already in the database?"]
    existing = session.query(Song).filter_by(title="Du hast").one()
    if use_existing:
        assert [s.title for s in added] == ["Sonne"]
        assert existing.youtube_video_id == "W3q8Od5qJio"
        assert "Rammstein - Du hasst (reason - Song already exists)" in out
    else:
        assert [s.title for s in added] == ["Du hasst", "Sonne"]
        assert existing.youtube_video_id is None
    assert len(env["album_offers"][0]) == len(added)


def test_a_new_song_by_a_new_artist_asks_musicbrainz_and_nothing_else(env):
    ie.run_import_batch([_entry("Rammstein", "Sonne")])

    assert ("Rammstein", "Sonne") in env["spell_calls"]
    assert env["questions"] == []


# ==================== similar artists ====================

def test_a_corrected_artist_is_asked_about_once_after_the_batch(env, capsys):
    session = env["session"]
    rammstein = _artist(session, "Rammstein", "Engel")
    env["spelling"]["Ramstein"] = {"found": True, "corrected_artist": "Rammstein", "corrected_title": ""}
    env["answers"].append(True)

    added = ie.run_import_batch([_entry("Ramstein", "Sonne"), _entry("AURORA", "Runaway"),
                                 _entry("Ramstein", "Mutter")])

    out = capsys.readouterr().out
    assert out.index("AURORA - Runaway") < out.index("REVIEW: 1 artist(s) found a similar match")
    assert env["questions"] == ["Do you wish to use the artist already in the database?"]
    assert sorted((s.artist.name, s.title) for s in added) == [
        ("AURORA", "Runaway"), ("Rammstein", "Mutter"), ("Rammstein", "Sonne")]
    assert {s.artist for s in added if s.title != "Runaway"} == {rammstein}
    assert [a.name for a in env["split_offers"][0]] == ["AURORA"]


def test_refusing_the_corrected_artist_creates_the_new_one(env):
    session = env["session"]
    _artist(session, "Rammstein", "Engel")
    env["spelling"]["Ramstein"] = {"found": True, "corrected_artist": "Rammstein", "corrected_title": ""}
    env["answers"].append(False)

    added = ie.run_import_batch([_entry("Ramstein", "Sonne", origin="Germany"), _entry("Ramstein", "Mutter")])

    new = session.query(Artist).filter_by(name="Ramstein").one()
    assert new.origin == "Germany"
    assert {s.artist for s in added} == {new} and len(added) == 2
    assert env["split_offers"] == [[new]]


def test_a_correction_unlike_the_name_is_not_asked(env):
    _artist(env["session"], "Rammstein", "Engel")
    env["spelling"]["Lindemann"] = {"found": True, "corrected_artist": "Rammstein", "corrected_title": ""}

    [song] = ie.run_import_batch([_entry("Lindemann", "Steh auf")])

    assert song.artist.name == "Lindemann"
    assert env["questions"] == []


def test_a_song_of_a_deferred_artist_can_still_be_a_similar_song(env):
    session = env["session"]
    _artist(session, "Rammstein", "Du hast")
    env["spelling"]["Ramstein"] = {"found": True, "corrected_artist": "Rammstein", "corrected_title": ""}
    env["answers"].extend([True, True])  # use Rammstein, then use "Du hast"

    added = ie.run_import_batch([_entry("Ramstein", "Du hasst")])

    assert added == []
    assert env["questions"] == ["Do you wish to use the artist already in the database?",
                                "Do you wish to use the song already in the database?"]
    assert _songs(session) == [("Rammstein", "Du hast")]


@pytest.mark.parametrize("name, stored", [
    ("Talk Talk", "Small Talk"),
    ("Yakuza OST", "Yakuza 0 OST"),
    ("M.I.A.", "Mia"), ("R.E.M.", "Rem"),
    ("Obongjayar", "Obogjayar"), ("Dawid Podsiadło", "Dawid Podstiadlo"),  # a search for the whole name finds none
])
@pytest.mark.parametrize("answer", [True, False])
def test_an_only_similar_artist_is_asked_about(env, name, stored, answer):
    # 2026-12-23: Talk Talk's songs were Small Talk's, M.I.A.'s mixtape Mia's
    session = env["session"]
    other = _artist(session, stored, "Aquarium")
    env["answers"].append(answer)  # False: what nobody answering gives

    [song] = ie.run_import_batch([_entry(name, "It's My Life")])

    assert env["questions"] == ["Do you wish to use the artist already in the database?"]
    assert song.artist is other if answer else song.artist.name == name
    assert ie.find_matching_artist(name, session) is (None if answer else song.artist)


@pytest.mark.parametrize("name, stored", [
    ("AC/DC", "ACDC"), ("R.E.M.", "REM"), ("R.E.M", "R.E.M."), ("M|O|O|N", "M.O.O.N."),
    ("NO!NO!NO!", "NONONO"), ("P!nk", "P!NK"), ("C.J. Hilton", "CJ Hilton"),
    ("The Caesars", "Caesars"), ("Caesars", "The Caesars"), ("Ellie Goulding", "EllieGoulding"),
    ("Bjork", "Björk"), ("Toše Proeski", "Tose Proeski"), ("DJ TI¨STO", "DJ Tiesto"),
    ("the_miracle_aligner", "The miracle aligner"), ("Rick & Morty", "Rick and Morty"),
    ("Lady aga", "Lady Gaga"), ("Alicia Key", "Alicia Keys"),
])
def test_another_spelling_of_an_artist_is_taken_without_asking(env, name, stored):
    artist = _artist(env["session"], stored, "Engel")

    [song] = ie.run_import_batch([_entry(name, "Sonne")])

    assert song.artist is artist and env["questions"] == []


@pytest.mark.parametrize("a, b, same", [
    ("Rammstien", "Rammstein", True), ("ACDC", "AC/DC", True), ("REM", "R.E.M.", True),
    ("The Bangles", "The Beatles", False), ("Chet Baker", "Chet Faker", False), ("Mia", "M.I.A.", False),
    ("Męskie Granie Orkiestra 2020", "Męskie Granie Orkiestra 2021", False),
])
def test_a_name_spelt_alike_whichever_is_stored(a, b, same):
    assert ie._spelt_alike(a, b) is ie._spelt_alike(b, a) is same


def test_an_artist_written_exactly_so_wins_over_the_other_form(env):
    session = env["session"]
    word, initials = _artist(session, "Mia", "Tanz"), _artist(session, "M.I.A.", "Bad Girls")
    assert ie.find_matching_artist("M.I.A.", session) is initials
    assert ie.find_matching_artist("M.I.A", session) is initials
    assert ie.find_matching_artist("mia", session) is word


# ==================== late entries ====================

def test_late_entries_run_after_the_main_loop_and_before_the_reviews(env, capsys):
    session = env["session"]
    _artist(session, "Rammstein", "Du hast")
    seen = []

    def late_entries():
        seen.append(_songs(session))
        return [_entry("Rammstein", "Du hasst")], [("swapped.mp3", "Left out in the swap review")]

    env["answers"].append(False)
    added = ie.run_import_batch([_entry("AURORA", "Runaway")], late_entries=late_entries)

    assert seen == [[("AURORA", "Runaway"), ("Rammstein", "Du hast")]]
    assert [s.title for s in added] == ["Runaway", "Du hasst"]
    out = capsys.readouterr().out
    assert "REVIEW: 1 song(s) found a similar match" in out
    assert "swapped.mp3 (reason - Left out in the swap review)" in out


# ==================== full albums ====================

def test_a_title_saying_full_album_makes_a_full_album(env):
    [song] = ie.run_import_batch([_entry("Bonobo", "Migration (Full Album)")])

    assert (song.kind, song.album) == (SONG_KIND_FULL_ALBUM, "Migration")


def test_a_track_named_like_a_full_album_is_a_new_song(env):
    """Not even offered as a similar song (find_similar_song() goes through songs_for_entry())."""
    session = env["session"]
    bonobo = _artist(session, "Bonobo")
    session.add(Song(title="Migration", artist=bonobo, kind=SONG_KIND_FULL_ALBUM))
    session.commit()

    [song] = ie.run_import_batch([_entry("Bonobo", "Migration", duration_s=322)])

    assert song.kind is None
    assert session.query(Song).count() == 2
    assert env["questions"] == []


def test_the_full_album_entry_finds_the_full_album(env):
    session = env["session"]
    bonobo = _artist(session, "Bonobo", "Migration")
    session.add(Song(title="Migration", artist=bonobo, kind=SONG_KIND_FULL_ALBUM, album="Migration"))
    session.commit()

    added = ie.run_import_batch([_entry("Bonobo", "Migration (Full Album)", youtube_video_id="album")])

    assert added == []
    full = session.query(Song).filter_by(kind=SONG_KIND_FULL_ALBUM).one()
    track = session.query(Song).filter(Song.kind.is_(None)).one()
    assert (full.youtube_video_id, track.youtube_video_id) == ("album", None)


# ==================== Etap 18 ====================

def test_a_corrected_title_must_be_the_song_not_part_of_its_title(env):
    # DSC-40: MusicBrainz corrected "Lowe" to "Low", and "low" in "lowlands" offered Lowlands as the song
    session = env["session"]
    _artist(session, "Cracker", "Lowlands")
    env["spelling"][("Cracker", "Lowe")] = {"found": True, "corrected_artist": "Cracker", "corrected_title": "Low"}

    [song] = ie.run_import_batch([_entry("Cracker", "Lowe")])

    assert song.title == "Lowe"
    assert env["questions"] == []


def test_the_summary_counts_filled_in_links_and_names_an_artist_once(env, capsys):
    # DSC-42: "updated 0" whatever happened, two lines for one existing artist
    session = env["session"]
    _artist(session, "Hey", "Teksański", "Cisza")

    ie.run_import_batch([_entry("Hey", "Teksański", youtube_video_id="vid1"), _entry("Hey", "Cisza")])

    out = capsys.readouterr().out
    assert "Done! Added 0, updated 1 (a YouTube link filled in)." in out
    assert "Skipped 2 songs:" in out
    assert out.count("Found existing artist") == 1


# ==================== the trace in debug.log (Settings -> Debug log) ====================

def test_each_entry_and_phase_is_logged_from_verbosity_1(env, tmp_path, monkeypatch):
    from utils.common import debug

    log = tmp_path / "debug.log"
    monkeypatch.setattr(debug, "DEBUG_LOG_FILE", log)
    monkeypatch.setattr(debug, "VERBOSITY_LEVEL", 1)
    monkeypatch.setattr(debug, "DEBUG_ENABLED", False)
    rammstein = _artist(env["session"], "Rammstein", "Engel")

    ie.run_import_batch([_entry("Rammstein", "Engel", youtube_video_id="x2rQzv8OWEY", _label="Engel (video)"),
                         _entry("Rammstein", "Sonne"),
                         _entry("", "No artist")])

    lines = log.read_text().splitlines()
    entries = [line.split("] ", 1)[1] for line in lines if "[Entry " in line]
    assert entries[0].startswith(f'[Entry 1/3] "Engel (video)" -> "Rammstein" - "Engel": artist id {rammstein.id}, '
                                 "song exists")
    assert ", YouTube link filled in - " in entries[0] and "SQL " in entries[0]
    sonne = env["session"].query(Song).filter(Song.title == "Sonne").one()
    assert f"artist id {rammstein.id}, new song id {sonne.id}" in entries[1]
    assert "skipped, no artist or title" in entries[2]
    phases = [line.split("[Phase] ", 1)[1] for line in lines if "[Phase] " in line]
    assert "Import 3 entry(ies) - start" in phases
    assert any(p.startswith("Reviews after the import (includes waiting for answers) - ") for p in phases)
    assert any("[Import] done: 1 added, 1 linked to a video, 2 skipped; MusicBrainz request stats:" in line
               for line in lines)


# ==================== which entry each song came from (ImportResult) ====================

def test_the_result_pairs_every_song_with_its_entry(env):
    from utils.common.song_entry import SongEntry
    session = env["session"]
    _artist(session, "Rammstein", "Engel", "Du hast")
    env["answers"].append(True)  # "Du hasst" is the "Du hast" already there
    new = SongEntry(_entry("AURORA", "Runaway"), source="youtube", raw_text="AURORA - Runaway (Official Video)")
    found = SongEntry(_entry("Rammstein", "engel"), source="mp3")
    similar = SongEntry(_entry("Rammstein", "Du hasst"), source="youtube")

    result = ie.run_import_batch([new, found, similar, _entry("Rammstein", "Engel")])

    assert [s.title for s in result] == ["Runaway"] and isinstance(result, list)
    by_title = {session.get(Song, song_id).title: entry for song_id, entry in result.entries.items()}
    # added, matched, chosen in the review - the first entry of a song stays
    assert by_title == {"Runaway": new, "Engel": found, "Du hast": similar}
    assert by_title["Runaway"] is new and result.entry_for(result[0]).raw_text == new.raw_text
    # each entry knows its song; one the import left out, none
    assert [e.song_id for e in (new, found, similar)] == [session.query(Song).filter(Song.title == t).one().id
                                                         for t in ("Runaway", "Engel", "Du hast")]
    left_out = SongEntry(_entry("Rammstein", ""))
    ie.run_import_batch([left_out])
    assert left_out.song_id is None


def test_a_song_added_after_a_review_has_its_entry(env):
    session = env["session"]
    _artist(session, "Rammstein", "Du hast")
    env["answers"].append(False)  # "Du hasst" is a new song
    result = ie.run_import_batch([_entry("Rammstein", "Du hasst")])
    assert [s.title for s in result] == ["Du hasst"] and result.entry_for(result[0]).title == "Du hasst"


def test_an_entry_held_back_for_a_similar_artist_has_its_song_too(env):
    session = env["session"]
    _artist(session, "Rammstein", "Engel")
    env["spelling"]["Ramstein"] = {"found": True, "corrected_artist": "Rammstein", "corrected_title": ""}
    env["answers"].append(True)
    result = ie.run_import_batch([_entry("Ramstein", "Sonne")])
    assert result.entry_for(result[0]).artist == "Ramstein"


# ==================== Leina Radio's requests, 2026-11-22 ====================

@pytest.mark.parametrize("artist", ["Pokahontaz feat. Bob One", "Pokahontaz ft. Bob One"])
def test_an_a_feat_b_artist_finds_the_main_artists_song_before_any_artist_is_made(env, artist):
    # "Czarne lustra" by "Pokahontaz feat. Bob One" was added as a new
    # artist's song beside Pokahontaz's own #3742, split only afterwards
    session = env["session"]
    pokahontaz = _artist(session, "Pokahontaz")
    session.add(Song(id=3742, title="Czarne lustra", artist=pokahontaz))
    session.commit()
    entry = ie.as_entry(_entry(artist, "Czarne lustra", youtube_video_id="Bij1mFZv98M"))

    result = ie.run_import_batch([entry])

    assert result == [] and entry.song_id == 3742
    assert _songs(session) == [("Pokahontaz", "Czarne lustra")]
    assert {a.name for a in session.query(Artist)} == {"Pokahontaz", "Bob One"}
    song = session.get(Song, 3742)
    assert [(link.artist.name, link.role) for link in song.additional_artist_links] == [("Bob One", "feat")]
    assert song.youtube_video_id == "Bij1mFZv98M"
    # Only the guest is new: no joined name to split
    assert [[a.name for a in offer] for offer in env["split_offers"]] == [["Bob One"]]


def test_an_a_feat_b_artist_with_a_song_the_main_artist_lacks_goes_on_as_before(env):
    _artist(env["session"], "Mrozu", "Szerokie wody")

    [song] = ie.run_import_batch([_entry("Mrozu feat. Tomson", "Nowa piosenka")])

    # A new artist, offered for splitting at the end - the review's call
    assert song.artist.name == "Mrozu feat. Tomson"
    assert [a.name for a in env["split_offers"][0]] == ["Mrozu feat. Tomson"]


def test_a_mix_as_long_as_a_full_album_keeps_its_name_whole(env):
    # The owner's "SoulSearchAndDestroy - Summer Paradise (Future Funk -
    # Vaporwave - Electronic Mix)", 45 minutes, was stored "Summer Paradise", a remix
    title = "Summer Paradise (Future Funk - Vaporwave - Electronic Mix)"
    [song] = ie.run_import_batch([_entry("SoulSearchAndDestroy", title, duration_s=2691)])

    assert (song.title, song.version_kind, song.version_label) == (title, None, None)


def test_a_mix_of_a_songs_length_is_still_a_remix(env):
    [song] = ie.run_import_batch([_entry("Daft Punk", "One More Time (Club Mix)", duration_s=330)])

    assert (song.title, song.version_kind, song.version_label) == ("One More Time", "remix", "Club Mix")


def test_a_request_by_an_artist_named_like_a_domain_is_its_song(env):
    # "dylan.pl" was emptied as a download site's name: "None - Adam dał
    # imiona zwierzętom (reason - Missing artist or title)"
    from utils.common.sanitize import SOURCE_REQUEST, sanitize_metadata
    from utils.common.song_entry import SongEntry

    session = env["session"]
    dylan = _artist(session, "dylan.pl")
    session.add(Song(id=6971, title="Adam dał imiona zwierzętom", artist=dylan))
    session.commit()
    entry = sanitize_metadata(SongEntry({"artist_name": "dylan.pl", "title": "Adam dał imiona zwierzętom",
                                         "feat_artists": []}, source=SOURCE_REQUEST), SOURCE_REQUEST)

    assert ie.run_import_batch([entry]) == [] and entry.song_id == 6971


# ==================== Leina Radio's requests, 2026-11-25 ====================

@pytest.mark.parametrize("unattended", [False, True])
def test_a_new_song_takes_musicbrainz_accents_but_not_its_case(env, unattended):
    # "Detour - Plesem sama" was added so although MusicBrainz spells it
    # "Plešem sama"; "Kese etikete" vs "Kese Etikete" is only a case change
    from utils.ui.prompts import unattended as nobody_asked

    session = env["session"]
    _artist(session, "Detour", "Ljubav")
    env["spelling"][("Detour", "Plesem sama")] = {"found": True, "corrected_artist": "Detour",
                                                   "corrected_title": "Plešem sama"}
    env["spelling"][("Bojana Vunturišević", "Kese etikete")] = {
        "found": True, "corrected_artist": "Bojana Vunturišević", "corrected_title": "Kese Etikete"}
    env["spelling"][("Ukanose", "Gintariniai Kariai")] = {"found": True, "corrected_artist": "Ūkanose",
                                                          "corrected_title": "Gintariniai kariai"}
    entries = [_entry("Detour", "Plesem sama"), _entry("Bojana Vunturišević", "Kese etikete"),
               _entry("Ukanose", "Gintariniai Kariai")]

    if unattended:
        with nobody_asked():
            ie.run_import_batch(entries)
    else:
        ie.run_import_batch(entries)

    assert _songs(session) == [("Bojana Vunturišević", "Kese etikete"), ("Detour", "Ljubav"),
                               ("Detour", "Plešem sama"), ("Ūkanose", "Gintariniai Kariai")]
    assert env["questions"] == []


def test_musicbrainz_accents_arent_taken_over_the_channels_plain_spelling(env, monkeypatch):
    # 2026-12-01, "Download (2018.10)": "KASTYTIS KERBEDIS - Sustok, traukinį"
    # (video SUXPM3Lxfk8, channel "Kastytis Kerbedis Official") was added as
    # "Kąstytis Kerbedis", MusicBrainz's own misspelling
    from utils.common.sanitize import SOURCE_REQUEST, sanitize_metadata
    from utils.common.song_entry import SongEntry
    from utils.youtube import import_from_playlist

    fetched = []
    videos = {"SUXPM3Lxfk8": {"channel": "Kastytis Kerbedis Official", "title": "KASTYTIS KERBEDIS - Sustok, traukinį"},
              "plesem01": {"channel": "Detour", "title": "Detour - Plesem sama"}}
    monkeypatch.setattr(import_from_playlist, "fetch_video_info",
                        lambda video_id: fetched.append(video_id) or videos.get(video_id))
    env["spelling"][("KASTYTIS KERBEDIS", "Sustok, traukinį")] = {
        "found": True, "corrected_artist": "Kąstytis Kerbedis", "corrected_title": "Sustok, traukinį"}
    env["spelling"][("Detour", "Plesem sama")] = {"found": True, "corrected_artist": "Detour",
                                                   "corrected_title": "Plešem sama"}

    def request(artist, title, video_id):
        return sanitize_metadata(SongEntry({"artist_name": artist, "title": title, "feat_artists": [],
                                            "youtube_video_id": video_id}, source=SOURCE_REQUEST), SOURCE_REQUEST)

    ie.run_import_batch([request("KASTYTIS KERBEDIS", "Sustok, traukinį", "SUXPM3Lxfk8"),
                         request("Detour", "Plesem sama", "plesem01")])

    assert _songs(env["session"]) == [("Detour", "Plešem sama"), ("KASTYTIS KERBEDIS", "Sustok, traukinį")]
    assert fetched == ["SUXPM3Lxfk8", "plesem01"]  # only where MusicBrainz adds accents
    # a channel spelling it with the accents leaves them, and the playlist import's channel is used as read
    accented = SongEntry({"artist_name": "Kastytis Kerbedis", "title": "Sustok, traukinį"},
                         source="youtube", channel="Kąstytis Kerbedis")
    env["spelling"][("Kastytis Kerbedis", "Sustok, traukinį")] = env["spelling"][("KASTYTIS KERBEDIS", "Sustok, traukinį")]
    assert ie.musicbrainz_accents(accented, "corrected_artist") == "Kąstytis Kerbedis"
    accented.channel = "KastytisKerbedisOfficial"  # not the name's words
    assert ie.musicbrainz_accents(accented, "corrected_artist") == "Kąstytis Kerbedis"
    accented.channel = "Kastytis Kerbedis - Topic"
    assert ie.musicbrainz_accents(accented, "corrected_artist") is None
    assert fetched == ["SUXPM3Lxfk8", "plesem01"]


def _rondos(session):
    # 2026-12-01: a request for the Lithuanian "Rondo" went to the Russian
    # "Рондо" (Latin form "Rondo"), which was the only one then
    russian = _artist(session, "Рондо", "Kaskadior", id=307, name_latin="Rondo")
    lithuanian = _artist(session, "Rondo", "Eglė mano sesė", id=5113)
    return russian, lithuanian


def test_an_artist_name_several_artists_go_by_is_asked(env, monkeypatch):
    from utils.ui import prompts

    session = env["session"]
    russian, _ = _rondos(session)
    asked = []
    monkeypatch.setattr(prompts, "choose", lambda question, choices, back="Back": asked.append(
        (question, [c.title for c in choices], back)) or choices[0].value)

    songs = ie.run_import_batch([_entry("Rondo", "Margarita"), _entry("RONDO", "Laikas")])

    assert asked == [('Which artist is "Rondo"?', ["Рондо (#307)", "Rondo (#5113)", 'A new artist "Rondo"'], "Skip it")]
    assert [song.artist_id for song in songs] == [russian.id, russian.id]  # asked once for the name
    assert ("Рондо", "Margarita") in _songs(session) and ("Рондо", "Laikas") in _songs(session)


def test_a_new_artist_of_a_name_several_go_by(env, monkeypatch):
    from utils.ui import prompts

    session = env["session"]
    _rondos(session)
    monkeypatch.setattr(prompts, "choose", lambda question, choices, back="Back": choices[-1].value)

    [song] = ie.run_import_batch([_entry("Рондо", "Margarita")])  # "Рондо" is the Lithuanian's "Rondo" too

    assert song.artist.name == "Рондо" and song.artist.id not in (307, 5113)


def test_an_artist_name_several_go_by_is_never_picked_unattended(env):
    from utils.ui.prompts import unattended

    session = env["session"]
    _rondos(session)
    _artist(session, "BECK", "Moon on the Water")
    _artist(session, "Beck", "Loser")

    with unattended():
        result = ie.run_import_batch([_entry("Rondo", "Margarita"), _entry("Beck", "Devils Haircut")])

    assert result == [] and session.query(Song).count() == 4
    assert result.why_skipped(_entry("Rondo", "Margarita")) == 'Several artists go by "Rondo", none picked'


def test_an_entry_whose_artist_is_known_isnt_asked_about(env):
    # Tracks of an album of Journey (#5340), one of two artists of the name (2026-12-25)
    from utils.ui.prompts import unattended

    session = env["session"]
    russian, lithuanian = _rondos(session)
    known, unknown = _entry("Rondo", "Margarita"), _entry("Rondo", "Laikas")
    known = ie.as_entry(known)
    known.artist_id = lithuanian.id

    with unattended():
        [song] = ie.run_import_batch([known, unknown])

    assert (song.title, song.artist_id) == ("Margarita", lithuanian.id)
    assert known.copy_with(title="x").artist_id == lithuanian.id and known.copy_with(artist="x").artist_id is None


def test_one_artist_by_its_latin_form_is_still_found_unasked(env, monkeypatch):
    from utils.ui import prompts

    session = env["session"]
    russian = _artist(session, "Рондо", "Kaskadior", id=307, name_latin="Rondo")
    monkeypatch.setattr(prompts, "choose", lambda *a, **kw: pytest.fail("asked"))

    [song] = ie.run_import_batch([_entry("Rondo", "Margarita")])

    assert song.artist_id == russian.id
    assert ie.same_name_artists("rondo", session) == [russian]


def test_an_artist_written_with_and_is_the_one_written_with_a_plus(env):
    # "Florence and the Machine" is "Florence + the Machine"
    session = env["session"]
    florence = _artist(session, "Florence + the Machine", "Dog Days Are Over")

    [song] = ie.run_import_batch([_entry("Florence and the Machine", "Drumming Song")])

    assert song.artist_id == florence.id
    assert session.query(Artist).count() == 1


def test_the_matcher_finds_the_song_of_the_artist_spelling_and_otherwise(env):
    # "The Ball And Chain - Don't Tell Me Everything" was song #241 of a duplicate
    # "The Ball & Chain" (closest_song_of_artist_score 0.229)
    session = env["session"]
    ball = _artist(session, "The Ball & Chain")
    session.add(Song(id=241, title="Don't Tell Me Everything", artist=ball))
    _artist(session, "The Ball And Chain", "Gera (LIVE cover)")
    _artist(session, "The Ball", "Don't Tell Me Everything")
    matcher = ie.LocalSongMatcher(session)

    assert matcher.match(_entry("The Ball And Chain", "Don't Tell Me Everything")).id == 241
    assert matcher.match(_entry("The Ball & Chain", "Gera (LIVE cover)")).artist.name == "The Ball And Chain"
    # A joined credit is still two artists: "The Ball" isn't "The Ball & Chain"
    assert matcher.match(_entry("The Ball", "Gera (LIVE cover)")) is None


@pytest.mark.parametrize("title, expected", [
    ("Thriller - Wanna Be Startin' Somethin'", ("Thriller", "Wanna Be Startin' Somethin'", False)),
    ("Hora Din Moldova - Official Video HD", ("Hora Din Moldova", "Official Video HD", True)),
    ("Jestes Lekiem Na Cale Zlo - a great Polish song",
     ("Jestes Lekiem Na Cale Zlo", "a great Polish song", True)),
    ("Song - Live", None),          # a version's marker
    ("Song (Part 1 - Intro)", None),  # inside a bracket
    ("Self-Control", None),
    (None, None),
])
def test_dashed_title(title, expected):
    assert ie.dashed_title(title) == expected


def test_the_last_part_of_a_dashed_title_is_the_song(env):
    # "Michael Jackson - Thriller - Wanna Be Startin' Somethin'" was taken for
    # "Thriller", its album (2026-12-25)
    session = env["session"]
    jackson = _artist(session, "Michael Jackson", "Thriller")
    session.add(Song(title="Beat It", artist=jackson, album="Thriller"))
    session.flush()
    matcher = ie.LocalSongMatcher(session)
    wanted = _entry("Michael Jackson", "Thriller - Wanna Be Startin' Somethin'")
    assert matcher.match(wanted) is None and matcher.match_similar(wanted) is None

    session.add(Song(title="Wanna Be Startin' Somethin'", artist=jackson))
    session.flush()
    matcher = ie.LocalSongMatcher(session)
    assert matcher.match(wanted).title == "Wanna Be Startin' Somethin'"
    assert matcher.match(_entry("Michael Jackson", "Thriller - Wanna Be Startin Somethin")).title == (
        "Wanna Be Startin' Somethin'")
    # Upload words after the dash still leave the first part, and so does any
    # text after a title that is no album
    assert matcher.match_similar(_entry("Michael Jackson", "Beat It - Pepsi Tour 1984")).title == "Beat It"
    assert matcher.match_similar(_entry("Michael Jackson", "Thriller - Official Soundtrack Clip")).title == "Thriller"


# ==================== Leina Radio's requests, 2026-11-26 ====================

def test_a_request_added_as_a_full_album_is_one_and_its_mix_title_stays_whole(env):
    # Mixes are added, not rejected (owner, 2026-11-26): "babotokki - Masayoshi
    # Takanaka mix" (ldzbvjLbz3Y) is a whole mix, filed under its own title -
    # no remix of a "Masayoshi Takanaka", also with no length known
    entry = ie.as_entry(_entry("babotokki", "Masayoshi Takanaka mix", youtube_video_id="ldzbvjLbz3Y"))
    entry["full_album"] = True

    [song] = ie.run_import_batch([entry])

    assert (song.title, song.kind, song.album, song.version_kind) == (
        "Masayoshi Takanaka mix", "full_album", "Masayoshi Takanaka mix", None)
    # Without it, the same title is a remix's name (as before)
    [plain] = ie.run_import_batch([_entry("babotokki", "Lofi Beat (Night Mix)")])
    assert (plain.kind, plain.version_kind) == (None, "remix")


def _feat_entry(title, feats):
    entry = ie.as_entry(_entry("K/DA", title))
    entry["feat_artists"] = feats
    return entry


def test_a_feat_list_joined_by_and_credits_each_known_artist(env):
    # "K/DA - VILLAIN ft. Madison Beer and Kim Petras" credited one artist
    # "Madison Beer and Kim Petras" (2026-11-26)
    session = env["session"]
    _artist(session, "Madison Beer", "Selfish")
    _artist(session, "Kim Petras", "Heart to Break")

    [song] = ie.run_import_batch([_feat_entry("VILLAIN", ["Madison Beer and Kim Petras"])])

    assert sorted((link.artist.name, link.role) for link in song.additional_artist_links) == [
        ("Kim Petras", "feat"), ("Madison Beer", "feat")]
    assert session.query(Artist).filter(Artist.name.like("%and%")).count() == 0


def test_a_feat_list_of_artists_only_musicbrainz_knows_is_split_too(env, monkeypatch):
    from utils.common import musicbrainz_artists
    asked = []
    monkeypatch.setattr(musicbrainz_artists, "artist_on_musicbrainz",
                        lambda name: asked.append(name) or name in {"Madison Beer", "Kim Petras"})

    [song] = ie.run_import_batch([_feat_entry("VILLAIN", ["Madison Beer and Kim Petras"])])

    assert sorted(link.artist.name for link in song.additional_artist_links) == ["Kim Petras", "Madison Beer"]
    assert "Madison Beer and Kim Petras" in asked  # the whole name first: not an artist there


@pytest.mark.parametrize("known", ["Simon and Garfunkel", "Simon & Garfunkel"])
def test_a_known_band_with_and_in_its_name_stays_whole(env, monkeypatch, known):
    from utils.common import musicbrainz_artists
    session = env["session"]
    _artist(session, known, "The Boxer")
    _artist(session, "Simon", "Song A")
    _artist(session, "Garfunkel", "Song B")
    monkeypatch.setattr(musicbrainz_artists, "artist_on_musicbrainz", lambda name: True)

    [song] = ie.run_import_batch([_feat_entry("Mrs. Robinson Cover", ["Simon and Garfunkel"])])

    assert [link.artist.name for link in song.additional_artist_links] == [known]


def test_a_band_musicbrainz_knows_whole_isnt_split_by_its_parts(env, monkeypatch):
    # Both parts are artists of music.db, but MusicBrainz has the band itself
    from utils.common import musicbrainz_artists
    session = env["session"]
    _artist(session, "Simon", "Song A")
    _artist(session, "Garfunkel", "Song B")
    monkeypatch.setattr(musicbrainz_artists, "artist_on_musicbrainz", lambda name: name == "Simon & Garfunkel")

    [song] = ie.run_import_batch([_feat_entry("Bridge", ["Simon and Garfunkel"])])

    assert [link.artist.name for link in song.additional_artist_links] == ["Simon and Garfunkel"]


# ==================== Leina Radio's requests, 2026-12-02 ====================

@pytest.mark.parametrize("answer, credited", [(False, "Zbigniew Stonoga"), (True, "ｚｂｉｇｎｉｅｗ　ｓｔｏｎｏｇａ　ョ壱遺")])
def test_an_artist_whose_name_only_has_words_more_is_asked_about(env, answer, credited):
    # "Zbigniew Stonoga" went to the junk-named artist without a question
    # (similarity 0.89)
    _artist(env["session"], "ｚｂｉｇｎｉｅｗ　ｓｔｏｎｏｇａ　ョ壱遺", "Inne nagranie")
    env["answers"].append(answer)

    [song] = ie.run_import_batch([_entry("Zbigniew Stonoga", "Przemówienie")])

    assert env["questions"] == ["Do you wish to use the artist already in the database?"]
    assert song.artist.name == credited


@pytest.mark.parametrize("a, b, extends", [
    ("Zbigniew Stonoga", "ｚｂｉｇｎｉｅｗ　ｓｔｏｎｏｇａ　ョ壱遺", True), ("Kult", "Kult Band", True), ("The Kult", "Kult", False),
    ("Liquid Tension Experimant", "Liquid Tension Experiment", False), ("Kult", "Kult", False),
])
def test_extends_by_words(a, b, extends):
    assert ie.extends_by_words(a, b) == extends


@pytest.mark.parametrize("title, songs, found", [
    ("Igra rokenrol cela Jugoslavija", ["Igra rok en rol cela Jugoslavija"], 0),
    ("Bułgarskie centrum hu***y", ["Bułgarskie Centrum Hujozy"], 0),
    ("真夜中のドア〜stay with me", ["真夜中のドア/Stay With Me"], 0),
    ("Rokenrol", ["Rok en rol"], None),                        # too short
    ("Bułgarskie centrum hu***y", ["Bułgarskie Centrum Hujozy", "Bułgarskie Centrum Huligany"], None),  # two fit
    ("Bułgarskie centrum hu***y", ["Bułgarskie Centrum"], None),
    # A file name's "_" for the "*", the same letters censored: first, and however short
    ("J*BIĘ TO WSZYSTKO", ["Jebię to wszystko", "J_BIĘ TO WSZYSTKO"], 1),
    ("F**K PUTIN!", ["F__K PUTIN!"], 0),
    ("F**K PUTIN!", ["Folk Putin"], None),
])
def test_find_song_loosely_spaces_and_stars(env, title, songs, found):
    artist = _artist(env["session"], "Someone", *songs)
    result = ie.find_song_loosely(title, list(artist.songs))
    assert (result.title if result else None) == (songs[found] if found is not None else None)


@pytest.mark.parametrize("title, songs, found", [
    # A dropped g, either side (a Leina Radio request, 2026-12-03)
    ("Since I've Been Lovin' You", ["Since I've Been Loving You", "Kashmir"], 0),
    ("Since I’ve Been Loving You", ["Since I've Been Lovin' You"], 0),
    ("Lovin' You", ["Loving You", "Lovin You Baby"], 0),
    ("Rock 'n' Roll", ["Rocking Roll"], None),
    # "A / B" as the stored "A (B)", B spelt about the same
    ("Losing Time / Grande Finale", ["Losing Time (Grand Finale)", "Pull Me Under"], 0),
    ("Losing Time / Grande Finale + Lyrics", ["Losing Time (Grand Finale)"], 0),
    ("Penny Lane / Strawberry Fields Forever", ["Penny Lane"], None),   # two songs, no bracket
    ("Losing Time / Something Else", ["Losing Time (Grand Finale)"], None),
])
def test_find_song_loosely_dropped_g_and_slash(env, title, songs, found):
    artist = _artist(env["session"], "Someone", *songs)
    result = ie.find_song_loosely(title, list(artist.songs))
    assert (result.title if result else None) == (songs[found] if found is not None else None)


# ==================== Leina Radio's playlist request, 2026-12-11 ====================

def _request_entry(artist, title, raw, **kw):
    """A song request answered "correct" with the stored names: the import
    entry keeps the request's own title as its raw text (case.metadata())."""
    from utils.common.song_entry import SongEntry
    return SongEntry(_entry(artist, title, **kw), raw_text=raw, originals={"title": raw})


def _version(session, artist_name, title, kind, label=None, **kw):
    artist = session.query(Artist).filter_by(name=artist_name).one_or_none() or _artist(session, artist_name)
    song = Song(title=title, artist=artist, version_kind=kind, version_label=label, **kw)
    session.add(song)
    session.commit()
    return song


@pytest.mark.parametrize("artist, title, kind, label, raw, seconds", [
    # #864 "Die House (Electro Swing Remix)" - "Cuphead - Die House [Electro Swing Remix (ft. OR3O)]"
    ("The Musical Ghost", "Die House", "remix", "Electro Swing Remix",
     "Die House [Electro Swing Remix (ft. OR3O)]", 171),
    # #1087 "Kiedy byłem małym chłopcem (Miód W Uszach edit)"
    ("Polish Edits #15", "Kiedy byłem małym chłopcem", "edit", "Miód W Uszach edit",
     "Kiedy Byłem Małym Chłopcem (miód w uszach Edit)", 468),
    # #5941 "Volim te (Live)" - "svadbas - volim te live AV"
    ("Svadbas", "Volim te", "live", None, "volim te live AV", 253),
])
def test_the_stored_names_of_a_version_are_that_version_not_a_new_song(env, artist, title, kind, label, raw, seconds):
    # 2026-12-11: answered "correct" with the existing song's artist and title,
    # each was added again (#26980, #26982, #26990) without a question:
    # songs_for_entry() leaves versions out for a plain title
    session = env["session"]
    version = _version(session, artist, title, kind, label)

    added = ie.run_import_batch([_request_entry(artist, title, raw, duration_s=seconds,
                                                youtube_video_id="vid")])

    assert added == [] and session.query(Song).count() == 1
    assert version.youtube_video_id == "vid"
    assert env["questions"] == []  # the request's own title names the version


@pytest.mark.parametrize("use_existing", [True, False])
def test_a_plain_entry_of_a_title_only_a_version_has_is_asked_about(env, use_existing):
    # Nothing says it's the remix ("Die House" from a file): asked, never added unasked
    session = env["session"]
    version = _version(session, "The Musical Ghost", "Die House", "remix", "Electro Swing Remix")
    env["answers"].append(use_existing)

    added = ie.run_import_batch([_request_entry("The Musical Ghost", "Die House", "Die House")])

    assert env["questions"] == ["Do you wish to use the song already in the database?"]
    assert (added == []) is use_existing
    assert session.query(Song).count() == (1 if use_existing else 2)
    assert version.version_kind == "remix"


def test_a_plain_song_of_the_title_is_still_the_plain_entrys(env):
    session = env["session"]
    _artist(session, "Svadbas", "Volim te")
    _version(session, "Svadbas", "Volim te", "live")

    ie.run_import_batch([_request_entry("Svadbas", "Volim te", "volim te live AV", youtube_video_id="vid")])

    plain = session.query(Song).filter(Song.version_kind.is_(None)).one()
    assert plain.youtube_video_id == "vid" and env["questions"] == []


def test_a_version_question_names_the_version_and_isnt_the_same_title_for_a_rule(env, monkeypatch):
    session = env["session"]
    _version(session, "The Musical Ghost", "Die House", "remix", "Electro Swing Remix")
    asked = []
    monkeypatch.setattr(ie, "ask_yes_no", lambda question, **kw: asked.append(kw) or False)

    ie.run_import_batch([_request_entry("The Musical Ghost", "Die House", "Die House")])

    [kw] = asked
    assert "Die House (Electro Swing Remix)" in kw["about"]
    assert kw["facts"]["same_when_normalized"] is False


def test_a_request_answered_as_a_full_album_finds_the_full_album(env):
    # #910 "Feng Suave - Feng Suave EP" (full album), the request "EP", 1053 s
    # (shorter than a full album), answered with "full_album": true -> #26989
    session = env["session"]
    feng = _artist(session, "Feng Suave")
    album = Song(title="Feng Suave EP", artist=feng, kind=SONG_KIND_FULL_ALBUM)
    session.add(album)
    session.commit()
    entry = _request_entry("Feng Suave", "Feng Suave EP", "EP", duration_s=1053, youtube_video_id="O5XgrGiGZ3s")
    entry["full_album"] = True

    added = ie.run_import_batch([entry])

    assert added == [] and session.query(Song).count() == 1
    assert album.youtube_video_id == "O5XgrGiGZ3s"


def test_a_remix_added_before_its_original_or_under_a_joined_artist_gets_its_original(env, monkeypatch):
    # 2026-12-25: Diplo's "Revolution", Major Lazer's "Light It Up"
    session = env["session"]
    major = Artist(name="Major Lazer")
    light = Song(title="Light It Up", artist=major)
    twice = [Song(title="Lean On", artist=major), Song(title="Lean on", artist=major)]
    session.add_all([light, *twice])
    session.commit()

    def split(artists):
        joined = next(a for a in artists if a.name.startswith("Major Lazer"))
        for song in list(joined.songs):
            song.artist = major
        session.flush()
    monkeypatch.setattr(ie, "review_artist_splits", split)
    env["answers"].append(False)  # the plain "Revolution" isn't its remix
    ie.run_import_batch([_entry("Diplo", "Revolution (Sean&Bobo Remix)"),
                         _entry("Diplo", "Revolution"),
                         _entry("Major Lazer feat. Nyla", "Light It Up (Remix)"),
                         _entry("Major Lazer feat. Nyla", "Lean On (Dillon Francis Remix)")])

    def version(title):
        return session.query(Song).filter(Song.version_kind == "remix", Song.title == title).one()
    revolution = session.query(Song).filter_by(title="Revolution", version_kind=None).one()
    assert version("Revolution").version_of == revolution.id
    assert (version("Light It Up").version_of, version("Light It Up").version_label) == (light.id, None)
    assert version("Lean On").version_of is None  # two could be it


def test_a_joined_credit_that_is_a_synonym_of_one_of_its_artists_is_a_new_artist_to_split(env):
    # "Fisz & Emade & Tworzywo Sztuczne" was stored as Fisz's alone (2026-12-26)
    session = env["session"]
    _artist(session, "Fisz", "Polepiony", synonyms="Fisz Emade Tworzywo Sztuczne")
    _artist(session, "Emade")
    _artist(session, "Tworzywo Sztuczne")
    credit = "Fisz & Emade & Tworzywo Sztuczne"

    result = ie.run_import_batch([_entry(credit, "Polepiony"), _entry(credit, "Wiosna 86"), _entry(credit, "30 cm")])

    assert {(s.artist.name, s.title) for s in result} == {(credit, "Wiosna 86"), (credit, "30 cm")}  # one new artist
    assert [[a.name for a in offer] for offer in env["split_offers"]] == [[credit]]


@pytest.mark.parametrize("name, synonym, others, credit", [
    ("Nick Cave", "Nick Cave and the Bad Seeds", ["The Bad Seeds"], "Nick Cave & The Bad Seeds"),  # his band
    ("Fisz", "Fisz Emade", [], "Fisz & Emade"),                                     # a part unknown here
    ("Sofa", "Kasia & Tomek", ["Kasia", "Tomek"], "Kasia & Tomek"),                 # a duo's other name
])
def test_a_joined_synonym_that_may_be_one_artists_name_is_that_artist(env, name, synonym, others, credit):
    _artist(env["session"], name, synonyms=synonym)
    for other in others:
        _artist(env["session"], other)
    [song] = ie.run_import_batch([_entry(credit, "Nowa piosenka")])
    assert song.artist.name == name


# ==================== another recording of the very title ====================

def test_a_full_album_is_never_its_title_track(env):
    # King Diamond's "Voodoo", 62 min, was taken for the song "Voodoo" (2026-12-30)
    session = env["session"]
    _artist(session, "King Diamond", "Voodoo")

    [album] = ie.run_import_batch([_entry("King Diamond", "Voodoo", full_album=True, duration_s=3720)])

    assert (album.title, album.kind) == ("Voodoo", SONG_KIND_FULL_ALBUM)
    assert session.query(Song).count() == 2 and env["questions"] == []


def _stored_with_length(session, seconds):
    from utils.database.datatables import YoutubeVideoDuration
    jawala = _artist(session, "Äl Jawala")
    song = Song(title="Wake Up", artist=jawala, youtube_video_id="old00000000")
    session.add_all([song, YoutubeVideoDuration(video_id="old00000000", duration_s=seconds)])
    session.commit()
    return song


@pytest.mark.parametrize("use_it, songs", [(True, 1), (False, 2)])
def test_a_recording_of_a_far_length_is_asked_about(env, monkeypatch, use_it, songs):
    # #2037 "Wake Up" (185 s) silently got the video of the 2022 one, 334 s (2026-12-30)
    session = env["session"]
    song = _stored_with_length(session, 185)
    asked = {}
    monkeypatch.setattr(ie, "ask_yes_no", lambda question, **kw: asked.update(kw) or use_it)

    added = ie.run_import_batch([_entry("Äl Jawala", "Wake Up", duration_s=334, youtube_video_id="jtCs34_4PtY")])

    assert asked["facts"]["maybe_another_recording"] and "it lasts 185 s, this one 334 s" in asked["about"]
    assert session.query(Song).count() == songs and len(added) == songs - 1
    assert song.youtube_video_id == "old00000000"


def test_a_recording_of_a_near_length_is_the_song_unasked(env):
    session = env["session"]
    _stored_with_length(session, 185)

    assert ie.run_import_batch([_entry("Äl Jawala", "Wake Up", duration_s=240)]) == []
    assert env["questions"] == []


def test_unattended_another_recording_is_kept_apart_whatever_the_rule(env, monkeypatch):
    from utils.common import automation_settings
    from utils.ui import prompts
    session = env["session"]
    _stored_with_length(session, 185)
    monkeypatch.setattr(ie, "ask_yes_no", prompts.ask_yes_no)
    monkeypatch.setattr(prompts, "rule_on", lambda rule: True)
    monkeypatch.setattr(automation_settings, "user_rules", lambda: [
        {"name": "same", "question": "import_existing_song", "on": True,
         "conditions": [{"fact": "same_when_normalized", "op": "is", "value": True}]}])

    with prompts.unattended():
        assert len(ie.run_import_batch([_entry("Äl Jawala", "Wake Up", duration_s=334)])) == 1


def test_a_song_typed_to_be_added_asks_before_giving_one_a_second_video(env):
    # Black Kids: the album version's video was tied to the EP's recording, 7 s apart (2026-12-31)
    session = env["session"]
    _stored_with_length(session, 185)
    entry = _request_entry("Äl Jawala", "Wake Up", "Wake Up", youtube_video_id="new00000000")
    entry.typed = True
    env["answers"][:] = [False]

    assert len(ie.run_import_batch([entry])) == 1


def test_names_a_letter_apart_are_alike_only_when_long_and_with_the_same_number():
    assert ie._one_letter_apart("Obongjayar", "Obogjayar")
    assert not ie._one_letter_apart("Geezer", "Weezer")
    assert not ie._one_letter_apart("Tekken 2 OST", "Tekken 5 OST")
    assert not ie._one_letter_apart("Björk Band", "Bjork Band")  # one name already


def test_an_entry_naming_its_artist_is_never_given_another_of_that_name(env):
    # The American "Scandal" went to the Japanese "SCANDAL", unasked (2026-12-30)
    session = env["session"]
    japanese = _artist(session, "SCANDAL", "Shunkan Sentimental")
    entries = [SongEntry(_entry("Scandal", title)) for title in ("The Warrior", "Goodbye to You")]
    for entry in entries:
        entry.artist_id = ie.NEW_ARTIST

    added = ie.run_import_batch(entries)

    assert len({song.artist_id for song in added}) == 1 and added[0].artist is not japanese
    known = SongEntry(_entry("Scandal", "Hands Tied"))
    known.artist_id = added[0].artist_id
    [third] = ie.run_import_batch([known])
    assert third.artist is added[0].artist and env["questions"] == []
