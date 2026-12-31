"""Versions (songs.version_kind / version_label / version_of, migration 0022;
utils/common/version_names.py, utils/database/versions.py)."""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import menu.main_menu  # noqa: F401 - import order, see AGENTS.md
from utils.common.cover_names import title_with_cover
from utils.common.version_names import read_version, title_with_version, video_names_version, video_version
from utils.database import song_references as sr
from utils.database import versions
from utils.database.datatables import Artist, Base, Song
from utils.database.song_duplicates import find_duplicate_groups, merge_songs
from utils.database.song_kinds import songs_for_entry
from utils.discoveries.import_engine import create_song_entry, find_existing_song, find_song_loosely


@pytest.mark.parametrize("title, expected", [
    ("Boję się (Live)", ("Boję się", "live", None)),
    ("Werewolf (live)", ("Werewolf", "live", None)),
    ("Recover (Cid Rim Remix)", ("Recover", "remix", "Cid Rim Remix")),
    ("Matylda (na żywo, akustycznie)", ("Matylda", "live", "na żywo, akustycznie")),
    ("Spider and the Fly (acoustic)", ("Spider and the Fly", "acoustic", None)),
    ("Engel (extended version)", ("Engel", "extended", "extended version")),
    ("Moon Over The Castle [Extended Orchestral Version]", ("Moon Over The Castle", "extended",
                                                           "Extended Orchestral Version")),
    ("I'm Gonna Change (Demo)", ("I'm Gonna Change", "demo", None)),
    ("Crazy in Love (URM version)", ("Crazy in Love", "other", "URM version")),
    ("Song - Acoustic Version", ("Song", "acoustic", "Acoustic Version")),
    ("Song (Live) (Remastered 2011)", ("Song (Remastered 2011)", "live", None)),
    # A contest's or a radio's performance, the shortest dashed suffix naming one
    ("I Love Belarus - Eurovision Song Contest 2011 - BBC One",
     ("I Love Belarus", "live", "Eurovision Song Contest 2011 - BBC One")),
    ("Crazy In Love (BBC Session)", ("Crazy In Love", "live", "BBC Session")),
    ("Lose Control - The Village Sessions", ("Lose Control", "live", "The Village Sessions")),
    ("Song - Part 2 - Live", ("Song - Part 2", "live", None)),
    # Sung along to: the original's words, not an instrumental's none
    ("Zanim zrozumiesz (Karaoke)", ("Zanim zrozumiesz", "karaoke", None)),
    ("Song (Karaoke Instrumental)", ("Song", "karaoke", "Karaoke Instrumental")),
    # Unbracketed, credited "by": Persephone's Bees' song #7774 stayed a plain song
    ("Nice Day remix by Chris Cox", ("Nice Day", "remix", "remix by Chris Cox")),
    # The catalog's other languages: #9250 stayed a plain song (2026-12-03)
    ("Pieno Fabrikėlis (akustinė versija)", ("Pieno Fabrikėlis", "acoustic", "akustinė versija")),
    ("plaukti nemoku (gyvai)", ("plaukti nemoku", "live", "gyvai")),
    ("Зірочка (наживо на розмінованому полі)", ("Зірочка", "live", "наживо на розмінованому полі")),
    ("Song (Концертная версия)", ("Song", "live", "Концертная версия")),
    ("Song (Акустична версія)", ("Song", "acoustic", "Акустична версія")),
    ("Song (uživo)", ("Song", "live", "uživo")),
    ("Song (Akustická verze)", ("Song", "acoustic", "Akustická verze")),
    ("Song - Akustik", ("Song", "acoustic", "Akustik")),
    ("Song (versión acústica)", ("Song", "acoustic", "versión acústica")),
    ("Barbie Girl (Srpska verzija)", ("Barbie Girl", "other", "Srpska verzija")),
    # An arrangement: another recording, of no kind of its own
    ("Jeigu Aš Būčiau Vyras (T. Stirnos aranžuotė)", ("Jeigu Aš Būčiau Vyras", "other", "T. Stirnos aranžuotė")),
    ("Besaid (Harp Arrangement)", ("Besaid", "other", "Harp Arrangement")),
    # Another mix of the recording: Akira Yamaoka's 281 s "I Want Love (Studio
    # Mix)" next to the 166 s soundtrack track (2026-12-20)
    ("I Want Love (Studio Mix)", ("I Want Love", "remix", "Studio Mix")),
    # Mad Professor's, matched to the studio song (2026-12-24)
    ("Inertia Creeps (Floating On Dubwise)", ("Inertia Creeps", "remix", "Floating On Dubwise")),
    ("Song (Club Mix)", ("Song", "remix", "Club Mix")),
    # "ver." is "version" (2026-12-25); a "UK Mix" is a mix of its own
    ("CIRCUS (Korean Ver.)", ("CIRCUS", "other", "Korean Ver.")),
    ("BLUE [short ver.]", ("BLUE", "other", "short ver.")),
    ("Song (UK Mix)", ("Song", "remix", "UK Mix")),
    ("Song (German Single Version)", ("Song", "other", "German Single Version")),
    # Takes left off the record, before "sessions" and "mix" (2026-12-26)
    ("Dreams (Sessions, Roughs & Outtakes)", ("Dreams", "other", "Sessions, Roughs & Outtakes")),
    ("Song (Outtake)", ("Song", "other", "Outtake")),
    ("Song (Rough Mix)", ("Song", "other", "Rough Mix")),
    ("Song (Rough)", ("Song", "other", "Rough")),
    ("Song (Studio Sessions)", ("Song", "live", "Studio Sessions")),
    # 2026-12-31
    ("Get Back (Deepshader's Reconstruction)", ("Get Back", "remix", "Deepshader's Reconstruction")),
    ("Rattle (High Tone)", ("Rattle", "remix", "High Tone")),
    ("Plastic Love (Night Tempo 100% Pure Remastered)", ("Plastic Love", "remix", "Night Tempo 100% Pure Remastered")),
    ("Visions of Gideon (8D audio & rain sounds)", ("Visions of Gideon", "other", "8D audio & rain sounds")),
])
def test_read_version(title, expected):
    reading = read_version(title)
    assert (reading.title, reading.kind, reading.label) == expected


@pytest.mark.parametrize("title", [
    "Dziwny jest ten świat (Bonus track)", "Song (Radio Edit)", "Song (Album Version)", "Song (2015 Remastered)",
    "Town Theme 3 (Original version)", "Teenage Dirtbag - Explicit Album Version", "Twinz (Deep Cover ’98)",
    "Mix Tape", "Rasputin (Boney M cover - acoustic / live)", "Song (feat. Live)", "(Live)", None,
    # "Radio Version" names the release: nothing left of it is read as a marker
    "Dreamland - One and One - Radio Version",
    # A name before an unbracketed "remix" can't be told from the title; a
    # language alone names no kind of version (#1093, the owner's to decide)
    "Hip Hop remix", "HELIKOPTER Remix", "Remix by Someone", "Nice Day (Russian)",
    # A marker's word as the whole title: Emkej in muzičari's "Akustično", Бумбокс's "Концерти"
    "Akustično", "Концерти",
    # The release's own recording: a studio version, a clean / censored one, the album's / radio's mix
    "Song (Studio Version)", "Song (Studio)", "Song (Squeaky Clean Version)", "Song (Censored)",
    "Song (Album Mix)", "Song (Radio Mix)", "Song (Original Mix)", "Song (Single Mix)",
    "Last Rhythm (Original Club Mix)",
    "Dance with Somebody (UK Radio Edit)", "Song (US Album Version)", "Song (European Single Edit)",
    "Volverte a ver", "Nada a Ver",
    "GFRIEND - Rough", "I'm Finding It Rough", "Romeo & Juliet [If Love Be Rough]",
])
def test_not_a_version(title):
    assert read_version(title) is None


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    sr.register_song_reference_sync(factory)
    with factory() as db:
        yield db


def _song(session, artist, title, **fields):
    row = session.query(Artist).filter_by(name=artist).first() or Artist(name=artist)
    song = Song(title=title, artist=row, **fields)
    session.add(song)
    session.flush()
    return song


def test_proposal_marks_the_version_of_its_original(session):
    original = _song(session, "Nosowska", "Boję się")
    live = _song(session, "Nosowska", "Boję się (Live)")
    remix = _song(session, "Husky", "Iskrzy Iskrzy! (Agim Remix)")
    proposals = versions.find_versions(session)
    assert [(p.song, p.original, p.certain) for p in proposals] == [(remix, None, True), (live, original, True)]
    for proposal in proposals:
        versions.apply_version_proposal(session, proposal)
    assert (live.title, live.version_kind, live.version_label, live.original) == ("Boję się", "live", None, original)
    assert title_with_version(live) == "Boję się (Live)"
    assert title_with_version(remix) == "Iskrzy Iskrzy! (Agim Remix)"
    assert title_with_cover(live) == "Boję się (Live)"
    assert versions.find_versions(session) == []
    assert versions.versions_of(session, original) == [live]
    assert versions.versions_of(session, live) == [original]


def test_a_plain_version_marker_is_offered_unticked(session):
    _song(session, "Beyoncé", "Crazy in Love (URM version)")
    assert [p.certain for p in versions.find_versions(session)] == [False]


def test_a_new_version_finds_its_original_spelt_with_and_for_the_ampersand(session):
    # 2026-12-17: Michael Kiwanuka's "Love & Hate (Live In Session At RAK
    # Studios / 2016)" was added as a live "Love & Hate" with version_of NULL,
    # his #1263 "Love and Hate" beside it
    original = _song(session, "Michael Kiwanuka", "Love and Hate")
    live = _song(session, "Michael Kiwanuka", "Love & Hate (Live In Session At RAK Studios / 2016)")
    versions.mark_new_song_version(session, live)
    assert (live.title, live.version_kind, live.version_of) == ("Love & Hate", "live", original.id)


def test_a_version_points_at_the_original_never_at_another_version(session):
    original = _song(session, "A", "Song")
    live = _song(session, "A", "Song", version_kind="live")
    versions.set_version([live], "live", None, original)
    acoustic = _song(session, "A", "Song", version_kind="acoustic")
    versions.set_version([acoustic], "acoustic", "Live Acoustic", live)
    assert acoustic.version_of == original.id
    with pytest.raises(ValueError):
        versions.set_version([original], "live", None, original)
    with pytest.raises(ValueError):
        versions.set_version([original], "bonus")
    versions.set_version([acoustic], None, "ignored", original)
    assert (acoustic.version_kind, acoustic.version_label, acoustic.version_of) == (None, None, None)


def test_matching_keeps_versions_and_originals_apart(session):
    original = _song(session, "Nosowska", "Boję się")
    live = _song(session, "Nosowska", "Boję się", version_kind="live", version_of=original.id)
    legacy = _song(session, "Nosowska", "Zanim (Live)")
    songs = [original, live, legacy]
    assert songs_for_entry(songs, "Boję się") == [original, legacy]
    assert songs_for_entry(songs, "Boję się (Live)") == [live, legacy]
    assert songs_for_entry(songs, "Boję się (Acoustic)") == []
    assert find_existing_song("Boję się (Live)", songs) is live
    assert find_existing_song("Boję się", songs) is original
    assert find_song_loosely("Boję się (Live) (Official Video)", songs) is live
    assert find_existing_song("Zanim (Live)", songs) is legacy


@pytest.mark.parametrize("marker", [
    "запіс з анлайн-канцэрта «Муры»", "анлайн-канцэрт «Муры», 27.05.2021",  # Belarusian
    "запись с концерта", "запис з концерту, 2021", "zapis koncertu", "nagranie z koncertu 2021"])
def test_a_concert_recording_isnt_the_plain_song(session, marker):
    # 2026-12-29: Вольны хор's plain "Пагоня" was taken for the concert recording
    from utils.common.sanitize import SOURCE_REQUEST, sanitize_metadata
    from utils.common.song_entry import SongEntry
    title = f"Пагоня ({marker})"
    plain = _song(session, "Вольны хор", "Пагоня")
    entry = sanitize_metadata(SongEntry({"artist_name": "Вольны хор", "title": title}), SOURCE_REQUEST)
    assert read_version(entry.title).kind == "live"
    assert find_existing_song(entry.title, [plain]) is find_song_loosely(entry.title, [plain]) is None

    concert = _song(session, "Вольны хор", entry.title)
    versions.mark_new_song_version(session, concert)
    assert (concert.title, concert.version_kind, concert.version_label) == ("Пагоня", "live", marker)
    assert find_existing_song("Пагоня", [concert]) is None
    assert find_song_loosely("Пагоня", [concert]) is None
    assert find_song_loosely("Пагоня", [concert, plain]) is plain
    assert find_song_loosely(entry.title, [plain, concert]) is concert


def test_the_same_marker_is_tried_first(session):
    remix = _song(session, "A", "Song", version_kind="remix", version_label="X Remix")
    other = _song(session, "A", "Song", version_kind="remix", version_label="Y Remix")
    assert songs_for_entry([remix, other], "Song (Y Remix)") == [other, remix]
    assert find_existing_song("Song (Y Remix)", [remix, other]) is other


def test_a_marker_run_on_without_a_bracket_names_that_version(session):
    original = _song(session, "Brodka", "Dancing Shoes")
    remix = _song(session, "Brodka", "Dancing Shoes", version_kind="remix", version_label="Kamp! remix",
                  version_of=original.id)
    songs = [original, remix]
    # Never the plain song it starts with, a year between them too (2026-12-18:
    # "... Like Mine 1976 Extended Meow Mix" was offered the plain song)
    assert songs_for_entry(songs, "Dancing Shoes KAMP! REMIX") == [remix]
    assert songs_for_entry(songs, "Dancing Shoes 2011 KAMP! REMIX") == [remix]
    assert find_existing_song("Dancing Shoes KAMP! REMIX", songs) is remix
    assert find_existing_song("Dancing Shoes Remix", songs) is None
    assert songs_for_entry(songs, "Dancing Shoes") == [original]


def test_a_plain_version_marker_narrows_nothing(session):
    bach = _song(session, "Bach", "Toccata")
    urm = _song(session, "Bach", "Toccata", version_kind="other", version_label="URM version")
    live = _song(session, "Bach", "Toccata", version_kind="live")
    assert songs_for_entry([bach, urm, live], "Toccata (Best Version Ever)") == [bach]
    assert songs_for_entry([bach, urm, live], "Toccata (URM version)") == [urm, bach]
    song = create_song_entry({"title": "Fugue (Best Version Ever)"}, bach.artist, session)
    assert (song.title, song.version_kind) == ("Fugue (Best Version Ever)", None)


def test_a_genre_version_is_kept_apart_from_the_original(session):
    # A song request "Heart Of Glass (Disco Version)" was settled as the plain song
    original = _song(session, "Blondie", "Heart of Glass")
    assert songs_for_entry([original], "Heart Of Glass (Disco Version)") == []
    assert find_existing_song("Heart Of Glass (Disco Version)", [original]) is None
    song = create_song_entry({"title": "Heart Of Glass (Disco Version)"}, original.artist, session)
    assert (song.title, song.version_kind, song.version_label, song.version_of) == (
        "Heart Of Glass", "other", "Disco Version", original.id)
    assert songs_for_entry([original, song], "Heart of Glass (wersja disco)") == [song]


def test_an_arrangement_is_kept_apart_from_the_original(session):
    # An album tracklist's "Jeigu Aš Būčiau Vyras (T. Stirnos aranžuotė)" was taken for
    # the plain song #9214 (a similar title), 2026-12-03
    original = _song(session, "Liūdni slibinai", "Jeigu Aš Būčiau Vyras")
    title = "Jeigu Aš Būčiau Vyras (T. Stirnos aranžuotė)"
    assert songs_for_entry([original], title) == []
    song = create_song_entry({"title": title}, original.artist, session)
    assert (song.title, song.version_kind, song.version_label, song.version_of) == (
        "Jeigu Aš Būčiau Vyras", "other", "T. Stirnos aranžuotė", original.id)
    assert find_existing_song(title, [original, song]) is song
    # A plain "version" in another language still narrows nothing
    assert songs_for_entry([original], "Jeigu Aš Būčiau Vyras (nauja versija)") == [original]


def test_an_outtake_is_kept_apart_from_the_original(session):
    original = _song(session, "Fleetwood Mac", "Dreams")
    assert songs_for_entry([original], "Dreams (Outtake)") == []
    assert songs_for_entry([original], "Dreams (Rough Mix)") == []


def test_a_new_song_gets_its_version_and_original(session):
    original = _song(session, "Krzysztof Zalewski", "Dziwny jest ten świat")
    live = create_song_entry({"title": "Dziwny jest ten świat (Live)"}, original.artist, session)
    assert (live.title, live.version_kind, live.version_of) == ("Dziwny jest ten świat", "live", original.id)
    remix = create_song_entry({"title": "Nowa (Remix)"}, original.artist, session)
    assert (remix.title, remix.version_kind, remix.version_of) == ("Nowa", "remix", None)


def test_duplicates_tell_a_version_from_its_original(session):
    original = _song(session, "A", "Song")
    _song(session, "A", "Song", version_kind="live", version_of=original.id)
    assert find_duplicate_groups(session) == []
    legacy = _song(session, "A", "Song (Live)")
    groups = find_duplicate_groups(session)
    assert len(groups) == 1 and legacy in groups[0] and original not in groups[0]


def test_a_merge_moves_the_versions_and_a_deletion_drops_the_original(session):
    original = _song(session, "A", "Song")
    twin = _song(session, "A", "song")
    live = _song(session, "A", "Song", version_kind="live", version_of=twin.id)
    merge_songs(session, original, twin)
    session.flush()
    assert live.version_of == original.id
    session.delete(original)
    session.flush()
    assert live.version_of is None


def test_merging_a_marked_title_into_its_version_keeps_one_marker(session):
    version = _song(session, "A", "Song", version_kind="live")
    legacy = _song(session, "A", "Song (Live)")
    merge_songs(session, legacy, version)
    assert (legacy.title, legacy.version_kind) == ("Song", "live")
    assert title_with_version(legacy) == "Song (Live)"


def test_find_versions_looks_again_at_songs_new_words_read(session, monkeypatch):
    # #9250 "Pieno Fabrikėlis (akustinė versija)" was marked looked at before the
    # Lithuanian words came: the words changing forgets the songs they now read
    from utils.database import done_checks
    from utils.ui import prompts
    from utils.ui import version_review as review

    monkeypatch.setattr(review, "require_global_database_sessions", lambda: (session, None))
    monkeypatch.setattr(review, "submit_global_database_session", session.commit)
    original = _song(session, "Liūdni slibinai", "Pieno Fabrikėlis")
    acoustic = _song(session, "Liūdni slibinai", "Pieno Fabrikėlis (akustinė versija)")
    declined = _song(session, "Voo Voo", "Jesteś fajna kobieta (II wersja)")
    done_checks.mark_done("versions", [original.id, acoustic.id, declined.id], session=session)
    session.commit()

    def asked():
        session.commit()
        return [q.ids for q in done_checks.pending_questions("versions")]

    with prompts.unattended():  # nobody answers: the question waits for the owner
        review.review_versions()  # the first run with the words remembered
    # Marks from before can't tell a decline from a song read as nothing then
    assert asked() == [[acoustic.id], [declined.id]]
    assert {original.id} <= done_checks.done_ids("versions", session=session)

    done_checks.settle(done_checks.pending_questions("versions")[1], session=session)  # declined again
    session.commit()
    with prompts.unattended():
        review.review_versions()  # the same words: nothing looked at again
    assert asked() == [[acoustic.id]]

    monkeypatch.setattr(review, "READING_RULES", ("other words",))
    with prompts.unattended():
        review.review_versions()  # other words: every song read as a version asked again
    assert asked() == [[acoustic.id], [declined.id]]
    assert {original.id} <= done_checks.done_ids("versions", session=session)


def test_a_library_files_name_offers_the_version_the_title_doesnt_name(session, monkeypatch):
    # 2026-12-22: "KALEO - Backbone (LIVE at Breiðarmerkurjökull).mp3" was the studio "Backbone"
    from utils.database import done_checks
    from utils.ui import prompts
    from utils.ui import version_review as review

    monkeypatch.setattr(review, "require_global_database_sessions", lambda: (session, None))
    monkeypatch.setattr(review, "submit_global_database_session", session.commit)
    live = _song(session, "Kaleo", "Backbone")
    studio = _song(session, "The Pau", "Kretyni")
    both = _song(session, "Yacht", "Psychic City")
    marked = _song(session, "CocoRosie", "Werewolf", version_kind="live")
    whole = _song(session, "Linkin Park", "Session")
    names = {live.id: ["KALEO - Backbone (LIVE at Breiðarmerkurjökull)"], studio.id: ["The Pau - Kretyni"],
             both.id: ["Yacht - Psychic City (Classixx Remix)", "Yacht - Psychic City"],  # its plain file too
             marked.id: ["CocoRosie - Werewolf (live)"],
             whole.id: ["Linkin Park - Session"]}  # the title itself
    monkeypatch.setattr(review, "song_file_names", lambda: names)
    done_checks.mark_done("versions", list(names), session=session)  # their titles looked at long ago
    session.commit()

    def run():
        with prompts.unattended():
            review.review_versions()
        session.commit()
        return [q.ids for q in done_checks.pending_questions("versions")]

    assert run() == [[live.id]] and live.version_kind is None  # nothing unattended takes it
    [question] = done_checks.pending_questions("versions")
    assert question.rule is None
    assert question.proposals[0][1] == {"kind": "live", "label": "LIVE at Breiðarmerkurjökull", "title": "Backbone",
                                        "original": None}
    assert run() == [[live.id]]  # asked once
    done_checks.settle(question, session=session)
    session.commit()
    assert run() == []  # declined: not again
    done_checks.forget([live.id], step="versions", session=session)  # "again" in the pending questions
    session.commit()
    assert run() == [[live.id]]


@pytest.mark.parametrize("title, label", [
    ("Myslovitz - Wszystkie Narkotyki Świata - NOWOŚĆ 2021 -  Forty Kleparz 04.07.2021", "04.07.2021"),
    ("Song 2021-07-04 Warszawa", "2021-07-04"),
    ("Song (Live at Wembley)", "Live at Wembley"),
])
def test_a_video_title_with_a_concerts_date_reads_as_live(title, label):
    # 2026-12-15: a fan's concert upload had no "live" in its title
    reading = video_version(title)
    assert (reading.kind, reading.label) == ("live", label)
    assert video_names_version(title, "live")


@pytest.mark.parametrize("title", ["04.07.2021", "Song 2021", "Song (Official Audio)", "Song 12:04.07.2021"])
def test_a_video_title_without_a_date_after_a_name_isnt_live(title):
    assert video_version(title) is None
    assert read_version("Song - Forty Kleparz 04.07.2021") is None  # the catalog's rule unchanged
