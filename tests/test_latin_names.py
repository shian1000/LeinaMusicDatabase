"""Latin forms of names in other alphabets (songs.title_latin,
artists.name_latin, albums.title_latin; utils/database/latin_names.py):
suggestions (utils/common/romanize.py), migration 0011, what's still
missing (and the Fill in menu when nothing is ticked, what chose each
suggestion's system, what the automation rule takes), search and matching
using them, merges keeping them, a "Singles"
album copying its song's form, and the YouTube retry with the Latin title.
In-memory SQLite with the album listener on, no mocking of SQL."""

import importlib
import sqlite3
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

repo_root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "src"))

from config.constants import SINGLES_ALBUM
from utils.common.romanize import suggest_latin
from utils.database import albums as al
from utils.database import database_getter as g
from utils.database import latin_names as ln
from utils.database import song_artists as sa
from utils.database.datatables import Album, Artist, Base, Song
from utils.discoveries import import_engine as ie
from utils.youtube import manage_youtube_playlists as m

# See test_resolve_duplicates.py for why this needs importlib
rd = importlib.import_module("menu.main_menu.enter_database.manage_database.resolve_duplicates")


@pytest.fixture
def session_factory():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    al.register_album_sync(factory)
    return factory


@pytest.fixture
def session(session_factory, monkeypatch):
    s = session_factory()
    monkeypatch.setattr(g, "require_global_database_sessions", lambda: (s, None))
    monkeypatch.setattr(ie, "open_and_set_global_database_sessions", lambda: (s, None))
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


# ---- suggestions ------------------------------------------------------------

@pytest.mark.parametrize("text, language, origin, expected", [
    # English-style Russian, as the owner spelled names before
    ("Кино", None, None, "Kino"),
    ("Группа крови", "rus", None, "Gruppa krovi"),
    ("Земфира", None, None, "Zemfira"),
    ("Алёна", None, None, "Alyona"),
    ("ЖУКИ", None, None, "ZHUKI"),
    ("Чайковский", None, None, "Chaykovsky"),
    ("Елена", None, None, "Yelena"),
    # Ukrainian national system: y- forms only at the start of a word, зг -> zgh
    ("Океан Ельзи", "ukr", None, "Okean Elzy"),
    ("Мене вже немає", None, None, "Mene vzhe nemaie"),
    ("Їжак Згода", None, None, "Yizhak Zghoda"),
    ("Зелені очі", None, None, "Zeleni ochi"),
    # Belarusian Lacinka: by the language field, its own letters or the origin
    ("Іголкі", "bel", None, "Ihołki"),
    ("Шэры камень", None, None, "Šery kamień"),
    ("Ціха", None, "Belarus - White Ruthenia - Minsk", "Cicha"),
    ("Ціха", None, None, "Tsikha"),  # і alone: Ukrainian unless the origin says otherwise
    # Russian words of a Belarusian band fall back to Russian for и
    ("Ляпис Трубецкой", "bel", None, "Lapis Trubieckoj"),
    ("Бумбокс", None, "Ukraine", "Bumboks"),
    ("Ђорђе Балашевић", "srp", None, "Đorđe Balašević"),
    ("Μπουζούκι", None, None, "Bouzouki"),
    ("ქართული", None, None, "Kartuli"),
    ("방탄소년단", None, None, "Bangtansonyeondan"),
    ("きゃりーぱみゅぱみゅ", None, None, "Kyaripamyupamyu"),
    ("ちょっと", None, None, "Chotto"),
    ("ファンタジー", None, None, "Fantasy"),  # cutlet spells a loanword as English does
    ("君の名は", None, None, "Kimi no na wa"),
    ("TK from 凛として時雨", None, None, "TK from rinto shite shigure"),
    ("費玉清", "zho", None, "Fei Yu Qing"),
    ("河图", None, None, "He Tu"),  # a simplified character Japanese doesn't write
    ("海闊天空", "yue", None, "Hoi Fut Tin Hung"),
    ("ペルソナ4 オリジナル・サウンドトラック", None, None, "Persona 4 original soundtrack"),
    ("Щурците", "bul", None, "Shturtsite"),
    # Arabic: mishkal's vowels, pausal forms, the article's sun letters
    ("حبيبي", "ara", None, "Habibi"),
    ("الشاب خالد", None, None, "Ash-shabb khalid"),
    ("Мен - тыва мен", "tyv", None, "Men - tyva men"),
    ("John Park(존박)", None, None, "John Park(Jonbak)"),
])
def test_suggests_a_readable_latin_form(text, language, origin, expected):
    assert suggest_latin(text, language, origin) == expected


@pytest.mark.parametrize("text, language", [("کوک", "fas"), ("Rock", None),
                                            ("Bôa", None), ("", None), (None, None)])
def test_no_suggestion_for_persian_or_latin_names(text, language):
    assert suggest_latin(text, language) is None


# ---- migration ----------------------------------------------------------------

def test_migration_adds_the_model_columns():
    conn = sqlite3.connect(":memory:")
    # Every migration up to the newest, which must leave the model's shape
    for path in sorted((repo_root / "migrations" / "music").glob("*.sql")):
        conn.executescript(path.read_text())

    for table, model in (("songs", Song), ("artists", Artist), ("albums", Album)):
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        assert columns == {c.name for c in model.__table__.columns}, table


# ---- storing and the synonym view ---------------------------------------------

def test_set_latin_form_trims_and_empties_to_null(session):
    artist = _artist(session, "Кино")
    assert ln.set_latin_form(artist, "  Kino ") is None
    assert artist.name_latin == "Kino"
    assert ln.set_latin_form(artist, "   ") == "Kino"
    assert artist.name_latin is None


def test_latin_form_is_the_first_synonym_for_matching(session):
    artist = _artist(session, "Бумбокс", synonyms="familyboombox, Bumboks", name_latin="Boombox")
    assert ln.artist_match_synonyms(artist) == "Boombox, familyboombox, Bumboks"
    artist.name_latin = "bumboks"  # already a synonym (normalized): not repeated
    assert ln.artist_match_synonyms(artist) == "familyboombox, Bumboks"
    assert ln.with_latin_synonym(None, "Kino") == "Kino"
    assert ln.with_latin_synonym("a, b", None) == "a, b"


def test_credits_carry_the_latin_form_as_a_synonym(session):
    kino, guest = _artist(session, "Кино", name_latin="Kino"), _artist(session, "Guest")
    song = _song(session, "Звезда", kino)
    sa.add_additional_artist(song, guest, "feat")
    session.flush()
    assert sa.song_artist_credits(song)["main"][0] == ["Кино", "Kino"]


# ---- what's still missing -------------------------------------------------------

def test_missing_latin_forms_lists_non_latin_names_without_a_form(session):
    kino = _artist(session, "Кино")
    done = _artist(session, "Земфира", name_latin="Zemfira")
    _artist(session, "Vulfpeck")
    _song(session, "Группа крови", kino, album="Группа крови", language="rus")
    _song(session, "Хочу перемен", kino, album=SINGLES_ALBUM)  # its single album copies the song's form
    _song(session, "Искала", done, title_latin="Iskala", album="14 недель тишины")
    _song(session, "کوک", done)
    session.flush()

    found = ln.missing_latin_forms(session)

    assert [(c.kind, c.name, c.suggestion) for c in found] == [
        (ln.ARTIST, "Кино", "Kino"),
        (ln.ALBUM, "14 недель тишины", "14 nedel tishiny"),  # by artist: Земфира before Кино
        (ln.ALBUM, "Группа крови", "Gruppa krovi"),
        (ln.SONG, "کوک", None),
        (ln.SONG, "Группа крови", "Gruppa krovi"),
        (ln.SONG, "Хочу перемен", "Khochu peremen"),
    ]
    assert [c.name for c in ln.missing_latin_forms(session, (ln.ARTIST,))] == ["Кино"]


# ---- search ---------------------------------------------------------------------

def test_search_finds_an_artist_and_its_songs_by_the_latin_form(session):
    kino = _artist(session, "Кино", name_latin="Kino")
    _artist(session, "Kinoteka")
    _song(session, "Звезда по имени Солнце", kino)
    session.commit()

    assert {a.name for a in g.get_artists_from_db_session("artist name", "Kino")} == {"Кино", "Kinoteka"}
    assert [s.title for s in g.get_songs_from_db_session("artist name", "kino")] == ["Звезда по имени Солнце"]
    assert [s.title for s in g.get_songs_from_db_session("name", "Kino")] == ["Звезда по имени Солнце"]


def test_search_finds_songs_by_latin_title_and_album(session):
    kino = _artist(session, "Кино")
    song = _song(session, "Группа крови", kino, title_latin="Gruppa krovi", album="Группа крови")
    song.album_entry.title_latin = "Gruppa krovi (album)"
    _song(session, "Другая", kino, album="Другое")
    session.commit()

    assert [s.title for s in g.get_songs_from_db_session("title", "gruppa krovi")] == ["Группа крови"]
    assert [s.title for s in g.get_songs_from_db_session("name", "Gruppa")] == ["Группа крови"]
    assert [s.title for s in g.get_songs_from_db_session("album", "(album)")] == ["Группа крови"]


def test_python_fallback_fields_include_the_latin_forms(session):
    kino = _artist(session, "Кино", name_latin="Kinó")
    song = _song(session, "Группа крови", kino, title_latin="Gruppa krovi", album="Группа крови")
    song.album_entry.title_latin = "Gruppa krovi LP"
    session.flush()

    assert "gruppa krovi" in g.SongNormalizedFields.title(song)
    assert "lp" in g.SongNormalizedFields.album(song)
    assert "kino" in g.SongNormalizedFields.artist_name(song)
    assert "gruppa" in g.SongNormalizedFields.general_search(song)


# ---- matching -------------------------------------------------------------------

def test_import_matches_an_artist_by_its_latin_form(session):
    kino = _artist(session, "Кино", name_latin="Kino")
    session.commit()
    assert ie.find_matching_artist("kino") is kino
    assert ie.find_matching_artist("KINO") is kino


def test_import_matches_a_song_by_its_latin_title(session):
    kino = _artist(session, "Кино", name_latin="Kino")
    song = _song(session, "Группа крови", kino, title_latin="Gruppa krovi")
    session.commit()

    assert ie.find_existing_song("Gruppa Krovi", [song]) is song
    assert ie.LocalSongMatcher(session).match({"artist_name": "Kino", "title": "Gruppa krovi (Official Video)"}) is song
    assert ie.find_songs_by_title(session, "gruppa krovi") == [song]


def test_youtube_search_retries_with_the_latin_title(monkeypatch):
    tried = []

    def once(artist, title, *args):
        tried.append(title)
        return ("latin-vid", 1.0, True) if title == "Gruppa krovi" else (None, 0.0, False)
    monkeypatch.setattr(m, "_search_video_ytdlp_once", once)

    assert m.search_video_ytdlp("Кино", "Группа крови", title_latin="Gruppa krovi") == "latin-vid"
    assert tried == ["Группа крови", "Gruppa krovi"]


def test_alternative_titles_skip_repeats():
    assert m._alternative_titles("Ihołki", "bel", "Ihołki") == ["Іголкі"]
    assert m._alternative_titles("Song", None, " ") == []


# ---- merges and singles -----------------------------------------------------------

def test_artist_merge_keeps_a_latin_form(session):
    keep, drop = _artist(session, "Кино"), _artist(session, "КИНО", name_latin="Kino")
    sa.merge_artist_synonyms(keep, drop)
    assert keep.name_latin == "Kino" and keep.synonyms is None  # "КИНО" is the same name

    other = _artist(session, "Кіно", name_latin="Kino Band")
    sa.merge_artist_synonyms(keep, other)
    assert keep.name_latin == "Kino"  # the kept one's stays, the other's becomes a synonym
    assert keep.synonyms == "Кіно, Kino Band"

    same = _artist(session, "Kinofilm", name_latin="Kinó")  # same as the kept form once normalized
    sa.merge_artist_synonyms(keep, same)
    assert keep.synonyms == "Кіно, Kino Band, Kinofilm"


def test_album_merge_keeps_a_latin_form(session, monkeypatch, tmp_path):
    monkeypatch.setattr(al, "covers_dir", lambda: tmp_path)
    kino = _artist(session, "Кино")
    keep = Album(title="Группа крови", artist=kino)
    drop = Album(title="Группа Крови", artist=kino, title_latin="Gruppa krovi")
    session.add_all([keep, drop])
    session.flush()

    al.merge_albums(session, keep, drop)

    assert keep.title_latin == "Gruppa krovi"


def test_song_dedup_keeps_a_latin_form(session_factory, monkeypatch):
    s = session_factory()
    monkeypatch.setattr(rd, "open_and_set_global_database_sessions", lambda: (s, None))
    monkeypatch.setattr(rd, "submit_global_database_session", s.commit)
    kino = _artist(s, "Кино")
    _song(s, "Кукушка", kino)
    _song(s, "Кукушка", kino, title_latin="Kukushka")
    s.commit()

    rd.remove_duplicate_songs()

    # The row with more data (here the Latin form) is the one kept
    [song] = s.query(Song).all()
    assert song.title_latin == "Kukushka"
    s.close()


def test_single_album_copies_its_songs_latin_form(session):
    kino = _artist(session, "Кино")
    song = _song(session, "Кукушка", kino, album=SINGLES_ALBUM)
    session.flush()
    assert song.album_entry.title_latin is None

    song.title_latin = "Kukushka"
    session.flush()

    assert song.album_entry.title_latin == "Kukushka"


@pytest.mark.parametrize("picked, says", [([], "Nothing picked."), (None, "Nothing picked.")])
def test_fill_latin_forms_ticking_nothing_isnt_reported_as_all_done(session, monkeypatch, capsys, picked, says):
    # UI-10: unticking every kind gave () like "nothing is missing", and the
    # menu said every name already has a Latin form
    from types import SimpleNamespace
    from utils.ui import latin_forms_review as review
    _song(session, "Группа крови", _artist(session, "Кино"))
    monkeypatch.setattr(review, "open_and_set_global_database_sessions", lambda: (session, None))
    monkeypatch.setattr(review.questionary, "checkbox", lambda *a, **k: SimpleNamespace(ask=lambda: picked))

    review.fill_latin_forms()

    out = capsys.readouterr().out
    assert says in out and "already has a Latin form" not in out


def test_fill_latin_forms_with_nothing_missing_says_so(session, monkeypatch, capsys):
    from utils.ui import latin_forms_review as review
    _song(session, "Song", _artist(session, "Latin Artist"))
    monkeypatch.setattr(review, "open_and_set_global_database_sessions", lambda: (session, None))

    review.fill_latin_forms()

    assert "Every name in another alphabet already has a Latin form." in capsys.readouterr().out


@pytest.mark.parametrize("text, language, origin, expected", [
    ("Кино", "rus", None, ("Russian", "language")),
    ("Шэры камень", None, None, ("Belarusian Lacinka", "letters")),
    ("Ціха", None, "Belarus - White Ruthenia - Minsk", ("Belarusian Lacinka", "origin")),
    ("Кино", None, None, ("Russian", "guess")),
    ("Μπουζούκι", None, None, ("Greek", "alphabet")),
    ("ファンタジー", None, None, ("Japanese (Hepburn)", "alphabet")),
    ("君の名は", None, None, ("Japanese (Hepburn)", "letters")),
    ("星野源", "jpn", None, ("Japanese (Hepburn)", "language")),
    ("椎名林檎", None, None, ("Japanese (Hepburn)", "guess")),
    ("河图", None, None, ("Chinese (pinyin)", "letters")),
    ("海闊天空", None, "Hong Kong", ("Cantonese (Jyutping)", "origin")),
    ("حبيبي", "ara", None, ("Arabic", "vowels")),  # mishkal's vowels are only guessed
    ("کوک", "fas", None, None),
    ("Rock", None, None, None),
])
def test_latin_basis_says_what_chose_the_transcription(text, language, origin, expected):
    from utils.common.romanize import latin_basis
    assert latin_basis(text, language, origin) == expected


@pytest.mark.parametrize("text, context, expected", [
    # Bulgarian's ъ before a consonant; Russian writes it only before е / ё / ю / я
    ("пътник", None, ("Bulgarian", "letters")),
    ("Объявление", None, ("Russian", "origin")),
    # a name whose own letters say nothing goes by the artist's other names
    ("Пахвала гетману Астрожскаму", "Стары Ольса Клецкая бітва", ("Belarusian Lacinka", "artist_letters")),
    ("Интро", "Ъпсурт Не питай защо", ("Bulgarian", "artist_letters")),
    ("Віра, надія, любов", "Тіна Кароль Щедрик, щедрик, щедрівочка", ("Ukrainian", "artist_letters")),
])
def test_the_artists_other_names_pick_the_cyrillic_system_before_its_origin(text, context, expected):
    # Тіна Кароль was born in Russia (origin), her songs are Ukrainian (2026-12-11)
    from utils.common.romanize import latin_basis
    assert latin_basis(text, None, "Russia - Magadan", context) == expected


def test_the_list_shows_the_transcription_and_what_chose_it(session):
    from utils.ui import latin_forms_review as review
    _song(session, "Группа крови", _artist(session, "Latin Band"), language="rus")
    [candidate] = ln.missing_latin_forms(session, (ln.SONG,))

    assert "Gruppa krovi   [Russian, the song's language]" in review._describe(candidate)


def test_unattended_fill_latin_forms_saves_only_what_its_rule_is_sure_of(session, monkeypatch):
    # The "latin_forms" rule is on by default (owner, 2026-11-22): it takes a
    # suggestion the alphabet, the song's language or the letters settle -
    # never a guessed system nor Arabic's guessed vowels
    from utils.ui import latin_forms_review as review
    from utils.ui.prompts import unattended
    band = _artist(session, "Latin Band")
    sure = _song(session, "Группа крови", band, language="rus")
    kana = _song(session, "ちょっと", band)
    guessed = _song(session, "Кукушка", band)
    arabic = _song(session, "حبيبي", band, language="ara")
    monkeypatch.setattr(review, "open_and_set_global_database_sessions", lambda: (session, None))
    monkeypatch.setattr(review, "submit_global_database_session", session.flush)

    with unattended() as taken:
        review.fill_latin_forms()

    assert (sure.title_latin, kana.title_latin) == ("Gruppa krovi", "Chotto")
    assert guessed.title_latin is None and arabic.title_latin is None
    assert len(taken) == 2


@pytest.mark.parametrize("answer", ["", None])
def test_a_name_left_empty_or_not_reached_waits_in_the_pending_questions(session, monkeypatch, answer):
    # Owner, 2026-12-03: an empty answer isn't an answer - the name waits for
    # Manage database -> "Pending questions", and the step doesn't ask it again
    from types import SimpleNamespace
    import questionary
    from utils.database.done_checks import pending_questions
    from utils.ui import latin_forms_review as review
    song = _song(session, "Кукушка", _artist(session, "Latin Band"))
    session.flush()
    monkeypatch.setattr(review, "open_and_set_global_database_sessions", lambda: (session, None))
    monkeypatch.setattr(review, "submit_global_database_session", session.flush)
    monkeypatch.setattr(review, "_pick_kinds", lambda s: (ln.SONG,))
    monkeypatch.setattr(review, "_accept_suggestions", lambda candidates: set())
    monkeypatch.setattr(review, "ask_yes_no", lambda *a, **k: True)
    monkeypatch.setattr(questionary, "text", lambda *a, **k: SimpleNamespace(ask=lambda: answer))

    review.fill_latin_forms()
    session.commit()

    question, = pending_questions("latin_forms")
    assert (question.kind, question.ids, question.saves, question.proposals[0][1]) == \
        (ln.SONG, [song.id], "latin", "Kukushka")
    assert song.title_latin is None


def test_type_each_leaves_what_nothing_was_typed_for(monkeypatch):
    from types import SimpleNamespace
    import questionary
    from utils.ui import prompts
    answers = iter(["x", "", None])
    monkeypatch.setattr(questionary, "text", lambda *a, **k: SimpleNamespace(ask=lambda: next(answers)))
    left = []
    monkeypatch.setattr(prompts, "leave_for_later", lambda questions: left.extend(questions))
    saved = []

    assert prompts.type_each(["a", "b", "c", "d"], str, "?", lambda i, t: saved.append(i), later=str.upper) == 1
    assert (saved, left) == (["a"], ["B", "C", "D"])


def test_a_song_without_a_language_goes_by_its_artists_songs(session):
    # Монеточка's songs added by Fill incomplete albums had "und" while her 7
    # other songs were Russian: "Заново" was guessed, unticked (2026-12-03)
    from utils.ui import latin_forms_review as review
    artist = _artist(session, "Монеточка")
    for title in ("Каждый раз", "Нимфоманка", "Последняя дискотека"):
        _song(session, title, artist, language="rus", title_latin="x")
    song = _song(session, "Заново", artist, language="und")
    lone = _song(session, "Кукушка", _artist(session, "Latin Band"))

    found = {c.row.id: c for c in ln.missing_latin_forms(session, (ln.SONG,))}

    assert found[song.id].basis == ("Russian", "artist_songs") and found[song.id].suggestion == "Zanovo"
    assert review._sure(found[song.id]) and "artist's songs" in review._describe(found[song.id])
    assert found[lone.id].basis == ("Russian", "guess") and not review._sure(found[lone.id])


@pytest.mark.parametrize("remember", [True, False])
def test_unticked_suggestions_are_remembered_as_having_no_latin_form_on_a_yes(session, monkeypatch, remember):
    # The owner, 2026-12-03: a stylised name ("✻H+3+ЯД✻7luCJIo0T6...") left
    # unticked came back at every Run all - the list now asks to remember it
    from types import SimpleNamespace
    import questionary
    from utils.database.done_checks import done_ids
    from utils.ui import latin_forms_review as review
    song = _song(session, "Кукушка", _artist(session, "Кино"))
    session.flush()
    monkeypatch.setattr(review, "open_and_set_global_database_sessions", lambda: (session, None))
    monkeypatch.setattr(review, "submit_global_database_session", session.flush)
    monkeypatch.setattr(review, "_pick_kinds", lambda s: (ln.SONG,))
    monkeypatch.setattr(questionary, "checkbox", lambda *a, **k: SimpleNamespace(ask=lambda: []))
    from utils.database.done_checks import pending_questions
    from utils.ui import prompts
    asked = []

    def ask(q, *a, later=None, **k):
        asked.append(q)
        if not (remember and "Remember" in q):
            prompts.leave_for_later(later)
        return remember and "Remember" in q
    monkeypatch.setattr(review, "ask_yes_no", ask)

    review.fill_latin_forms()
    session.commit()

    assert any("Remember the 1 unticked" in q for q in asked)
    assert song.id in done_ids("latin_forms", ln.SONG, session)  # done, or waiting for the owner
    assert [q.ids for q in pending_questions("latin_forms")] == ([] if remember else [[song.id]])
    assert song.title_latin is None
