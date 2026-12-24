"""Songs' languages (songs.language; utils/common/language_names.py,
utils/database/languages.py): one spelling per language on every ORM write
(Song's validator) and Manage database -> "Unify language and country names" for rows
stored before (utils/ui/language_review.py, the checkbox list answered by the
test); reading a language (langdetect on the lyrics, Musixmatch, MusicBrainz,
YouTube's audio language of the song's video with the Data API faked),
discoveries_manager.discover_language() and Fill missing data -> Languages
with the modules faked. In-memory SQLite, the web faked."""

import sys
from pathlib import Path

import pytest
import questionary
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

repo_root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(repo_root / "src"))

from utils.common.language_names import clean_language
from utils.database.datatables import Artist, Base, Song
from utils.database.languages import spelling_fixes
from config.constants import SONG_KIND_FULL_ALBUM
from utils.discoveries.discovery_settings import LYRICS
from utils.database import done_checks
from utils.ui import language_review, prompts


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


@pytest.mark.parametrize("typed, stored", [
    ("english", "eng"),
    ("English", "eng"),
    ("Finish", "fin"),  # LANGUAGE_SYNONYMS
    ("Slovakian", "slk"),
    ("Nigerian Pigdin / Yoruba", "pcm / yor"),
    ("eng", "eng"),  # ISO codes as mp3 tags write them
    ("de", "deu"),
    ("ger", "deu"),
    ("ell", "ell"),
    ("Greek", "ell"),  # pycountry's "Modern Greek (1453-)"
    ("nb", "nor"),  # a macrolanguage's member: one code per language
    ("zxx", "zxx"),
    ("Instrumental", "zxx"),
    ("No Language", "zxx"),
    ("und", "und"),
    ("English, Japanese", "eng / jpn"),
    ("English/eng;english", "eng"),
    ("Unknown / Polish", "pol"),
    ("unknown", "und"),
    ("Ga / Jamaican Patois", "gaa / jam"),  # capitalised: a name, not Irish's "ga"
    ("Croatian (Kajkavian)", "kjv"),  # the owner's own names
    ("Kajkavian", "kjv"),
    ("Croatian (Čakavian)", "ckm"),
    ("Made-up Latin", "qpl"),  # ISO's local-use codes for what it has none for
    ("Invented", "qiv"),
    ("Podlachian", "qpd"),
    ("Ruthenian", "rue"),
    ("Berber", "shi"),
    ("Klingonish", "Klingonish"),  # no code: kept as written
    ("  ", None),
    (None, None),
])
def test_one_spelling_per_language(typed, stored):
    assert clean_language(typed) == stored


def test_every_orm_write_is_cleaned(session):
    song = Song(title="Sonne", artist=Artist(name="Rammstein"), language="ger")
    session.add(song)
    session.flush()
    song.language = "english / pol"

    assert song.language == "eng / pol"


def _stored(session, *languages):
    """Songs with these values as older rows have them, past the validator."""
    artist = Artist(name="A")
    session.add(artist)
    session.flush()
    for i, language in enumerate(languages):
        session.execute(text("INSERT INTO songs (title, artist_id, language) VALUES (:t, :a, :l)"),
                        {"t": f"Song {i}", "a": artist.id, "l": language})


def test_only_spellings_that_change_are_listed_most_used_first(session):
    _stored(session, "Finish", "english", "english", "pol", "isv", "Polish", None)

    assert spelling_fixes(session, "language") == [("english", "eng", 2), ("Finish", "fin", 1), ("Polish", "pol", 1)]


def _tick(monkeypatch, pick):
    """Answer the checkbox list with the choices `pick(titles)` names."""
    def checkbox(_question, choices):
        titles = [choice.title for choice in choices]
        assert all(choice.checked for choice in choices)
        picked = [choice.value for choice in choices if choice.title in pick(titles)]
        return type("Prompt", (), {"ask": lambda self: picked})()
    monkeypatch.setattr(questionary, "checkbox", checkbox)


def test_unify_changes_only_the_ticked_spellings(session, monkeypatch):
    _stored(session, "Finish", "Finish", "Portugeese", "pol")
    monkeypatch.setattr(language_review, "open_and_set_global_database_sessions", lambda: (session, None))
    monkeypatch.setattr(language_review, "submit_global_database_session", session.commit)
    _tick(monkeypatch, lambda titles: [t for t in titles if t.startswith("language: 'Finish'")])

    assert language_review.unify_language_and_country_names() == 2
    languages = sorted(language for (language,) in session.execute(text("SELECT language FROM songs")))
    assert languages == ["Portugeese", "fin", "fin", "pol"]


def test_unify_cancelled_changes_nothing(session, monkeypatch):
    _stored(session, "Finish")
    monkeypatch.setattr(language_review, "open_and_set_global_database_sessions", lambda: (session, None))
    monkeypatch.setattr(language_review, "submit_global_database_session", session.commit)
    monkeypatch.setattr(questionary, "checkbox",
                        lambda *a, **k: type("Prompt", (), {"ask": lambda self: None})())

    assert language_review.unify_language_and_country_names() == 0
    assert session.execute(text("SELECT language FROM songs")).scalar() == "Finish"


def test_nothing_to_unify(session, monkeypatch):
    _stored(session, "eng", "pol / eng")
    monkeypatch.setattr(language_review, "open_and_set_global_database_sessions", lambda: (session, None))

    assert language_review.unify_language_and_country_names() == 0


# ==================== reading a language ====================

BELARUSIAN = ("Жыве Беларусь, мы жывем у нашай краіне і спяваем песні пра свабоду і любоў, пра родны край і "
              "хату, дзе нас чакаюць")
UKRAINIAN = "Ой у лузі червона калина похилилася, чогось наша славна Україна зажурилася, а ми тую червону калину"
ENGLISH = ("I was walking down the street when I saw you standing in the rain and I knew that I would love "
           "you forever and ever")
CROATIAN = ("Prošla džungle i tundre tek sam počela malo je, sve je sad zbog tebe i ljeti i zimi klimam glavom "
            "cijeli dan dok sunce ne zađe")
EKAVIAN = ("Koju pesmu hoćete? Nebo je plavo i ja sam ovde sa tobom sve do kraja ovog dana i noći, ne idem nigde, "
           "ostajem ovde zauvek")


def test_the_alphabet_and_letters_narrow_the_languages():
    from utils.common.language_names import language_of_text

    assert language_of_text(BELARUSIAN)[0] == "bel"  # langdetect knows none
    assert language_of_text(UKRAINIAN)[0] == "ukr"
    assert language_of_text(ENGLISH)[0] == "eng"
    assert language_of_text("Хайрын зөөлөн мэлмийгээр намайг чи ширтэнэ дээ, хамгийн сайхан үгээр намайг чи "
                            "дуудна даа үүрд мөнхөд")[0] == "mon"
    assert language_of_text("Мен сені сүйемін, қазақ жерім, әнім менің, туған елім, ғасырлар бойы ән шырқаймын "
                            "далада, ата-анам, туған жерім")[0] == "kaz"
    assert language_of_text("Две лири, една песна, ѕвездите сјаат над Охрид, ќе те чекам до зори, моја мила "
                            "девојко, ќе те сакам секогаш")[0] == "mkd"
    assert language_of_text("אַז דער רבי אלימלך איז געווען זייער פֿריילעך, האָט ער אויסגעטאָן די תפֿילין און "
                            "אָנגעטאָן די ברילן, און ער האָט גערופֿן די פֿידלער")[0] == "yid"
    # ŭ is Lacinka; č / š / ž with ś and ł too - but not a Polish text holding one name with č
    assert language_of_text("Biehla staroža z čystaha polia, dzie ŭ travie hulaje viecier i niasie halasy pa "
                            "ŭsim lesie i ŭsim poli")[0] == "bel"
    assert language_of_text("Jechałem przez miasto, Ivan Kačić śpiewał w radiu, a ja myślałem o tobie przez cały "
                            "dzień i noc, aż do rana")[0] == "pol"


def test_a_second_script_adds_its_language_and_credits_are_no_lyrics():
    from utils.common.language_names import language_of_text

    korean = ("여긴 서울특별시 우리가 사는 곳 오늘도 내일도 영원히 함께해 사랑해 너를 우리는 언제나 여기 있어 "
              "we live here every day and night, we love it here, this is our home and our city forever")
    assert language_of_text(korean)[0] == "kor / eng"
    assert language_of_text("Lời: Dennis Lyxzén / David Sandström\nNhạc: Refused\nI never fade away") is None
    assert language_of_text("Lake") is None  # too few letters to tell


@pytest.mark.parametrize("text, title, origin, others, year, language", [
    (CROATIAN, "Savana", None, ["bos", "bos"], 2017, "bos"),  # the artist's other songs
    (CROATIAN, "Klasika", None, [], 1984, "hbs"),  # made in Yugoslavia
    (CROATIAN, "Pjesma", "Croatia - Zagreb", [], 1990, "hbs"),
    (CROATIAN, "Pjesma", "Croatia - Zagreb", [], 1995, "hrv"),
    (EKAVIAN, "Nebo", "#Serbia - Belgrade", [], 2004, "hbs"),  # Serbia left in 2006
    (EKAVIAN, "Suženi snovi", None, [], 2016, "srp"),  # ekavian: Serbia
    (CROATIAN, "Pjesma", "Montenegro - Podgorica", [], 2010, "srp"),
    (CROATIAN.replace("sunce", "śunce"), "Pjesma", "Montenegro - Podgorica", [], 2010, "cnr"),
    (CROATIAN, "Brijuni", "Bosna and Herzegovina", [], 2013, "bos"),  # the owner's spelling of the country
    (CROATIAN, "Pjesma", "Crna Gora", [], 2010, "srp"),
])
def test_serbian_croatian_bosnian_go_by_country_and_year(text, title, origin, others, year, language):
    from utils.common.language_names import song_language

    assert song_language(text, title, "Artist", origin, others, year)[:3:2] == (language, False)


def test_without_the_artists_country_a_later_song_waits_for_it():
    from utils.common.language_names import song_language

    assert song_language(CROATIAN, "Pjesma", "Artist", None, [], 2015)[::2] == ("hrv", True)
    assert song_language(CROATIAN, "Pjesma", "Artist", None, [], None)[::2] == ("hrv", True)


def test_lyrics_in_a_language_the_titles_script_doesnt_write_may_be_a_translation():
    from types import SimpleNamespace
    from utils.common.language_names import may_be_translation, song_language

    assert may_be_translation("ビバリウム", "eng") and may_be_translation("Капитал", "eng")
    # Lacinka under a Cyrillic title, romaji under a Japanese one, a mixed value or a Latin title: no
    assert not may_be_translation("Палон", "bel")
    assert not may_be_translation("뛰어", "kor / eng")
    assert not may_be_translation("夜のシルエット (Night Silhouette)", "jpn")
    assert not may_be_translation("Herz", "eng")
    # Cyrillic letters the language hasn't: a Ukrainian title isn't Russian, a Russian one isn't Belarusian
    assert may_be_translation("ДАЛІ МИ САМІ", "rus") and may_be_translation("Завируха", "bel")
    assert not may_be_translation("ДАЛІ МИ САМІ", "ukr") and not may_be_translation("ДАЛІ МИ САМІ", "rus / ukr")
    # not ticked at first, however many of the artist's songs are Russian (Сергій Бабкін)
    babkin = SimpleNamespace(title="ДАЛІ МИ САМІ")
    assert not language_review.LanguageProposal(babkin, "rus", False, None, 1.0, 3).checked
    assert language_review.LanguageProposal(babkin, "ukr", False, None, 1.0, 3).checked
    assert song_language(ENGLISH, "ビバリウム", "Ado")[:2] == ("eng", 0.5)  # never saved without the owner


def test_romaji_and_rarely_right_readings():
    from utils.common.language_names import song_language

    romaji = ("Machi no zawameki ga mimi ni nokoru yoru no shiruetto kimi no koe ga kikoeru kimi to futari de "
              "aruita michi")
    assert song_language(romaji, "夜のシルエット", "Chill City Pop")[0] == "jpn"
    assert song_language(romaji, "Night Silhouette", "Chill City Pop", None, ["jpn", "jpn"])[0] == "jpn"
    language, probability, _ = song_language(romaji, "Night Silhouette", "Chill City Pop")
    if language in ("swa", "som", "yor"):  # whatever langdetect makes of it, never sure
        assert probability <= 0.5


def test_a_text_holding_a_translation_is_not_read():
    from utils.common.language_names import language_of_text, looks_like_translation

    english = ENGLISH.split(" and ")
    russian = ["Я шёл по улице, когда увидел тебя", "стоящей под дождём, и я знал", "что буду любить тебя",
               "вечно и вечно"]
    interleaved = "\n".join(line for pair in zip(english * 4, russian * 4) for line in pair)
    assert looks_like_translation(interleaved) and language_of_text(interleaved) is None
    assert looks_like_translation("Eva (оригинал Boombox)\nЕва [Навсегда] (перевод)\n" + ENGLISH)
    vietnamese = "\n".join(line for pair in zip(english * 4, ["Ta đã đánh mất mọi thứ", "Và phải trả giá đắt",
                                                              "Ở nơi em, anh từng thấy", "Em thắp lên ngọn lửa"] * 4)
                           for line in pair)
    assert looks_like_translation(vietnamese)
    # a song in two languages isn't one, nor "translation" sung in a line
    assert not looks_like_translation(f"{ENGLISH}\n{russian[0]}\n{ENGLISH}\nLost in translation tonight")


@pytest.mark.parametrize("text, language, sure", [
    ("Wróc na Kaszëbë, tam gdze mòja chëcz stoji, tam gdze mòrze szumi i wiater wieje, tam jô bëc chcã do "
     "kùńca dniów", "csb", True),  # ò ù ë beside a Polish reading
    ("Sıra-sıra djezveler qaynar da qaynarlar, alimenin qaşları oynar da oynarlar, sıra-sıra djezveler "
     "qaynar da qaynarlar", "crh", False),
    ("Quel flor qu'tita murchá, quel criancá qu'tita tchorá, quel nuvem qu'tita passá, é sodade, é tristeza, "
     "é lembranca di nha infância", "kea", False),
    ("Þú ert ljósið mitt og ég elska þig, þegar sólin sest yfir fjörðinn þá hugsa ég um þig alla nóttina, og "
     "þegar vindurinn blæs yfir hafið þá syng ég lagið okkar aftur og aftur", "isl", True),  # read as Hungarian
    ("Me a gano d'ar c'hoad hag d'ar mor bras, ar c'hleze a zo war an daol, kenavo d'an holl tud vat, ha bremañ e "
     "kanomp asambles e-kreiz an noz, war an hent bras etrezek ar gêr", "bre", True),  # read as Welsh
    ("Mwen kay pati lè solèy kouché, nou ké chanté ansanm toujou, fo pa ou pléré chéri, sé lanmou ki la pou nou",
     "gcf", False),  # read as French
])
def test_languages_langdetect_lacks_come_from_their_letters_or_words(text, language, sure):
    from utils.common.language_names import language_of_text

    found = language_of_text(text)
    assert (found[0], found[1] == 1.0) == (language, sure)


def test_a_reading_langdetect_fills_with_unknown_languages_needs_its_words(monkeypatch):
    from utils.common import language_names
    from utils.common.language_names import language_of_text, song_language

    altai = ("Öt tengeri kaira elikán hulgan märgän, kizirgán umai gúwará gúpái, goya zhasgáná ayyadá gynnáná "
             "yeláná yeládá börkit")
    assert language_of_text(altai) == ("hun", 0.5)  # no "és", "hogy", "nem"...: never sure
    hungarian = ("Nem tudom, hogy mit akarsz, de én itt vagyok és várok rád, mert csak te vagy az egy nekem, "
                 "és ha eljön az éjszaka, már nem félek semmitől")
    assert language_of_text(hungarian) == ("hun", 1.0)
    # Serbian read as Slovenian: without "in", "kaj", "sem"... it goes by the country and the year
    monkeypatch.setattr(language_names, "language_of_text", lambda text: ("slv", 1.0))
    assert song_language("Ej Ljubice, Beograd noću sija", "Ovo je Balkan", "Milan Stanković") == (
        "hbs", 1.0, True)
    assert song_language("Ej devojko, Beograd noću sija", "Ovo je Balkan", "Milan Stanković")[0] == "srp"
    assert song_language("S tabo vedno je poletje, ko pogledaš me vem, da uredu sem", "Stabo", "Skinshape")[0] \
        == "slv"


def test_a_line_holding_its_translation_after_a_caret_is_read_without_it():
    from utils.common.language_names import language_of_text

    lines = ["Te quiero mucho mi amor de verdad^I really love you a lot my love",
             "Bailamos toda la noche en la ciudad^We dance all night in the city",
             "Y nunca vamos a parar de cantar^And we are never going to stop singing",
             "Las estrellas brillan sobre el mar^The stars shine over the sea",
             "Mi corazón late por ti cada día^My heart beats for you every day"]
    assert language_of_text("\n".join(lines)) == ("spa", 1.0)


def test_lines_count_once_and_the_stanzas_vote():
    from utils.common.language_names import language_of_text

    croatian = CROATIAN.replace(", ", "\n")
    intro = "Ha-ha, listen here, we are coming at you easy now, freedom for every child all around the world"
    assert language_of_text(f"{intro}\n\n{croatian}\n\n{croatian.upper()}\n\n{EKAVIAN}")[0] == "hrv"
    # a few lines sung over and over: read, never sure
    found = language_of_text("\n".join(["I'm just a kid", "It was just a little mistake"] * 12))
    assert found is None or found[1] <= 0.5
    # a second language most of a stanza is in
    german = ("Du bist so schmutzig, du bist so schön, ich kann dich riechen, ich kann dich sehen, und alles was "
              "ich will ist bei dir zu sein heute Nacht")
    assert language_of_text(f"{german}\n\n{ENGLISH}\n\n{german.upper()}")[0] == "deu / eng"


def test_a_short_cyrillic_stanza_without_its_letters_has_no_vote():
    from utils.common.language_names import language_of_text

    belarusian = BELARUSIAN.replace(", ", "\n")
    assert language_of_text(f"{belarusian}\n\nГэта мой колер, не выходзь з дому, гэта мой колер, я твой знаёмы, "
                            f"не выходзь з дому")[0] == "bel"
    # Ukrainian typed with a Latin "i"
    assert language_of_text(UKRAINIAN.replace("і", "i"))[0] == "ukr"


def test_romaji_alone_and_kajkavian():
    from utils.common.language_names import song_language

    romaji = ("Machi no zawameki ga mimi ni nokoru yoru no shiruetto kimi no koe ga kikoeru kimi to futari de "
              "aruita michi")
    language, probability, _ = song_language(romaji, "Night Silhouette", "Chill City Pop")
    assert language in ("jpn", "fin", "est", "ita", "tgl", "ind", "msa")
    assert language != "jpn" or probability <= 0.5
    slovenian = ("Ker tu je vse tako lepo, tu nič me ne boli, Jan je nehal piti kavo in zdaj samo še spi, vse je "
                 "tako lepo pri nas doma")
    assert song_language(slovenian, "Raca", "Cinkuši", "Croatia")[:2] == ("kjv", 0.5)
    assert song_language(slovenian, "Vest", "Koala Voice", "Slovenia")[0] == "slv"


def test_stored_lyrics_module_reads_the_songs_own_text(monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace
    from utils.database.lyrics_store import Lyrics
    from utils.discoveries.discovery_modules import stored_lyrics_fetcher as module

    stored = {1: Lyrics(plain=ENGLISH, source="lrclib"),
              2: Lyrics(synced="[00:01.00] I was walking down the street when I saw you\n[00:04.50] standing in "
                               "the rain and I knew that I would love you forever and ever", source="lrclib"),
              3: Lyrics(instrumental=True, source="musixmatch_fetcher"),
              5: Lyrics(plain=CROATIAN, source="lrclib")}
    monkeypatch.setattr(module, "lyrics_db_session", contextmanager(lambda: (yield None)))
    monkeypatch.setattr(module, "stored_lyrics", lambda session, song_id: stored.get(song_id))
    artist = SimpleNamespace(name="Sassja", origin=None, songs=[])
    artist.songs = [SimpleNamespace(language="bos"), SimpleNamespace(language="und")]
    song = lambda song_id, year=None: [SimpleNamespace(id=song_id, title="T", artist=artist, year=year)]

    found = module.get_language("A", "T", songs=song(1))
    assert (found.language, found.from_song, found.confidence > 0.9) == ("eng", True, True)
    assert module.get_language("A", "T", songs=song(2)).language == "eng"  # LRC times left out
    assert (module.get_language("A", "T", songs=song(3)).language, module.get_language("A", "T", songs=song(3))
            .confidence) == ("zxx", None)
    assert module.get_language("A", "T", songs=song(4)) is None
    assert module.get_language("A", "T", songs=song(5, 2017)).language == "bos"  # the artist's other songs


class _Page:
    def __init__(self, status, text=""):
        self.status_code, self.text, self.encoding, self.apparent_encoding = status, text, "utf-8", "utf-8"


def _musixmatch_page(language: str, instrumental: bool = False) -> str:
    return ('<script id="__NEXT_DATA__">{"props": {"pageProps": {"data": {"trackInfo": {"data": '
            '{"track": {"id": 7, "name": "Arahja", "artistName": "Kult", "isInstrumental": %s}, '
            '"lyrics": {"body": "Nie ma", "language": "%s"}}}}}}}</script>' % (str(instrumental).lower(), language))


def test_musixmatch_names_the_language_of_its_lyrics(monkeypatch):
    from utils.discoveries import lyrics_pages
    from utils.discoveries.discovery_modules import musixmatch_fetcher

    monkeypatch.setattr(musixmatch_fetcher._pacer, "min_interval", 0)
    page = {"text": _musixmatch_page("pl")}
    monkeypatch.setattr(lyrics_pages.requests, "get", lambda url, **kw: _Page(200, page["text"]))

    found = musixmatch_fetcher.get_language("Kult", "Arahja")
    assert (found.language, found.matched_title, found.matched_artist, found.confidence) == (
        "pol", "Arahja", "Kult", None)
    page["text"] = _musixmatch_page("", instrumental=True)
    assert musixmatch_fetcher.get_language("Kult", "Arahja").language == "zxx"
    page["text"] = _musixmatch_page("")
    assert musixmatch_fetcher.get_language("Kult", "Arahja") is None


def test_musicbrainz_takes_the_language_of_the_first_recording_linked_to_its_work(monkeypatch):
    from utils.discoveries.discovery_modules import music_brainz_fetcher as mb

    answers = {
        "recording/": {"recordings": [
            {"id": "other", "title": "Polska", "artist-credit": [{"name": "Kult"}]},
            {"id": "r1", "title": "Arahja", "artist-credit": [{"name": "Kult"}]},
            {"id": "r2", "title": "Arahja", "artist-credit": [{"name": "Kult", "joinphrase": " & "},
                                                              {"name": "Kazik"}]}]},
        "recording/r1": {"relations": []},  # not linked to its work
        "recording/r2": {"relations": [{"type": "performance", "work": {"languages": ["pol", "eng"]}}]},
    }
    asked = []

    def mb_get(url, params):
        key = url.split("/ws/2/")[1]
        asked.append(key)
        return type("Response", (), {"json": lambda self: answers[key]})()

    monkeypatch.setattr(mb, "mb_get", mb_get)
    found = mb.get_language("Kult", "Arahja")
    assert (found.language, found.matched_artist, found.source_ref) == ("pol / eng", "Kult & Kazik", "r2")
    assert found.never_sure  # the work's language: an instrumental cover of it has it too
    assert asked == ["recording/", "recording/r1", "recording/r2"]  # "Polska" is another song

    monkeypatch.setattr(mb, "mb_get", lambda url, params: None)
    with pytest.raises(ConnectionError):  # asked again next time, not remembered as unknown
        mb.get_language("Kult", "Arahja")


@pytest.fixture
def youtube(monkeypatch):
    """youtube_language_fetcher with its cache emptied, the key set and the
    Data API faked: `codes` = what each video names, `asked` = the requests."""
    from types import SimpleNamespace
    from utils.discoveries.discovery_modules import youtube_language_fetcher as module

    fake = SimpleNamespace(module=module, codes={}, asked=[], fails=False)

    def api(ids):
        fake.asked.append(list(ids))
        return None if fake.fails else {video_id: fake.codes.get(video_id, "") for video_id in ids}
    monkeypatch.setattr(module, "_codes", {})
    monkeypatch.setattr(module, "_failed", set())
    monkeypatch.setattr(module, "audio_languages_via_api", api)
    monkeypatch.setattr(module.Settings, "youtube_api_key", "key")
    return fake


@pytest.mark.parametrize("code, language", [
    ("pl", "pol"), ("en-US", "eng"), ("pt-BR", "por"), ("EN-gb", "eng"),
    ("zxx", "zxx"),  # no linguistic content
    ("el", "ell"), ("nb", "nor"), ("be", "bel"),
    ("und", None), ("", None), ("qq", None),
])
def test_youtube_audio_language_codes(code, language):
    from utils.discoveries.discovery_modules.youtube_language_fetcher import language_of_code
    assert language_of_code(code) == language


def test_youtube_audio_language_of_the_songs_own_video_is_never_sure(youtube):
    from types import SimpleNamespace

    youtube.codes = {"v1": "pl", "v2": "und"}
    songs = [SimpleNamespace(youtube_video_id=video_id) for video_id in ("v1", "v2", "v1", None, "", "N/A", "v3")]
    youtube.module.prepare(songs)
    assert youtube.asked == [["v1", "v2", "v3"]]  # one request for every video, none without a link

    found = youtube.module.get_language("A", "T", songs=songs[:1])
    assert (found.language, found.from_song, found.never_sure, found.source_ref) == ("pol", True, True, "v1")
    assert [youtube.module.get_language("A", "T", songs=[song]) for song in songs[3:]] == [None] * 4
    assert youtube.module.get_language("A", "T", songs=songs[1:2]) is None  # "und" = nothing
    assert len(youtube.asked) == 1  # all answered by that request
    youtube.module.get_language("A", "T", songs=[SimpleNamespace(youtube_video_id="v4")])
    assert youtube.asked[-1] == ["v4"]  # a song prepare() didn't see is asked alone


def test_youtube_audio_language_without_the_key_or_with_the_api_down(youtube, monkeypatch):
    from types import SimpleNamespace

    song = [SimpleNamespace(youtube_video_id="v1")]
    monkeypatch.setattr(youtube.module.Settings, "youtube_api_key", None)
    youtube.module.prepare(song)
    assert youtube.module.get_language("A", "T", songs=song) is None
    assert youtube.asked == []  # quietly nothing

    monkeypatch.setattr(youtube.module.Settings, "youtube_api_key", "key")
    youtube.fails = True
    youtube.module.prepare(song)
    for _ in range(2):  # asked again next time, not remembered as having none - and not once a song
        with pytest.raises(RuntimeError):
            youtube.module.get_language("A", "T", songs=song)
    assert len(youtube.asked) == 1


# ==================== discover_language() ====================

def _module(answer=None, local=False, fails=False):
    """A get_language() module answering `answer(artist, title)`."""
    from types import SimpleNamespace
    calls = []

    def get_language(artist, title, songs=None):
        calls.append((artist, title))
        if fails:
            raise ConnectionError("no network")
        return answer(artist, title) if answer else None
    return SimpleNamespace(get_language=get_language, LOCAL=local, calls=calls)


def _result(language, confidence=None, from_song=False, title="Arahja", artist="Kult"):
    from utils.discoveries.discovery_result import LanguageDiscoveryResult
    return LanguageDiscoveryResult(language, matched_title=None if from_song else title,
                                   matched_artist=None if from_song else artist, confidence=confidence,
                                   from_song=from_song)


def test_a_sure_answer_after_an_unsure_one_wins(session):
    from utils.discoveries.discoveries_manager import discover_language

    song = Song(title="Arahja", artist=Artist(name="Kult"))
    session.add(song)
    session.flush()
    lyrics = _module(lambda a, t: _result("rus", 0.7, from_song=True), local=True)
    broken = _module(fails=True)
    other_song = _module(lambda a, t: _result("eng", title="Polska"))
    site = _module(lambda a, t: _result("pol"))

    search = discover_language(song, [("lyrics", "L", lyrics), ("broken", "B", broken),
                                      ("other", "O", other_song), ("site", "S", site)])

    assert (search.match.module_id, search.match.result.language, search.match.sure) == ("site", "pol", True)
    assert (search.failed, search.missed) == (["broken"], ["other"])
    assert len(lyrics.calls) == 1  # a local module reads the song itself, once


def test_an_unsure_reading_is_kept_when_nothing_is_sure(session):
    from utils.discoveries.discoveries_manager import discover_language

    song = Song(title="Arahja", artist=Artist(name="Kult"))
    session.add(song)
    session.flush()
    search = discover_language(song, [("lyrics", "L", _module(lambda a, t: _result("pol", 0.8, from_song=True),
                                                              local=True)),
                                      ("site", "S", _module())])
    assert (search.match.result.language, search.match.sure, search.missed) == ("pol", False, ["site"])


def test_a_never_sure_source_is_unsure_and_asked_once_a_song(session):
    from utils.discoveries.discoveries_manager import discover_language
    from utils.discoveries.discovery_result import LanguageDiscoveryResult

    song = Song(title="Arahja", artist=Artist(name="Kult"))
    session.add(song)
    session.flush()
    silent = _module()
    silent.BY_SONG = True
    youtube = _module(lambda a, t: LanguageDiscoveryResult("pol", from_song=True, never_sure=True))
    search = discover_language(song, [("silent", "S", silent), ("youtube", "Y", youtube)])
    assert (search.match.result.language, search.match.sure, search.missed) == ("pol", False, ["silent"])
    assert len(silent.calls) == 1  # its answer doesn't depend on the names asked


# ==================== Fill missing data -> Languages ====================

def test_fill_missing_languages(session, monkeypatch):
    kult, solo = Artist(name="Kult"), Artist(name="Solo")
    session.add_all([Song(title=f"Known {i}", artist=kult, language="pol") for i in range(3)])
    arahja = Song(title="Arahja", artist=kult, language="und")
    romaji = Song(title="Kimi", artist=kult, language="und")
    nothing = Song(title="Silence", artist=kult)
    online = Song(title="Away", artist=solo, language="und")
    session.add_all([arahja, romaji, nothing, online])
    session.flush()

    readings = {arahja.id: _result("pol", 0.99, from_song=True), romaji.id: _result("swa", 0.99, from_song=True)}
    lyrics = _module(local=True)
    lyrics.get_language = lambda artist, title, songs=None: readings.get(songs[0].id)
    site = _module(lambda a, t: _result("eng", title="Away", artist="Solo") if t == "Away" else None)
    monkeypatch.setattr(language_review, "load_discovery_modules",  # no lyrics modules: nothing waits for them
                        lambda kind: [] if kind == LYRICS else [("stored_lyrics_fetcher", "L", lyrics), ("site", "S", site)])
    monkeypatch.setattr(language_review, "load_max_songs_per_fetch", lambda: 50)
    monkeypatch.setattr(language_review, "open_and_set_global_database_sessions", lambda: (session, None))
    monkeypatch.setattr(language_review, "submit_global_database_session", session.commit)
    shown = {}

    def checkbox(_question, choices):
        shown.update({choice.title: choice.checked for choice in choices})
        picked = [choice.value for choice in choices if choice.checked]
        return type("Prompt", (), {"ask": lambda self: picked})()
    monkeypatch.setattr(questionary, "checkbox", checkbox)

    assert language_review.fill_missing_languages() == 3
    assert (arahja.language, online.language) == ("pol", "eng")  # saved at once
    # a sure reading none of the artist's songs has is asked about, unticked
    assert shown == {"Kult - Kimi  ->  swa (Swahili)  (lyrics, 0.99; the artist: 0/3 songs)": False,
                     "Kult - Silence  ->  pol (Polish)  (the artist's other songs; the artist: 3/3 songs)": True}
    assert (romaji.language, nothing.language) == ("und", "pol")


def _fill_with(session, monkeypatch, readings, site=None):
    lyrics = _module(local=True)
    lyrics.get_language = lambda artist, title, songs=None: readings.get(songs[0].id)
    modules = [("stored_lyrics_fetcher", "L", lyrics)] + ([("site", "S", site)] if site else [])
    monkeypatch.setattr(language_review, "load_discovery_modules", lambda kind: [] if kind == LYRICS else modules)
    monkeypatch.setattr(language_review, "load_max_songs_per_fetch", lambda: 50)
    monkeypatch.setattr(language_review, "open_and_set_global_database_sessions", lambda: (session, None))
    monkeypatch.setattr(language_review, "submit_global_database_session", session.commit)


def test_a_song_without_lyrics_waits_until_every_lyrics_module_answered(session, monkeypatch, tmp_path, capsys):
    # Owner, 2026-12-15: a language goes mainly by the words, so a song whose
    # lyrics weren't looked up by every lyrics module isn't guessed from the
    # sites yet - nor marked done, so it comes back
    from utils.database import lyrics_store as store

    kult = Artist(name="Kult")
    worded, asked, waits, album, finished = (Song(title=t, artist=kult, language="und")
                                             for t in ("Worded", "Asked", "Waits", "Whole", "Finished"))
    album.kind = SONG_KIND_FULL_ALBUM  # Lyrics never looks it up: it never waits
    session.add_all([worded, asked, waits, album, finished])
    session.flush()
    # The Lyrics step won't look it up again, though a module turned on since never answered (2026-12-24)
    done_checks.mark_done("lyrics", [finished.id], session=session)
    session.commit()
    path = store.ensure_lyrics_db(tmp_path / "lyrics.db")
    with store.lyrics_db_session(path) as lyrics:
        store.save_lyrics(lyrics, worded.id, store.Lyrics(plain="Ona jest", source="lrclib_fetcher"))
        for song, module_id in ((asked, "lrclib_fetcher"), (asked, "genius_lyrics_fetcher"), (waits, "lrclib_fetcher")):
            store.record_miss(lyrics, song, module_id)
        lyrics.commit()
    _fill_with(session, monkeypatch, {}, _module(lambda a, t: _result("pol", title=t, artist=a)))
    language_modules = language_review.load_discovery_modules(None)
    lyrics_modules = [("lrclib_fetcher", "L", None), ("genius_lyrics_fetcher", "G", None)]
    monkeypatch.setattr(language_review, "load_discovery_modules",
                        lambda kind: lyrics_modules if kind == LYRICS else language_modules)
    monkeypatch.setattr(language_review, "lyrics_db_session", lambda: store.lyrics_db_session(path))
    marked = []
    monkeypatch.setattr(language_review, "mark_done", lambda step, ids, session: marked.extend(ids))

    language_review.fill_missing_languages()

    assert "1 song(s) wait for the Lyrics step." in capsys.readouterr().out
    assert (worded.language, asked.language, album.language, waits.language) == ("pol", "pol", "pol", "und")
    assert finished.language == "pol"
    assert waits.id not in marked and asked.id in marked


def test_languages_look_up_at_most_max_songs_a_run(session, monkeypatch, capsys):
    # Owner, 2026-12-15: the local modules (the stored lyrics) took every song
    # whatever Settings -> "Max songs to process per fetch" said
    kult = Artist(name="Kult")
    songs = [Song(title=f"Song {i}", artist=kult, language="und") for i in range(3)]
    session.add_all(songs)
    session.flush()
    _fill_with(session, monkeypatch, {}, _module(lambda a, t: _result("pol", title=t, artist=a)))
    monkeypatch.setattr(language_review, "load_max_songs_per_fetch", lambda: 2)
    marked = []
    monkeypatch.setattr(language_review, "mark_done", lambda step, ids, session: marked.extend(ids))

    assert language_review.fill_missing_languages() == 2

    assert "Looking up the first 2 (see Settings to change this)." in capsys.readouterr().out
    assert [song.language for song in songs] == ["pol", "pol", "und"]
    assert sorted(marked) == sorted(song.id for song in songs[:2])  # the third comes next run


@pytest.mark.parametrize("type_now", [True, False])
def test_songs_needing_the_artists_origin_are_typed_or_left_for_later(session, monkeypatch, type_now):
    from utils.discoveries.discovery_result import LanguageDiscoveryResult

    nameless, croatian = Artist(name="Elemental"), Artist(name="Gibonni", origin="Croatia - Dalmatia - Split")
    waits = Song(title="Usne", artist=nameless, year=2016, language="und")
    site_waits = Song(title="Srce", artist=nameless, year=2016, language="und")
    classic = Song(title="Zlatne godine", artist=croatian, year=1989, language="und")
    session.add_all([waits, site_waits, classic])
    session.flush()
    reading = LanguageDiscoveryResult("hrv", confidence=1.0, from_song=True, needs_origin=True)
    site = _module(lambda a, t: _result("hrv", title=t, artist=a))
    _fill_with(session, monkeypatch, {waits.id: reading}, site)
    asked = []
    monkeypatch.setattr(language_review, "ask_yes_no", lambda question: asked.append(question) or type_now)
    typed = iter(["srp", ""])
    monkeypatch.setattr(questionary, "text", lambda *a, **k: type("Prompt", (), {"ask": lambda self: next(typed)})())

    language_review.fill_missing_languages()

    assert classic.language == "hbs"  # the site's Croatian, under the country-and-year rule
    assert len(asked) == 1
    if type_now:
        assert (waits.language, site_waits.language) == ("srp", "und")  # empty = later
    else:
        assert (waits.language, site_waits.language) == ("und", "und")


def test_youtubes_audio_language_goes_to_the_review_after_the_sites(session, monkeypatch, youtube):
    kult, gibonni = Artist(name="Kult"), Artist(name="Gibonni", origin="Croatia - Dalmatia - Split")
    session.add_all([Song(title="Known", artist=kult, language="pol")])
    arahja = Song(title="Arahja", artist=kult, language="und", youtube_video_id="v1")
    site_knows = Song(title="Away", artist=kult, youtube_video_id="v2")
    croatian = Song(title="Zlatne godine", artist=gibonni, year=1989, youtube_video_id="v3")
    session.add_all([arahja, site_knows, croatian])
    session.flush()
    youtube.codes = {"v1": "pl", "v2": "en", "v3": "hr"}
    site = _module(lambda a, t: _result("eng", title="Away", artist="Kult") if t == "Away" else None)
    _fill_with(session, monkeypatch, {}, site)
    modules = language_review.load_discovery_modules(None) + [("youtube_language_fetcher", "Y", youtube.module)]
    monkeypatch.setattr(language_review, "load_discovery_modules", lambda kind: [] if kind == LYRICS else modules)
    shown = {}

    def checkbox(_question, choices):
        shown.update({choice.title: choice.checked for choice in choices})
        return type("Prompt", (), {"ask": lambda self: []})()
    monkeypatch.setattr(questionary, "checkbox", checkbox)

    language_review.fill_missing_languages()

    assert youtube.asked == [["v3", "v1", "v2"]]  # one request before the songs are asked (by artist)
    assert site_knows.language == "eng"  # the site before YouTube, and sure
    # never saved without the owner, the country-and-year rule applied to its "hr"
    assert shown == {"Kult - Arahja  ->  pol (Polish)  (youtube_language_fetcher; the artist: 1/1 songs)": True,
                     "Gibonni - Zlatne godine  ->  hbs (Serbo-Croatian)  (youtube_language_fetcher)": False}
    assert (arahja.language, croatian.language) == ("und", None)


# ==================== Covers (owner's rule, 2026-11-20) ====================

def _cover(session, original, artist, title, **fields):
    from utils.database import covers
    song = Song(title=title, artist=Artist(name=artist), language="und", **fields)
    session.add(song)
    covers.set_covered_artist([song], original.artist)
    session.flush()
    return song


def test_a_cover_singing_the_originals_words_takes_its_language(session):
    from utils.database.languages import original_language

    colic = Song(title="Juče još", artist=Artist(name="Zdravko Čolić"), year=1978, language="hbs")
    toto = Song(title="Africa", artist=Artist(name="Toto"), language="eng")
    hero = Song(title="Holding Out For A Hero", artist=Artist(name="Bonnie Tyler"), language="eng")
    session.add_all([colic, toto, hero])
    session.flush()
    ceka = _cover(session, colic, "Ceka", "Juce jos", year=2012)
    africa = _cover(session, toto, "UkrTrashDub", "Африка", covered_title="Africa")
    vitr = _cover(session, hero, "Lucie Vondráčková", "Vítr", covered_title="Holding Out for a Hero")
    marked = _cover(session, toto, "Someone", "Africa", cover_translated=1)
    assert original_language(ceka) == "hbs"
    # not marked yet, but its title is in another script / not the original's
    assert original_language(africa) is original_language(vitr) is None
    assert original_language(marked) is None


def test_the_yugoslav_rule_goes_by_the_originals_year_and_artist(session):
    from utils.database.languages import words_basis

    colic = Song(title="Juče još", artist=Artist(name="Zdravko Čolić", origin="Serbia"), year=1978)
    other = Song(title="Druga", artist=colic.artist, language="hbs")
    session.add_all([colic, other])
    session.flush()
    ceka = _cover(session, colic, "Ceka", "Juce jos", year=2012)
    assert words_basis(ceka) == (1978, "Serbia", ["hbs"])
    ceka.cover_translated = 1
    assert words_basis(ceka) == (2012, None, [])


def test_fill_missing_languages_saves_the_originals_language_first(session, monkeypatch):
    colic = Song(title="Juče još", artist=Artist(name="Zdravko Čolić"), year=1978, language="hbs")
    session.add(colic)
    session.flush()
    ceka = _cover(session, colic, "Ceka", "Juce jos", year=2012)
    lyrics = _module(lambda a, t: _result("hrv", 1.0, from_song=True), local=True)
    _fill_with(session, monkeypatch, {})
    monkeypatch.setattr(language_review, "load_discovery_modules", lambda kind: [("stored_lyrics_fetcher", "L", lyrics)])

    assert language_review.fill_missing_languages() == 1
    assert ceka.language == "hbs" and not lyrics.calls  # no module asked


def test_a_version_takes_its_originals_language_before_any_module(session, monkeypatch):
    # "Imagine Dragons - Thunder (1LIVE Session)" (#39445, live, version of
    # #1151 "eng") was left "und" (2026-12-16)
    from utils.database.languages import original_language
    thunder = Song(title="Thunder", artist=Artist(name="Imagine Dragons"), language="eng")
    session.add(thunder)
    session.flush()
    live = Song(title="Thunder", artist=thunder.artist, language="und", version_kind="live",
                version_label="1LIVE Session", version_of=thunder.id)
    # A translated cover's live take sings the translation, whatever the covered original's
    toto = Song(title="Africa", artist=Artist(name="Toto"), language="eng")
    session.add_all([live, toto])
    session.flush()
    translated = _cover(session, toto, "Someone", "Africa", cover_translated=1)
    translated.language = "pol"
    its_live = Song(title="Africa", artist=translated.artist, language="und", version_kind="live",
                    version_of=translated.id)
    session.add(its_live)
    session.flush()
    lyrics = _module(lambda a, t: _result("deu", 1.0, from_song=True), local=True)
    _fill_with(session, monkeypatch, {})
    monkeypatch.setattr(language_review, "load_discovery_modules", lambda kind: [("stored_lyrics_fetcher", "L", lyrics)])

    assert original_language(translated) is None  # still never its original's
    assert language_review.fill_missing_languages() == 2
    assert (live.language, its_live.language) == ("eng", "pol") and not lyrics.calls


def test_a_cover_waiting_for_an_origin_names_the_covered_artist(session, monkeypatch, capsys):
    # Nipplepeople - Frka (2015) was listed as "artist's origin isn't known"
    # while Nipplepeople is from Zagreb: it's a cover of Zdenka Kovačiček,
    # whose origin the rule goes by and which music.db doesn't have
    from utils.database.languages import words_artist
    original = Song(title="Frka", artist=Artist(name="Zdenka Kovačiček"))
    session.add(original)
    session.flush()
    frka = _cover(session, original, "Nipplepeople", "Frka", year=2015)
    frka.artist.origin = "Croatia - Zagreb"
    session.delete(original)  # the original isn't in music.db, only its artist
    session.flush()
    assert words_artist(frka) is frka.covered_artist
    from types import SimpleNamespace
    match = SimpleNamespace(result=_result("hrv", 1.0, from_song=True))
    monkeypatch.setattr(language_review, "ask_yes_no", lambda *a, **k: False)

    language_review._ask_undecided([(frka, match)])

    assert "a cover of Zdenka Kovačiček, whose origin isn't known" in capsys.readouterr().out


def test_lyrics_stored_as_instrumental_are_no_foreign_language(session, monkeypatch):
    # M83 - "*", 2026-12-24: asked about as a language the artist never sings, and the question's
    # label had no confidence to show - every run with such a song failed and marked nothing
    m83 = Artist(name="M83")
    song = Song(title="*", artist=m83, language="und")
    session.add_all([song] + [Song(title=f"Song {i}", artist=m83, language="eng") for i in range(6)])
    session.flush()
    _fill_with(session, monkeypatch, {song.id: _result("zxx", None, from_song=True)}, _module())

    with prompts.unattended():
        language_review.fill_missing_languages()
    assert song.language == "zxx"


def test_unattended_the_stored_lyrics_of_every_song_are_read_first(session, monkeypatch, capsys):
    # Owner, 2026-12-24: 20,000 songs with stored lyrics waited for their turn
    # at max-songs-per-fetch a run; the sites keep that limit
    kult = Artist(name="Kult")
    songs = [Song(title=f"Song {i}", artist=kult, language="und") for i in range(6)]
    session.add_all(songs)
    session.flush()
    read = []

    def reading(artist, title, songs=None):
        read.append(songs[0].id)
        return _result("pol", 0.99, from_song=True) if songs[0].id <= known else None
    known = songs[2].id
    site = _module()
    _fill_with(session, monkeypatch, {}, site)
    modules = language_review.load_discovery_modules(None)
    modules[0][2].get_language = reading
    monkeypatch.setattr(language_review, "load_max_songs_per_fetch", lambda: 1)

    with prompts.unattended():
        assert language_review.fill_missing_languages() == 3
    assert [song.language for song in songs] == ["pol"] * 3 + ["und"] * 3
    assert len(site.calls) == 1  # one song's turn at the sites
    assert "Read the stored lyrics of 6 song(s): 3 got a language." in capsys.readouterr().out
    assert done_checks.done_ids("lyrics_language", session=session) == {song.id for song in songs[3:]}

    read.clear()
    with prompts.unattended():
        language_review.fill_missing_languages()
    assert len(read) == 1  # only the song whose turn it is at the sites, not all again
