"""Crediting songs to another artist row instead of renaming the shared one
(utils/database/artist_reassignment.py) and the questions around it
(utils/ui/artist_change.py), with mocked prompts. In-memory SQLite with the
album listener on."""

import questionary
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

repo_root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "src"))

from utils.database.albums import register_album_sync
from utils.database.datatables import Album, Artist, Base, Song
from utils.database import artist_reassignment as ar
from utils.database import database_management
from utils.database.song_artists import add_additional_artist, additional_artist_role, song_artist_label
from utils.ui import artist_change as ac


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    register_album_sync(factory)
    s = factory()
    yield s
    s.close()


def _artist(session, name, **kw):
    artist = Artist(name=name, **kw)
    session.add(artist)
    session.flush()
    return artist


def _song(session, title, artist, **kw):
    song = Song(title=title, artist=artist, **kw)
    session.add(song)
    session.flush()
    return song


def _names(session):
    return sorted(a.name for a in session.query(Artist))


# ---- "Artists / Title" titles --------------------------------------------------

def test_split_title_artists_takes_the_songs_own_artists_out_of_the_title(session):
    yugo, mal = _artist(session, "Yugopolis"), _artist(session, "Maciej Maleńczuk")
    hey, lao, various = _artist(session, "Hey"), _artist(session, "Lao Che"), _artist(session, "Various Artists")
    orkiestra = _artist(session, "Męskie Granie Orkiestra 2022")
    twin = _artist(session, "Twin Shadow")
    gdzie = _song(session, "Yugopolis & Malenczuk / Gdzie sa przyjaciele moi?", yugo)
    add_additional_artist(gdzie, mal, "main")
    cud = _song(session, "HEY / CUD", hey)
    zycie = _song(session, "Lao Che / Życie jest jak tramwaj", various)
    pani = _song(session, "Orkiestra / Pani W Obuwniczym", orkiestra)  # a word of the name, not the surname
    two_titles = _song(session, "Old Love / New Love", twin)
    stranger = _song(session, "Hey & Nobody Known / Song", hey)          # an artist not in the database
    session.flush()

    # "Malenczuk" is the surname of an artist the song already credits
    assert ar.split_title_artists(session, gdzie) == []
    assert (gdzie.title, song_artist_label(gdzie)) == ("Gdzie sa przyjaciele moi?", "Yugopolis x Maciej Maleńczuk")
    assert ar.split_title_artists(session, cud) == [] and cud.title == "CUD"
    # A compilation's song: the name becomes its artist
    assert ar.split_title_artists(session, zycie) == [lao]
    assert (zycie.title, zycie.artist) == ("Życie jest jak tramwaj", lao)
    for song, title in ((pani, "Orkiestra / Pani W Obuwniczym"), (two_titles, "Old Love / New Love"),
                        (stranger, "Hey & Nobody Known / Song")):
        assert ar.split_title_artists(session, song) is None and song.title == title


def test_split_title_artists_credits_an_existing_artist_named_there(session):
    yugo, mal = _artist(session, "Yugopolis"), _artist(session, "MALEŃCZUK")
    song = _song(session, "Yugopolis & Malenczuk / Gdzie sa przyjaciele moi?", yugo)

    assert ar.split_title_artists(session, song) == [mal]
    assert (song.title, additional_artist_role(song, mal)) == ("Gdzie sa przyjaciele moi?", "main")


# ---- artist_reassignment ------------------------------------------------------

def test_set_primary_artist_moves_only_that_song(session):
    sting, typo = _artist(session, "Sting"), _artist(session, "Stingg")
    fields = _song(session, "Fields of Gold", typo)
    rose = _song(session, "Desert Rose", typo)

    ar.set_primary_artist(session, fields, sting)

    assert fields.artist is sting and rose.artist is typo
    assert typo.name == "Stingg"  # the row isn't renamed
    assert not ar.is_unused(session, typo)


def test_set_primary_artist_refuses_the_same_artist(session):
    sting = _artist(session, "Sting")
    song = _song(session, "Fields of Gold", sting)
    with pytest.raises(ValueError):
        ar.set_primary_artist(session, song, sting)


def test_new_primary_artist_loses_its_additional_link_old_one_kept_as_asked(session):
    police, sting = _artist(session, "Police"), _artist(session, "Sting")
    song = _song(session, "Roxanne", police)
    add_additional_artist(song, sting, "feat")
    session.flush()

    ar.set_primary_artist(session, song, sting, keep_old_as="main")

    assert song_artist_label(song) == "Sting x Police"
    assert additional_artist_role(song, sting) is None


def test_old_primary_artist_dropped_when_not_kept(session):
    police, sting = _artist(session, "Police"), _artist(session, "Sting")
    song = _song(session, "Roxanne", police)
    add_additional_artist(song, sting, "feat")
    session.flush()

    ar.set_primary_artist(session, song, sting)

    assert song_artist_label(song) == "Sting"
    assert ar.is_unused(session, police)


def test_album_title_shared_by_two_artists_gets_a_row_once_one_is_left(session):
    sting, typo = _artist(session, "Sting"), _artist(session, "Stingg")
    # One flush: added one by one, the first would get the album alone
    moved = Song(title="Fields of Gold", artist=typo, album="Ten Summoner's Tales")
    stayed = Song(title="Shape of My Heart", artist=sting, album="Ten Summoner's Tales")
    session.add_all([moved, stayed])
    session.flush()
    assert moved.album_id is None and stayed.album_id is None  # left for the review

    ar.set_primary_artist(session, moved, sting)

    assert moved.album_id is not None and moved.album_id == stayed.album_id
    assert session.get(Album, moved.album_id).artist is sting


def test_remove_unused_artist_hands_albums_over_and_keeps_names_on_request(session):
    sting, typo = _artist(session, "Sting"), _artist(session, "Stingg", name_latin=None)
    song = _song(session, "Fields of Gold", typo, album="Ten Summoner's Tales")
    album_id = song.album_id
    empty = Album(title="Leftover", artist=typo)
    session.add(empty)
    session.flush()
    ar.set_primary_artist(session, song, sting)
    with pytest.raises(ValueError):
        ar.remove_unused_artist(session, sting, typo, keep_names=False)

    ar.remove_unused_artist(session, typo, sting, keep_names=True)

    assert _names(session) == ["Sting"]
    assert sting.synonyms == "Stingg"
    assert empty.artist is sting
    assert song.album_id == album_id


def test_remove_unused_artist_without_names(session):
    sting, typo = _artist(session, "Sting"), _artist(session, "Stingg")
    ar.remove_unused_artist(session, typo, sting, keep_names=False)
    assert _names(session) == ["Sting"] and sting.synonyms is None


def test_swap_names_of_artist_renames_the_row_and_swaps_latin_forms(session):
    artist = _artist(session, "Кукушка", name_latin="Kukushka")
    song = _song(session, "Кино", artist, title_latin="Kino")

    ar.swap_names_of_artist(song)

    assert (artist.name, artist.name_latin) == ("Кино", "Kino")
    assert (song.title, song.title_latin) == ("Кукушка", "Kukushka")


def test_move_swapped_song_to_a_new_artist_leaves_the_other_songs(session):
    zvezda = _artist(session, "Zvezda", name_latin=None)
    swapped = _song(session, "Кино", zvezda, title_latin="Kino")
    other = _song(session, "Another", zvezda)

    artist, removed = ar.move_swapped_song(session, swapped)

    assert removed is None
    assert (artist.name, artist.name_latin) == ("Кино", "Kino")
    assert swapped.artist is artist and swapped.title == "Zvezda"
    assert other.artist is zvezda and zvezda.name == "Zvezda"


def test_move_swapped_song_to_an_existing_artist_deletes_the_emptied_one(session):
    styx = _artist(session, "Styx")
    _song(session, "Come Sail Away", styx)
    renegade = _artist(session, "Renegade")
    swapped = _song(session, "Styx", renegade)

    artist, removed = ar.move_swapped_song(session, swapped, styx)

    assert artist is styx and removed is renegade
    assert swapped.title == "Renegade"
    assert _names(session) == ["Styx"]


def test_artists_named_matches_name_or_latin_form_normalized(session):
    kino = _artist(session, "Кино", name_latin="Kino")
    other = _artist(session, "KINO!")
    _artist(session, "Kino Band")

    assert ar.artists_named(session, "kino") == [kino, other]
    assert ar.artists_named(session, "kino", exclude=kino) == [other]
    assert ar.artists_named(session, "  ") == []


# ---- artist_change (mocked prompts) -------------------------------------------

class _Answer:
    def __init__(self, value):
        self.value = value

    def ask(self):
        return self.value


@pytest.fixture
def ui(session, monkeypatch):
    """Answers to select() are matched by the start of the choice label;
    confirm() always says yes; input() pops `inputs`."""
    answers, inputs, asked = [], [], []

    def select(message, choices):
        want = answers.pop(0)
        pick = next(c for c in choices if c.startswith(want))
        asked.append((message, pick))
        return _Answer(pick)

    def confirm(message, **kwargs):
        asked.append((message, True))
        return _Answer(True)

    monkeypatch.setattr(ac.questionary, "select", select)
    monkeypatch.setattr(ac.questionary, "confirm", confirm)
    monkeypatch.setattr("builtins.input", lambda prompt="": inputs.pop(0))
    monkeypatch.setattr(ac, "require_global_database_sessions", lambda: (session, None))
    monkeypatch.setattr(database_management, "get_global_database_sessions", lambda: (session, None))
    monkeypatch.setattr(database_management, "require_global_database_sessions", lambda: (session, None))
    monkeypatch.setattr(ac, "submit_global_database_session", session.commit)
    monkeypatch.setattr(ac, "display_songs", lambda songs: None)
    monkeypatch.setattr(ac, "pick_from_db_objects", lambda objects, **kw: objects[0])

    def find_artists(category, name):
        return ar.artists_named(session, name)

    monkeypatch.setattr(ac, "get_artists_from_db_session", find_artists)
    return answers, inputs, asked


def test_change_artist_of_several_songs_and_merge_the_emptied_one(session, ui):
    answers, inputs, _ = ui
    sting, typo = _artist(session, "Sting"), _artist(session, "Stingg")
    songs = [_song(session, "Fields of Gold", typo), _song(session, "Desert Rose", typo)]
    inputs.append("Sting")
    answers.append("Merge")

    ac.change_songs_artist(songs)

    assert all(s.artist is sting for s in songs)
    assert _names(session) == ["Sting"] and sting.synonyms == "Stingg"


def test_change_artist_keeps_the_emptied_artist_when_asked(session, ui):
    answers, inputs, _ = ui
    sting, typo = _artist(session, "Sting"), _artist(session, "Stingg")
    song = _song(session, "Fields of Gold", typo)
    inputs.append("Sting")
    answers.append("Keep")

    ac.change_songs_artist([song])

    assert song.artist is sting and _names(session) == ["Sting", "Stingg"]


def test_change_artist_asks_about_the_old_one_when_the_new_one_is_credited(session, ui):
    answers, inputs, asked = ui
    police, sting = _artist(session, "Police"), _artist(session, "Sting")
    song = _song(session, "Roxanne", police)
    add_additional_artist(song, sting, "feat")
    session.flush()
    inputs.append("Sting")
    answers.append('"Police" stays as a guest')

    ac.change_songs_artist([song])

    assert song_artist_label(song) == "Sting feat. Police"
    assert len(asked) == 1  # Police still has the song: no clean-up question


def test_change_artist_skipping_the_song_changes_nothing(session, ui):
    answers, inputs, _ = ui
    police, sting = _artist(session, "Police"), _artist(session, "Sting")
    song = _song(session, "Roxanne", police)
    add_additional_artist(song, sting, "feat")
    session.flush()
    inputs.append("Sting")
    answers.append("Skip")

    ac.change_songs_artist([song])

    assert song_artist_label(song) == "Police feat. Sting"


def test_change_artist_to_a_new_artist(session, ui):
    answers, inputs, _ = ui
    typo = _artist(session, "Stingg")
    _artist(session, "Police")
    song = _song(session, "Fields of Gold", typo)
    _song(session, "Desert Rose", typo)
    inputs.append("Sting")

    ac.change_songs_artist([song])

    assert song.artist.name == "Sting" and song.artist is not typo
    assert _names(session) == ["Police", "Sting", "Stingg"]


def test_swap_single_song_artist_renames_it(session, ui):
    artist = _artist(session, "Bad Romance")
    song = _song(session, "Lady Gaga", artist)

    ac.swap_titles_and_artist_names([song])

    assert artist.name == "Lady Gaga" and song.title == "Bad Romance"


def test_swap_single_song_artist_offers_an_existing_artist_named_like_the_title(session, ui):
    answers, _, _ = ui
    styx = _artist(session, "Styx")
    renegade = _artist(session, "Renegade")
    song = _song(session, "Styx", renegade)
    answers.append("Credit it to the existing")

    ac.swap_titles_and_artist_names([song])

    assert song.artist is styx and song.title == "Renegade"
    assert _names(session) == ["Styx"]


def test_swap_with_other_songs_can_move_only_this_song(session, ui):
    answers, _, _ = ui
    zvezda = _artist(session, "Zvezda")
    swapped = _song(session, "Kino", zvezda)
    other = _song(session, "Another", zvezda)
    answers.append("Move only this song")

    ac.swap_titles_and_artist_names([swapped])

    assert swapped.artist.name == "Kino" and swapped.title == "Zvezda"
    assert other.artist is zvezda and zvezda.name == "Zvezda"


def test_swap_with_other_songs_renames_for_all_once_per_artist(session, ui):
    answers, _, _ = ui
    artist = _artist(session, "Title A")
    first = _song(session, "Band", artist)
    second = _song(session, "Band2", artist)
    answers.append("Rename")

    ac.swap_titles_and_artist_names([first, second])

    assert artist.name == "Band"
    assert first.title == "Title A"
    assert second.title == "Band2"  # skipped: its artist was already renamed


def test_swap_skipped_changes_nothing(session, ui):
    answers, _, _ = ui
    artist = _artist(session, "Title A")
    first = _song(session, "Band", artist)
    _song(session, "Band2", artist)
    answers.append("Skip")

    ac.swap_titles_and_artist_names([first])

    assert artist.name == "Title A" and first.title == "Band"


def test_rename_artist_onto_an_existing_name_offers_a_merge(session, ui):
    answers, _, _ = ui
    sting, typo = _artist(session, "Sting"), _artist(session, "Stingg")
    song = _song(session, "Fields of Gold", typo)
    answers.append("Merge")

    assert ac.rename_artist(typo, "sting") is True

    session.expire_all()
    assert _names(session) == ["Sting"] and song.artist_id == sting.id


def test_rename_artist_without_a_twin_or_when_renaming_anyway(session, ui):
    answers, _, _ = ui
    _artist(session, "Sting")
    typo = _artist(session, "Stingg")

    assert ac.rename_artist(typo, "Gordon Sumner") is False
    answers.append("Rename anyway")
    assert ac.rename_artist(typo, "Sting") is False
    answers.append("Cancel")
    assert ac.rename_artist(typo, "Sting") is True
    assert _names(session) == ["Sting", "Stingg"]


# ---- Clean names: songs of an unknown artist -----------------------------------

def _resolve_unknown(session, monkeypatch):
    import importlib
    clean_names = importlib.import_module("menu.main_menu.enter_database.manage_database.clean_names")
    monkeypatch.setattr(clean_names, "require_global_database_sessions", lambda: (session, None))
    clean_names.resolve_unknown_artist(session.query(Song).order_by(Song.id).all())
    session.flush()


def test_unknown_artist_songs_are_credited_without_renaming_the_shared_row(session, monkeypatch):
    unknown, queen = _artist(session, "Unknown Artist"), _artist(session, "Queen")
    rhapsody = _song(session, "Queen - Bohemian Rhapsody", unknown)
    waterloo = _song(session, "ABBA - Waterloo", unknown)
    untitled = _song(session, "Untitled", unknown)

    _resolve_unknown(session, monkeypatch)

    assert unknown.name == "Unknown Artist"
    assert (rhapsody.artist, rhapsody.title) == (queen, "Bohemian Rhapsody")
    assert (waterloo.artist.name, waterloo.title) == ("ABBA", "Waterloo")
    assert untitled.artist is unknown
    assert _names(session) == ["ABBA", "Queen", "Unknown Artist"]


def test_only_a_whole_unknown_name_counts(session, monkeypatch):
    band = _artist(session, "Unknown Mortal Orchestra")
    song = _song(session, "Multi-Love - Live", band)

    _resolve_unknown(session, monkeypatch)

    assert (song.artist, song.title) == (band, "Multi-Love - Live")
    assert ar.is_unknown_artist(Artist(name=" unknown ")) and ar.is_unknown_artist(Artist(name=""))


def test_editing_an_artist_field_from_a_song_is_refused(session):
    artist = _artist(session, "Unknown Artist")
    song = _song(session, "Queen - Bohemian Rhapsody", artist)

    with pytest.raises(ValueError):
        database_management.edit_db_entry(song, "artist name", "queen")
    assert artist.name == "Unknown Artist"


# ---- deleting an artist that still has songs ------------------------------------

def test_an_artist_with_songs_is_not_deleted_and_other_changes_survive(session, monkeypatch, capsys):
    import menu.artist_actions as artist_actions

    monkeypatch.setattr(database_management, "get_global_database_sessions", lambda: (session, None))
    monkeypatch.setattr(database_management, "require_global_database_sessions", lambda: (session, None))
    monkeypatch.setattr(artist_actions, "ask_yes_no", lambda question: True)
    monkeypatch.setattr(artist_actions, "display_artists", lambda artists: None)
    monkeypatch.setattr(artist_actions, "submit_global_database_session", session.commit)
    queen, empty = _artist(session, "Queen"), _artist(session, "Nobody")
    song = _song(session, "Bohemian Rhapsody", queen)
    session.commit()
    song.year = 1975  # an unsaved change made before

    artist_actions.remove_artists([queen, empty])

    out = capsys.readouterr().out
    assert "Not deleted: 'Queen' still has 1 song(s)" in out and "Deleted 1 artist(s)." in out
    session.expire_all()
    assert _names(session) == ["Queen"]
    assert session.query(Song).one().year == 1975


def test_delete_db_entry_refuses_an_artist_credited_as_an_additional_artist(session, monkeypatch):
    monkeypatch.setattr(database_management, "get_global_database_sessions", lambda: (session, None))
    monkeypatch.setattr(database_management, "require_global_database_sessions", lambda: (session, None))
    queen, bowie = _artist(session, "Queen"), _artist(session, "David Bowie")
    song = _song(session, "Under Pressure", queen)
    add_additional_artist(song, bowie, "main")
    session.flush()

    with pytest.raises(database_management.ArtistHasSongsError):
        database_management.delete_db_entry(bowie)
    database_management.delete_db_entry(song)
    database_management.delete_db_entry(bowie)
    session.commit()
    assert _names(session) == ["Queen"]


# ---- renames by Spell check / Clean names onto an existing name (UI-13) -------

def _clean_names_module(monkeypatch, session):
    import importlib
    import menu.main_menu  # noqa: F401  (import order, see AGENTS.md)
    # the package's clean_names() function shadows the submodule
    return importlib.import_module("menu.main_menu.enter_database.manage_database.clean_names")


def test_clean_names_holds_a_rename_onto_another_artists_name(session, ui, monkeypatch):
    from utils.database import name_cleanup
    answers, _, _ = ui
    cn = _clean_names_module(monkeypatch, session)
    sting, spaced = _artist(session, "Sting"), _artist(session, " Sting")
    song = _song(session, "Fields of Gold", spaced)
    held = {}

    name_cleanup.apply_step([song], "whitespace", held)

    assert spaced.name == " Sting"  # not two artists called "Sting"
    assert held == {spaced.id: (spaced, "Sting")}
    answers.append("Merge")
    ac.review_held_artist_renames(held)
    session.expire_all()
    assert _names(session) == ["Sting"] and song.artist_id == sting.id


def test_clean_names_renames_when_no_other_artist_has_the_name(session, ui, monkeypatch):
    from utils.database import name_cleanup
    cn = _clean_names_module(monkeypatch, session)
    spaced = _artist(session, " Sting")
    song = _song(session, "Fields of Gold", spaced)
    held = {}

    name_cleanup.apply_step([song], "whitespace", held)

    assert spaced.name == "Sting" and held == {}


def test_lookalike_letters_fix_onto_another_artists_name_is_held(session, ui, monkeypatch):
    cn = _clean_names_module(monkeypatch, session)
    _artist(session, "Björk")
    mixed = _artist(session, "Вjörk")  # Cyrillic В
    song = _song(session, "Army of Me", mixed)
    monkeypatch.setattr(questionary, "checkbox", lambda *a, **kw: _Answer([0]))
    held = {}

    cn.review_step([song], "lookalike_letters", held)

    assert mixed.name == "Вjörk"
    assert held[mixed.id][1] == "Björk"


def test_producer_credits_are_offered_in_one_list_and_only_the_ticked_go(session, ui, monkeypatch):
    cn = _clean_names_module(monkeypatch, session)
    taco = _artist(session, "Taco Hemingway")
    nostalgia = _song(session, "Nostalgia (prod. Rumak)", taco)
    tango = _song(session, "POLSKIE TANGO (prod. Lanek)", taco)
    plain = _song(session, "Bruttosozialprodukt", taco)
    shown = []

    def checkbox(question, choices, **kw):
        shown.extend(c.title for c in choices)
        return _Answer([0])

    monkeypatch.setattr(questionary, "checkbox", checkbox)
    cn.review_step([nostalgia, tango, plain], "producer_credit", {})

    assert len(shown) == 2
    assert (nostalgia.title, tango.title, plain.title) == ("Nostalgia", "POLSKIE TANGO (prod. Lanek)",
                                                          "Bruttosozialprodukt")


def test_spell_check_never_auto_renames_onto_an_existing_artist(session, ui, monkeypatch):
    answers, _, _ = ui
    import menu.main_menu  # noqa: F401
    import importlib
    md = importlib.import_module("menu.main_menu.enter_database.manage_database")
    sting, caps = _artist(session, "Sting"), _artist(session, "STING")
    song = _song(session, "Fields of Gold", caps)
    monkeypatch.setattr(md, "get_songs_from_db_session", lambda *a: [song])
    monkeypatch.setattr(md, "done_ids", lambda step: set())
    monkeypatch.setattr(md, "mark_done", lambda *a: None)
    monkeypatch.setattr(md, "_find_local_spellcheck_match", lambda s: None)
    monkeypatch.setattr(md, "is_full_album", lambda s: False)
    monkeypatch.setattr(md, "submit_global_database_session", session.flush)
    monkeypatch.setattr(md, "check_spelling", lambda a, t: {"corrected_artist": "Sting", "corrected_title": t})
    monkeypatch.setattr(md, "ask_yes_no", lambda q, **k: True)
    monkeypatch.setattr(md, "_MENU_SPELLCHECK_CACHE", {})
    answers.append("Merge")

    md.check_spelling_menu()

    session.expire_all()
    assert _names(session) == ["Sting"] and song.artist_id == sting.id


@pytest.mark.parametrize("rule_on", [True, False])
def test_spell_check_unattended_renames_by_its_rule_and_leaves_the_rest_unchecked(session, monkeypatch, rule_on):
    import menu.main_menu  # noqa: F401
    import importlib
    from utils.common import automation_settings
    from utils.ui import prompts
    md = importlib.import_module("menu.main_menu.enter_database.manage_database")
    song = _song(session, "Feilds of Gold", _artist(session, "Stingg"))
    tagged = []
    monkeypatch.setattr(md, "get_songs_from_db_session", lambda *a: [song])
    monkeypatch.setattr(md, "done_ids", lambda step: set())
    monkeypatch.setattr(md, "mark_done", lambda step, ids: tagged.extend(ids))
    monkeypatch.setattr(md, "_find_local_spellcheck_match", lambda s: None)
    monkeypatch.setattr(md, "is_full_album", lambda s: False)
    monkeypatch.setattr(md, "submit_global_database_session", session.flush)
    monkeypatch.setattr(md, "check_spelling", lambda a, t: {"corrected_artist": "Sting", "corrected_title": "Fields of Gold"})
    monkeypatch.setattr(md, "_MENU_SPELLCHECK_CACHE", {})
    monkeypatch.setattr(prompts, "rule_on", lambda key: rule_on or key == "spell_check_title")
    from utils.database import database_sessions
    monkeypatch.setattr(database_sessions, "_GLOBAL_DATABASE_SESSION", (session, None))

    with prompts.unattended():
        md.check_spelling_menu()

    assert song.title == "Fields of Gold"
    assert song.artist.name == ("Sting" if rule_on else "Stingg")
    # Marked spell checked only once both corrections are answered
    assert tagged == ([song.id] if rule_on else [])


def test_songs_loaded_before_a_merge_follow_it(session, monkeypatch):
    """DB-12: the merge moves songs in raw SQL. A song loaded before it kept
    its old artist in the session, and changing it afterwards wrote the
    deleted artist's id back (or failed with StaleDataError)."""
    from utils.database import database_management
    monkeypatch.setattr(database_management, "get_global_database_sessions", lambda: (session, None))
    monkeypatch.setattr(database_management, "require_global_database_sessions", lambda: (session, None))
    keep, drop = Artist(name="Björk"), Artist(name="Bjork")
    song = Song(title="Army of Me", artist=drop)
    session.add_all([keep, drop, song])
    session.commit()
    keep_id, drop_id = keep.id, drop.id
    assert song.artist is drop  # loaded

    song.year = 1995  # pending, not flushed: must survive the merge
    database_management.merge_artists_in_db(drop, keep)

    assert song.artist is keep  # not the deleted row
    song.artist.origin = "Iceland"  # was an UPDATE of the deleted row: StaleDataError
    session.commit()

    session.expire_all()
    assert song.artist_id == keep_id and keep.origin == "Iceland"
    assert song.year == 1995
    assert session.get(Artist, drop_id) is None


# ==================== spell check proposals, 2026-12-02 ====================

@pytest.mark.parametrize("old, new, asked", [
    # Case only
    ("Piła tango", "Piła Tango", False), ("Pif-Paf", "Pif-paf", False),
    # Letters with diacritics / another alphabet, or punctuation lost
    ("Đurđevdan", "Durdevdan", False), ("Multikultūra", "Multikultura", False), ("Mesečina", "Mesecina", False),
    ("Sustok, traukinį", "Sustok traukiny", False), ("Hyc o podłogę!", "Hyc o podłogę", False),
    ("Девочка-пай", "ДЕВОЧКА ПАЙ", False), ("Кино", "Kino", False),
    # Words dropped or added, a bracket appended
    ("I Found U", "Found U", False), ("The Logical Song", "Logical Song", False),
    ("(I Just) Died In Your Arms", "I Died in Your Arms", False), ("VILLAIN", "Villain Da", False),
    ("Bang Bang (My Baby Shot Me Down)", "Bang Bang (My Baby Shot Me Down) (Nancy Sinatra)", False),
    ("Кино", "Кино (Группа крови)", False), ("Halo", "Halo (oxygenetiX remix)", False),
    # Another title
    ("Voras", "Horas", False), ("Kalėdų naktį tylią", "Ateisiu Naktį Tylią", False),
    # Right: accents / punctuation added to the same name, a close misspelling
    ("Alex C", "Alex C.", True), ("Eslabon Armado", "Eslabón Armado", True), ("Bavarija", "B'avarija", True),
    ("Stingg", "Sting", True), ("Feilds of Gold", "Fields of Gold", True),
    # The space after an initial dropped (2026-12-25) - between initials it may be right
    ("Johnny B. Goode", "Johnny B.Goode", False), ("J. R. R. Tolkien", "J.R.R.Tolkien", False),
    ("Mr. Brightside", "Mr.Brightside", False), ("Johnny B.Goode", "Johnny B. Goode", True),
    ("M. I. A.", "M.I.A.", True),
])
def test_spelling_change_worth_asking(old, new, asked, monkeypatch):
    from utils.common import text_utils
    monkeypatch.setattr(text_utils, "_dictionary_cache", frozenset({"fields", "of", "gold", "sting", "found"}))
    assert text_utils.spelling_change_worth_asking(old, new) is asked


# ==================== spell check proposals, 2026-12-03 ====================

@pytest.mark.parametrize("old, new, asked", [
    # A dictionary word into a non-word (AURORA); two non-words or two words still asked
    ("Starvation", "Starvartion", False), ("Feilds of Gold", "Fields of Gold", True), ("Stingg", "Sting", True),
    # The same words in another order
    ("Czekam i wiem (jeśli coś się dzieje)", "Czekam i wiem (jeśli coś dzieje się)", False),
    # Case with punctuation added
    ("WALCZ", "Walcz!", False), ("Walcz", "WALCZ!", False),
    # Still right
    ("Alex C", "Alex C.", True), ("Eslabon Armado", "Eslabón Armado", True), ("Bavarija", "B'avarija", True),
])
def test_spelling_change_worth_asking_2026_12_03(old, new, asked, monkeypatch):
    from utils.common import text_utils
    monkeypatch.setattr(text_utils, "_dictionary_cache",
                        frozenset({"starvation", "fields", "of", "gold", "sting", "alex", "c"}))
    assert text_utils.spelling_change_worth_asking(old, new) is asked


def test_without_a_word_list_a_word_into_a_non_word_is_still_asked(monkeypatch):
    from utils.common import text_utils
    monkeypatch.setattr(text_utils, "_dictionary_cache", frozenset())
    assert text_utils.spelling_change_worth_asking("Starvation", "Starvartion") is True


def test_dictionary_words_read_from_the_word_lists(tmp_path, monkeypatch):
    from config import constants
    from utils.common import text_utils
    words = tmp_path / "words"
    words.write_text("Starvation\naurora\n", encoding="utf-8")
    monkeypatch.setattr(constants, "SPELL_CHECK_WORD_LISTS", (str(tmp_path / "missing"), str(words)))
    monkeypatch.setattr(text_utils, "_dictionary_cache", None)
    assert text_utils._dictionary_words() == {"starvation", "aurora"}


@pytest.mark.parametrize("old, new, proposed", [
    # Only the real fix, the original punctuation kept (The Dumplings)
    ("Tam gdzie jest nudno ale gdzie będziemy szcześliwi", "Tam gdzie jest nudno, ale gdzie będziemy szczęśliwi",
     "Tam gdzie jest nudno ale gdzie będziemy szczęśliwi"),
    ("feilds of gold", "Fields of Gold", "Fields of gold"),
    # Nothing but punctuation / case: as MusicBrainz has it (the filter decides)
    ("Alex C", "Alex C.", "Alex C."), ("WALCZ", "Walcz!", "Walcz!"),
    # Words not paired one to one
    ("I Found U", "Found U", "Found U"),
])
def test_spelling_correction_to_propose(old, new, proposed):
    from utils.common.text_utils import spelling_change_worth_asking, spelling_correction_to_propose
    assert spelling_correction_to_propose(old, new) == proposed
    if old.startswith("Tam"):
        assert spelling_change_worth_asking(old, proposed)


def test_spell_check_doesnt_propose_a_case_only_change(session, monkeypatch):
    import menu.main_menu  # noqa: F401
    import importlib
    from utils.ui import prompts
    md = importlib.import_module("menu.main_menu.enter_database.manage_database")
    song = _song(session, "Pif-Paf", _artist(session, "Đurđevdan Band"))
    tagged = []
    monkeypatch.setattr(md, "get_songs_from_db_session", lambda *a: [song])
    monkeypatch.setattr(md, "done_ids", lambda step: set())
    monkeypatch.setattr(md, "mark_done", lambda step, ids: tagged.extend(ids))
    monkeypatch.setattr(md, "_find_local_spellcheck_match", lambda s: None)
    monkeypatch.setattr(md, "is_full_album", lambda s: False)
    monkeypatch.setattr(md, "submit_global_database_session", session.flush)
    monkeypatch.setattr(md, "check_spelling", lambda a, t: {"corrected_artist": "Durdevdan Band",
                                                            "corrected_title": "Pif-paf", "found": True})
    monkeypatch.setattr(md, "_MENU_SPELLCHECK_CACHE", {})
    from utils.database import database_sessions
    monkeypatch.setattr(database_sessions, "_GLOBAL_DATABASE_SESSION", (session, None))

    with prompts.scripted() as script:
        md.check_spelling_menu()

    assert script.log == []  # nothing asked
    assert (song.title, song.artist.name) == ("Pif-Paf", "Đurđevdan Band")
    assert tagged == [song.id]  # checked: nothing left to ask


def _unattended_spell_check(session, monkeypatch, md, song, corrected):
    """check_spelling_menu() for `song` as the timer runs it, every built-in
    rule on; returns (songs marked, questions left for later)."""
    from utils.ui import prompts
    from utils.database import database_sessions
    from utils.database import done_checks
    tagged, later = [], []
    monkeypatch.setattr(md, "get_songs_from_db_session", lambda *a: [song])
    monkeypatch.setattr(md, "done_ids", lambda step: set())
    monkeypatch.setattr(md, "mark_done", lambda step, ids: tagged.extend(ids))
    monkeypatch.setattr(md, "_find_local_spellcheck_match", lambda s: None)
    monkeypatch.setattr(md, "is_full_album", lambda s: False)
    monkeypatch.setattr(md, "submit_global_database_session", session.flush)
    monkeypatch.setattr(md, "check_spelling", lambda a, t: {"found": True, **corrected})
    monkeypatch.setattr(md, "_MENU_SPELLCHECK_CACHE", {})
    monkeypatch.setattr(prompts, "rule_on", lambda key: True)
    monkeypatch.setattr(done_checks, "ask_later", lambda questions: later.extend(questions))
    monkeypatch.setattr(database_sessions, "_GLOBAL_DATABASE_SESSION", (session, None))
    with prompts.unattended():
        md.check_spelling_menu()
    return tagged, later


def test_spell_check_never_lets_a_rule_rename_onto_another_artists_name(session, monkeypatch):
    # 2026-12-11..15: "Beck" -> "BECK" (the Japanese band) taken by a rule
    # every run, the merge skipped, the song never marked nor left for later
    import menu.main_menu  # noqa: F401
    import importlib
    md = importlib.import_module("menu.main_menu.enter_database.manage_database")
    beck = _artist(session, "Beck")
    _artist(session, "BECK")
    song = _song(session, "Loser", beck)

    tagged, later = _unattended_spell_check(session, monkeypatch, md, song,
                                            {"corrected_artist": "BECK", "corrected_title": "Loser"})

    assert song.artist is beck and beck.name == "Beck"
    assert tagged == []
    # Waits for the owner, with nothing a rule could take it by later
    assert [(q.saves, q.rule, q.facts) for q in later] == [("artist_name", None, None)]


def test_spell_check_doesnt_propose_what_clean_names_takes_back(session, monkeypatch):
    # Porcupine Tree, 2026-12-12..15: MusicBrainz's quotes added, Clean names
    # removed them, the spell check mark forgotten - every run again
    import menu.main_menu  # noqa: F401
    import importlib
    md = importlib.import_module("menu.main_menu.enter_database.manage_database")
    song = _song(session, "Light Mass Prayers", _artist(session, "Porcupine Tree"))

    tagged, later = _unattended_spell_check(session, monkeypatch, md, song, {
        "corrected_artist": "Porcupine Tree", "corrected_title": "\u201cLight Mass Prayers\u201d"})

    assert song.title == "Light Mass Prayers"
    assert tagged == [song.id] and later == []


def test_spell_check_proposes_only_the_real_fix_of_a_title(session, monkeypatch):
    # The Dumplings, 2026-12-03: the diacritic fix taken, MusicBrainz's added comma not
    import menu.main_menu  # noqa: F401
    import importlib
    from utils.ui import prompts
    md = importlib.import_module("menu.main_menu.enter_database.manage_database")
    song = _song(session, "Tam gdzie jest nudno ale gdzie będziemy szcześliwi", _artist(session, "The Dumplings"))
    monkeypatch.setattr(md, "get_songs_from_db_session", lambda *a: [song])
    monkeypatch.setattr(md, "done_ids", lambda step: set())
    monkeypatch.setattr(md, "mark_done", lambda step, ids: None)
    monkeypatch.setattr(md, "_find_local_spellcheck_match", lambda s: None)
    monkeypatch.setattr(md, "is_full_album", lambda s: False)
    monkeypatch.setattr(md, "submit_global_database_session", session.flush)
    monkeypatch.setattr(md, "check_spelling", lambda a, t: {
        "corrected_artist": a, "corrected_title": "Tam gdzie jest nudno, ale gdzie będziemy szczęśliwi"})
    monkeypatch.setattr(md, "_MENU_SPELLCHECK_CACHE", {})
    monkeypatch.setattr(prompts, "rule_on", lambda key: key == "spell_check_title")
    from utils.database import database_sessions
    monkeypatch.setattr(database_sessions, "_GLOBAL_DATABASE_SESSION", (session, None))

    with prompts.unattended():
        md.check_spelling_menu()

    assert song.title == "Tam gdzie jest nudno ale gdzie będziemy szczęśliwi"
