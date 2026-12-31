import os

import pytest
import sys

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, REPO_ROOT)
sys.path.insert(0, os.path.join(REPO_ROOT, "src"))

from utils.discoveries.discovery_modules import music_brainz_fetcher
from utils.discoveries.discovery_modules.music_brainz_fetcher import _pick_release, get_album_name


def _release(title, primary_type, date=None, secondary_types=()):
    release = {"title": title, "release-group": {"primary-type": primary_type,
                                                 "secondary-type-list": list(secondary_types)}}
    if date:
        release["date"] = date
    return release


def _recording(title, releases):
    return {"title": title, "artist-credit": [{"artist": {"name": "The Rare Occasions"}}],
            "release-list": releases}


# Real MusicBrainz search result for "The Rare Occasions - Notion", trimmed:
# the compilations and the later singles come before the EP the song came out on.
NOTION_RECORDINGS = [
    _recording("Notion", [
        _release("Viral Rock Hits", "Album", "2023-03-24", ["Compilation"]),
        _release("Indie/Rock Playlist: December 2016", "Other", "2016-12-16", ["Compilation"]),
        _release("Notion (Cinematic)", "Single"),
        _release("Notion", "Single", "2021-12-02"),
        _release("Rock Summer", "Album", "2022-06-10", ["Compilation"]),
        _release("Futureproof", "EP", "2016-08-05"),
    ]),
    _recording("Notion (Acoustic)", [_release("Notion", "Single", "2021-12-02")]),
]


def test_ep_beats_earlier_listed_singles_when_there_is_no_album():
    title, recording = _pick_release(NOTION_RECORDINGS)
    assert title == "Futureproof"
    assert recording["title"] == "Notion"


def test_studio_album_still_wins_over_ep():
    recordings = [_recording("Song", [
        _release("Early Days", "EP", "2010-01-01"),
        _release("Into the Night", "Album", "2012-01-01"),
    ])]
    assert _pick_release(recordings)[0] == "Into the Night"


def test_earliest_single_wins_and_undated_goes_last():
    recordings = [_recording("Song", [
        _release("Song (Remastered)", "Single"),
        _release("Song (Live Version)", "Single", "2019"),
        _release("Song", "Single", "2015-05"),
    ])]
    assert _pick_release(recordings)[0] == "Song"


def test_release_group_without_a_type_is_not_a_songs_album():
    # Real result for "Deep Blue Something - Breakfast at Tiffanys": the search
    # hit's only release is a radio station's compilation nobody typed.
    untyped = {"title": "Radio Woodstock 100.1 WDST 25th Anniversary - Disc 2",
               "release-group": {"title": "Radio Woodstock 100.1 WDST 25th Anniversary - Disc 2"}}
    assert _pick_release([_recording("Breakfast at Tiffanys", [untyped])]) == (None, None)


def test_later_recording_cannot_outrank_the_first_ones_releases():
    # An acoustic version's earlier EP shouldn't replace the main recording's single.
    recordings = [
        _recording("Song", [_release("Song", "Single", "2020-01-01")]),
        _recording("Song (Acoustic)", [_release("Acoustic Sessions", "EP", "2018-01-01")]),
    ]
    assert _pick_release(recordings)[0] == "Song"


def test_only_compilations_gives_nothing():
    recordings = [_recording("Song", [_release("Hits 2020", "Album", "2020", ["Compilation"])])]
    assert _pick_release(recordings) == (None, None)


def test_get_album_name_returns_the_ep(monkeypatch):
    monkeypatch.setattr(music_brainz_fetcher.musicbrainzngs, "search_recordings",
                        lambda query, limit: {"recording-list": NOTION_RECORDINGS})
    monkeypatch.setattr(music_brainz_fetcher, "check_spelling", lambda artist, song: {"found": False})
    monkeypatch.setattr(music_brainz_fetcher.time, "sleep", lambda seconds: None)

    result = get_album_name("The Rare Occasions", "Notion")

    assert result.album == "Futureproof"
    assert result.matched_title == "Notion"


def test_get_album_name_sleeps_its_own_delay_once(monkeypatch):
    # DSC-03: the second (spell-checked) pass called itself without delay=,
    # so it always slept the default 1.0 s
    monkeypatch.setattr(music_brainz_fetcher.musicbrainzngs, "search_recordings",
                        lambda query, limit: {"recording-list": NOTION_RECORDINGS})
    monkeypatch.setattr(music_brainz_fetcher, "check_spelling", lambda artist, song: {"found": False})
    slept = []
    monkeypatch.setattr(music_brainz_fetcher.time, "sleep", slept.append)

    assert get_album_name("The Rare Occasions", "Notion", delay=0.25).album == "Futureproof"
    assert slept == [0.25]


def _counting_search(monkeypatch, results_for):
    """search_recordings() answering by the queried title; returns the list of
    (query, limit) calls and check_spelling() calls."""
    searches, spell_checks = [], []

    def search(query, limit):
        searches.append((query, limit))
        return {"recording-list": next((r for title, r in results_for.items() if f'recording:"{title}"' in query), [])}
    monkeypatch.setattr(music_brainz_fetcher.musicbrainzngs, "search_recordings", search)
    monkeypatch.setattr(music_brainz_fetcher.time, "sleep", lambda seconds: None)
    return searches, spell_checks


def test_get_album_name_takes_the_first_hit_without_a_spell_check(monkeypatch):
    # DSC-12: a hit was thrown away and searched again after check_spelling() -
    # at least three MusicBrainz requests for every album found
    searches, spell_checks = _counting_search(monkeypatch, {"Notion": NOTION_RECORDINGS})
    monkeypatch.setattr(music_brainz_fetcher, "check_spelling",
                        lambda artist, song: spell_checks.append(song) or {"found": False})

    assert get_album_name("The Rare Occasions", "Notion").album == "Futureproof"
    # (an EP: the search on official albums only can't settle it)
    assert [limit for _, limit in searches] == [100, 25]
    assert spell_checks == []


def test_get_album_name_tries_the_corrected_spelling_only_when_nothing_was_found(monkeypatch):
    # DSC-12: a miss never got a spell check at all
    searches, spell_checks = _counting_search(monkeypatch, {"Notion": NOTION_RECORDINGS})
    monkeypatch.setattr(music_brainz_fetcher, "check_spelling", lambda artist, song: spell_checks.append(song) or {
        "found": True, "corrected_artist": "The Rare Occasions", "corrected_title": "Notion"})

    result = get_album_name("The Rare Ocasions", "Notoin")

    assert result.album == "Futureproof"
    assert spell_checks == ["Notoin"]
    # Fewer than 25 hits are all there is: no search without the live ones
    assert [limit for _, limit in searches] == [100, 25, 100, 25]
    assert 'recording:"Notion"' in searches[-1][0]


def test_get_album_name_does_not_search_again_when_the_spelling_is_already_right(monkeypatch):
    searches, spell_checks = _counting_search(monkeypatch, {})
    monkeypatch.setattr(music_brainz_fetcher, "check_spelling", lambda artist, song: spell_checks.append(song) or {
        "found": True, "corrected_artist": artist, "corrected_title": song})

    assert get_album_name("The Rare Occasions", "Unreleased Song") is None
    assert [limit for _, limit in searches] == [100, 25]
    assert spell_checks == ["Unreleased Song"]


def test_get_album_name_reports_the_queried_artist_among_several_credits(monkeypatch):
    # "El tango de Roxanne" is credited "Ewan McGregor + José Feliciano + Jacek Koman"; reporting
    # the first credit made the manager discard the result for José Feliciano.
    recording = {"title": "El tango de Roxanne",
                 "artist-credit": [{"artist": {"name": "Ewan McGregor"}}, " & ",
                                   {"artist": {"name": "José Feliciano"}}, " & ",
                                   {"artist": {"name": "Jacek Koman"}}],
                 "release-list": [_release("Moulin Rouge", "Album", "2001-05-08", ["Soundtrack"])]}
    monkeypatch.setattr(music_brainz_fetcher.musicbrainzngs, "search_recordings",
                        lambda query, limit: {"recording-list": [recording]})
    monkeypatch.setattr(music_brainz_fetcher, "check_spelling", lambda artist, song: {"found": False})
    monkeypatch.setattr(music_brainz_fetcher.time, "sleep", lambda seconds: None)

    result = get_album_name("José Feliciano", "El tango de Roxanne")

    assert result.album == "Moulin Rouge"
    assert result.matched_artist == "José Feliciano"


def test_album_title_comes_from_the_release_group_not_one_edition():
    # One edition of Low Roar's "0" is entered as "O" (letter) and comes first in the results
    edition = _release("O", "Album", "2014-08-05")
    edition["release-group"]["title"] = "0"
    recordings = [_recording("I'll Keep Coming", [edition])]
    assert _pick_release(recordings)[0] == "0"


def test_another_songs_single_is_not_this_songs_album():
    # "remix" is in the user's blacklist, so the album "Death By Rock and Roll Remix" drops out;
    # the singles "25" and "And So It Went" carry the song only as an extra track
    recordings = [_recording("Death by Rock and Roll", [
        _release("Death By Rock and Roll Remix", "Album", "2021-02-12"),
        _release("25", "Single", "2020-11-13"),
        _release("And So It Went", "Single", "2021-01-08"),
    ])]
    assert _pick_release(recordings) == (None, None)


def test_a_common_word_doesnt_drop_the_real_album():
    # "rock" in a title no longer blacklists it (COM-09): it's The Pretty Reckless' album
    recordings = [_recording("Death by Rock and Roll", [
        _release("Death By Rock and Roll", "Album", "2021-02-12"),
        _release("25", "Single", "2020-11-13"),
    ])]
    assert _pick_release(recordings)[0] == "Death By Rock and Roll"


def test_a_single_named_after_the_song_still_counts():
    recordings = [_recording("25", [_release("25", "Single", "2020-11-13")])]
    assert _pick_release(recordings)[0] == "25"


def test_blacklisted_album_the_artist_already_has_is_picked(monkeypatch):
    # "Death By Rock and Roll Remix" trips the user's "remix" blacklist entry; once the database
    # has it as The Pretty Reckless' album, it's that artist's real album again
    from utils.database import albums
    monkeypatch.setattr(albums, "artist_has_album",
                        lambda artist_name, title: artist_name == "The Pretty Reckless"
                        and title == "Death By Rock and Roll Remix")
    recordings = [_recording("Death by Rock and Roll", [
        _release("Death By Rock and Roll Remix", "Album", "2021-02-12"),
        _release("25", "Single", "2020-11-13"),
    ])]
    assert _pick_release(recordings, "The Pretty Reckless")[0] == "Death By Rock and Roll Remix"
    assert _pick_release(recordings)[0] is None


LEANN_RIMES, DIDO = "a5a8bd8a-leann-rimes", "f3c06d7c-dido"
from config.constants import MUSICBRAINZ_VARIOUS_ARTISTS_ID as VARIOUS_ARTISTS


def _credit(*artists):
    return [{"artist": {"id": artist_id, "name": name}} for artist_id, name in artists]


def _by(release, *artists):
    release["artist-credit"] = _credit(*artists)
    return release


def test_another_artists_album_is_not_the_songs_album():
    # An Australian edition of Dido's "No Angel" has four LeAnn Rimes songs appended; it's Dido's album
    recording = {"title": "Can’t Fight the Moonlight", "artist-credit": _credit((LEANN_RIMES, "LeAnn Rimes")),
                 "release-list": [
                     _by(_release("No Angel", "Album"), (DIDO, "Dido")),
                     _by(_release("Twisted Angel", "Album", "2002"), (LEANN_RIMES, "LeAnn Rimes")),
                 ]}
    assert _pick_release([recording])[0] == "Twisted Angel"


def test_various_artists_album_and_a_co_artists_album_still_count():
    feliciano, mcgregor = ("feliciano-id", "José Feliciano"), ("mcgregor-id", "Ewan McGregor")
    soundtrack = {"title": "El tango de Roxanne", "artist-credit": _credit(mcgregor, feliciano),
                  "release-list": [_by(_release("Moulin Rouge", "Album", "2001", ["Soundtrack"]),
                                       (VARIOUS_ARTISTS, "Various Artists"))]}
    assert _pick_release([soundtrack])[0] == "Moulin Rouge"

    # Real result for "Daan - Housewife", trimmed: a film soundtrack listed
    # before the artist's own album on the same recording
    daan = ("daan-id", "Daan")
    housewife = {"title": "Housewife", "artist-credit": _credit(daan),
                 "release-list": [_by(_release("Windkracht 10 Soundtrack", "Album", None, ["Soundtrack"]),
                                      (VARIOUS_ARTISTS, "Various Artists")),
                                  _release("Housewife", "Single", "2004-05-19"),
                                  _release("Victory", "Album", "2004-11-29")]}
    assert _pick_release([housewife])[0] == "Victory"

    # The release artist is one of the recording's artists, not the queried one
    duet = {"title": "Duet", "artist-credit": _credit(mcgregor, feliciano),
            "release-list": [_by(_release("McGregor Sings", "Album", "2003"), mcgregor)]}
    assert _pick_release([duet])[0] == "McGregor Sings"


def test_quotes_and_backslashes_in_names_are_escaped_in_the_query(monkeypatch):
    # DSC-07: titles were put between quotes unescaped - 'Blue Monday 12" Mix'
    # ended the phrase early and broke the Lucene query
    queries = []

    def search(query, limit):
        queries.append(query)
        return {"recording-list": []}
    monkeypatch.setattr(music_brainz_fetcher.musicbrainzngs, "search_recordings", search)
    monkeypatch.setattr(music_brainz_fetcher.musicbrainzngs, "search_release_groups",
                        lambda query, limit: queries.append(query) or {"release-group-list": []})
    monkeypatch.setattr(music_brainz_fetcher, "check_spelling", lambda artist, song: {"found": False})
    monkeypatch.setattr(music_brainz_fetcher.time, "sleep", lambda seconds: None)

    get_album_name('New "Order"', 'Blue Monday 12" Mix')
    music_brainz_fetcher.get_release_year("AC\\DC", 'Live "Wire"', is_single=False)

    assert queries[1] == 'recording:"Blue Monday 12\\" Mix" AND artist:"New \\"Order\\""'
    assert queries[-2:] == ['releasegroup:"Live \\"Wire\\"" AND artist:"AC\\\\DC"',
                           'release:"Live \\"Wire\\"" AND artist:"AC\\\\DC"']  # the various-artists fallback


def test_lucene_quote_is_shared_with_the_language_and_genre_lookups():
    from utils.common.musicbrainz_client import lucene_quote

    assert lucene_quote('a "b" \\c') == '"a \\"b\\" \\\\c"'
    assert music_brainz_fetcher.lucene_quote is lucene_quote


def _placed_release(title, primary_type, number, disc=1, medium_count=1, release_id="rel-1"):
    """A search-result release as MusicBrainz sends it: the medium-list holds
    only the searched track, with its number on that medium."""
    release = _release(title, primary_type, "2021-07-15")
    release.update({"id": release_id, "medium-count": medium_count,
                    "medium-list": [{"position": str(disc), "track-list": [{"number": number}]}]})
    return release


def _mock_search(monkeypatch, recordings):
    monkeypatch.setattr(music_brainz_fetcher.musicbrainzngs, "search_recordings",
                        lambda query, limit: {"recording-list": recordings})
    monkeypatch.setattr(music_brainz_fetcher, "check_spelling", lambda artist, song: {"found": False})
    monkeypatch.setattr(music_brainz_fetcher.time, "sleep", lambda seconds: None)


def test_get_album_name_reports_the_track_number_of_the_picked_release(monkeypatch):
    # Shaped like the real result for "Serial Experiments - Dust of Harmonies": track 7 of 26
    _mock_search(monkeypatch, [_recording("Dust Of Harmonies (REMASTERED)", [
        _placed_release("Lain: The Wired World (Remastered)", "Album", "7")])])

    result = get_album_name("The Rare Occasions", "Dust of Harmonies")

    assert result.album == "Lain: The Wired World (Remastered)"
    assert (result.track_number, result.disc_number) == (7, None)  # one disc: NULL = 1


def test_disc_number_only_on_a_release_of_several_discs_and_a_vinyl_side_is_no_number(monkeypatch):
    _mock_search(monkeypatch, [_recording("Notion", [_placed_release("Futureproof", "Album", "3", disc=2,
                                                                     medium_count=2)])])
    result = get_album_name("The Rare Occasions", "Notion")
    assert (result.track_number, result.disc_number) == (3, 2)

    _mock_search(monkeypatch, [_recording("Notion", [_placed_release("Futureproof", "Album", "A1")])])
    assert get_album_name("The Rare Occasions", "Notion").track_number is None


def test_tracklist_loads_only_when_asked_and_only_for_an_album_or_ep(monkeypatch):
    lookups = []

    def get_release_by_id(release_id, includes):
        lookups.append((release_id, includes))
        return {"release": {"artist-credit-phrase": "The Rare Occasions", "medium-list": [
            {"position": "1", "track-list": [
                {"number": "1", "position": "1", "recording": {"title": "Notion"}},
                {"number": "A2", "position": "2", "title": "Alright (Edit)",
                 "recording": {"title": "Alright", "artist-credit-phrase": "The Rare Occasions & Guest"}},
            ]},
            {"position": "2", "track-list": [{"number": "1", "position": "1", "recording": {"title": "Kinda"}}]},
        ]}}
    monkeypatch.setattr(music_brainz_fetcher.musicbrainzngs, "get_release_by_id", get_release_by_id)
    _mock_search(monkeypatch, [_recording("Notion", [_placed_release("Futureproof", "EP", "1",
                                                                     release_id="ep-id")])])

    result = get_album_name("The Rare Occasions", "Notion")
    assert lookups == []  # the search alone costs no tracklist request

    tracks = result.load_tracks()
    assert lookups == [("ep-id", ["recordings", "artist-credits"])]
    assert [(t.title, t.track_number, t.disc_number, t.artist) for t in tracks] == [
        ("Notion", 1, 1, "The Rare Occasions"),
        ("Alright (Edit)", 2, 1, "The Rare Occasions & Guest"),  # the track's own title, "A2" -> position
        ("Kinda", 1, 2, "The Rare Occasions"),
    ]

    # A single's other tracks aren't the album we want
    _mock_search(monkeypatch, [_recording("Notion", [_placed_release("Notion", "Single", "1")])])
    assert get_album_name("The Rare Occasions", "Notion").load_tracks is None


def test_a_failed_tracklist_request_gives_no_tracks(monkeypatch):
    def fail(release_id, includes):
        raise music_brainz_fetcher.musicbrainzngs.NetworkError("down")
    monkeypatch.setattr(music_brainz_fetcher.musicbrainzngs, "get_release_by_id", fail)
    _mock_search(monkeypatch, [_recording("Notion", [_placed_release("Futureproof", "Album", "1")])])

    assert get_album_name("The Rare Occasions", "Notion").load_tracks() == []


def test_a_singles_year_isnt_taken_from_someone_elses_release(monkeypatch):
    # DSC-46: the single's year had only the type filter; get_album_name() also refuses an edition
    # credited to another artist (Dido's "No Angel" with LeAnn Rimes songs appended)
    leann = [{"artist": {"id": "leann", "name": "LeAnn Rimes"}}]
    dido = [{"artist": {"id": "dido", "name": "Dido"}}]
    other = {**_release("No Angel", "Album", "1999-06-01"), "artist-credit": dido}
    own = {**_release("Can't Fight the Moonlight", "Single", "2000-10-24"), "artist-credit": leann}
    recording = {"title": "Can't Fight the Moonlight", "artist-credit": leann, "release-list": [other, own]}
    _mock_search(monkeypatch, [recording])

    result = music_brainz_fetcher.get_release_year("LeAnn Rimes", "Can't Fight the Moonlight", is_single=True)
    assert result.year == 2000


def _grouped_release(title, primary_type, date, group_id, secondary_types=()):
    release = _placed_release(title, primary_type, "4")
    release["date"] = date
    release["release-group"].update({"id": group_id, "title": title, "secondary-type-list": list(secondary_types)})
    return release


def test_album_comes_with_the_earliest_year_of_its_release_group_its_type_and_id(monkeypatch):
    # The picked edition is a remaster; another hit holds the group's first edition
    _mock_search(monkeypatch, [
        _recording("Notion", [_grouped_release("Futureproof", "Album", "2021-07-15", "rg-1")]),
        # (a later album of the same recording, which the earliest-album rule leaves out)
        _recording("Notion", [_grouped_release("Futureproof", "Album", "2016-08-05", "rg-1"),
                              _grouped_release("Other", "Album", "2017", "rg-2")]),
    ])

    result = get_album_name("The Rare Occasions", "Notion")

    assert (result.album, result.year, result.album_type) == ("Futureproof", 2016, "album")
    assert result.album_ids == {"musicbrainz_release_group_id": "rg-1"}


def test_a_soundtrack_is_typed_so_and_a_single_gets_no_type(monkeypatch):
    _mock_search(monkeypatch, [_recording("Notion", [
        _grouped_release("Some Film", "Album", "2016", "rg-1", ["Soundtrack"])])])
    assert get_album_name("The Rare Occasions", "Notion").album_type == "soundtrack"

    _mock_search(monkeypatch, [_recording("Notion", [_grouped_release("Notion", "Single", "2016", "rg-3")])])
    result = get_album_name("The Rare Occasions", "Notion")
    assert (result.album, result.album_type, result.year) == ("Notion", None, 2016)


# Real search results for ex-Yugoslav songs (2026-11-19), trimmed. Each got a
# later release's album and year because the first Album listed won.
def _yu_release(title, date, group_id, primary_type="Album", secondary_types=(), artist=None):
    release = _grouped_release(title, primary_type, date, group_id, secondary_types)
    if artist:
        release["artist-credit"] = [{"artist": {"id": artist, "name": artist}}]
    return release


def _yu_recording(title, releases, artist="Tajči"):
    return {"title": title, "artist-credit": [{"artist": {"id": "own", "name": artist}}], "release-list": releases}


def test_the_earliest_album_wins_not_the_first_listed():
    # Tajči - "Hajde da ludujemo": "Bube u glavi" (1991) came first, the 1990 album later
    recordings = [
        _yu_recording("Hajde Da Ludujemo", [_yu_release("The Best Of", None, "rg-best", None, ["Compilation"])]),
        _yu_recording("Hajde da ludujemo", [
            _yu_release("90-e - 120 originalnih hitova", "2012", "rg-90", secondary_types=["Compilation"]),
            _yu_release("Bube u glavi", "1991", "rg-bube", artist="own"),
        ]),
        _yu_recording("Hajde Da Ludujemo", [_yu_release("Hajde Da Ludujemo", "1990", "rg-hajde", artist="own")]),
    ]
    assert _pick_release(recordings, "Tajči", "Hajde da ludujemo")[0] == "Hajde Da Ludujemo"


def test_a_recording_titled_otherwise_goes_last():
    # Its album would be dropped by the manager's title check anyway
    recordings = [
        _yu_recording("Lipe cvatu, sve je isto k'o i lani", [_yu_release("Bijelo dugme", "1984", "rg-1")]),
        _yu_recording("Lipe cvatu", [_yu_release("Some Album", "1985", "rg-2")]),
    ]
    assert _pick_release(recordings, title="Lipe cvatu")[0] == "Some Album"
    assert _pick_release(recordings)[0] == "Bijelo dugme"


def test_a_release_years_after_the_song_first_appeared_is_a_reissue():
    # Denis & Denis - "Soba 23" (1984): "Program tvog kompjutera" (1995) is a
    # best-of typed a plain Album; the recording was on a 1988 EP already
    recordings = [
        _yu_recording("Soba 23", [_yu_release("Riječki Novi Val: Antologija", "2008", "rg-a",
                                              secondary_types=["Compilation"])]),
        _yu_recording("Soba 23", [
            _yu_release("The Best of Denis & Denis", "2006", "rg-b", secondary_types=["Compilation"]),
            _yu_release("Ja sam lažljiva", "1988-01-28", "rg-ep", "EP"),
            _yu_release("Program tvog kompjutera", "1995", "rg-p"),
        ]),
    ]
    assert _pick_release(recordings, title="Soba 23")[0] == "Ja sam lažljiva"


def test_an_album_known_only_by_a_later_edition_comes_without_its_year(monkeypatch):
    # Czesław Niemen - "Wspomnienie": "Dziwny jest ten świat" (1967) is among the
    # hits only as its 1991 edition, after a lone 1979 best-of
    _mock_search(monkeypatch, [
        _yu_recording("Wspomnienie", [_yu_release("The Best Of Niemen", "1979", "rg-b",
                                                  secondary_types=["Compilation"])]),
        _yu_recording("Wspomnienie", [_yu_release("Dziwny jest ten świat", "1991", "rg-d")]),
    ])
    result = get_album_name("Czesław Niemen", "Wspomnienie")
    assert (result.album, result.year) == ("Dziwny jest ten świat", None)


def test_a_lead_single_a_year_or_two_earlier_doesnt_make_the_album_a_reissue():
    recordings = [_yu_recording("Song", [_yu_release("Song", "2010", "rg-s", "Single"),
                                         _yu_release("The Album", "2012", "rg-a")])]
    assert _pick_release(recordings, title="Song")[0] == "The Album"


def test_a_singles_year_is_the_earliest_release_not_the_first_listed(monkeypatch):
    # Josipa Lisac - "O jednoj mladosti" (1973) got 2018, a studio session listed first
    _mock_search(monkeypatch, [
        _yu_recording("O jednoj mladosti", [_yu_release("Live", "2002", "rg-l", "Other", ["Live"])], "Josipa Lisac"),
        _yu_recording("O Jednoj Mladosti", [_yu_release("...tu u mojoj duši stanuješ...", "2018-12", "rg-t")], "Josipa Lisac"),
        _yu_recording("O jednoj mladosti", [_yu_release("Dnevnik jedne ljubavi", "1973", "rg-d"),
                                            _yu_release("Dnevnik jedne ljubavi", "1993", "rg-d")], "Josipa Lisac"),
    ])
    result = music_brainz_fetcher.get_release_year("Josipa Lisac", "O jednoj mladosti", is_single=True)
    assert (result.year, result.matched_title) == (1973, "O jednoj mladosti")


def _rodowicz(title, releases):
    return {"title": title, "artist-credit": [{"artist": {"id": "maryla", "name": "Maryla Rodowicz"}}],
            "release-list": releases}


def test_an_undated_album_waits_for_the_other_recordings(monkeypatch):
    # Maryla Rodowicz - "Sing Sing": the first 5 hits had only the undated "Wola 2"
    # (a re-recording) besides compilations; "Sing-Sing" (1976) is a later hit
    first_five = [_rodowicz("Sing Sing", [_yu_release("Złote Przeboje", "1999", "rg-z", secondary_types=["Compilation"])])
                  for _ in range(4)] + [_rodowicz("Sing Sing", [_yu_release("Wola 2", None, "rg-w")])]
    more = [_rodowicz("Sing-sing", [_yu_release("Sing-Sing", "1976", "rg-s")])]
    searches = []

    def search(query, limit):
        searches.append(limit)
        return {"recording-list": first_five if limit == 100 else first_five + more}
    monkeypatch.setattr(music_brainz_fetcher.musicbrainzngs, "search_recordings", search)
    monkeypatch.setattr(music_brainz_fetcher.time, "sleep", lambda seconds: None)

    result = get_album_name("Maryla Rodowicz", "Sing Sing")
    assert (result.album, result.year, searches) == ("Sing-Sing", 1976, [100, 25])


def test_first_appearance_year_counts_every_release_of_the_song(monkeypatch):
    _mock_search(monkeypatch, [
        _yu_recording("Stwardnieje ci łza", [_yu_release("C'est La Vie", "2004-12-13", "rg-c",
                                                         secondary_types=["Compilation"])], "Andrzej Zaucha"),
        _yu_recording("Inna piosenka", [_yu_release("Old", "1970", "rg-o")], "Andrzej Zaucha"),
    ])
    assert music_brainz_fetcher.first_appearance_year("Andrzej Zaucha", "Stwardnieje ci łza") == 2004


def test_a_live_recording_named_only_in_its_disambiguation_doesnt_date_the_song(monkeypatch):
    # 3 Doors Down - "Here Without You" (2002/2003): a live take of 2003 on a rarities edition
    # dated as the 2000 album it extends
    live = {**_yu_recording("Here Without You", [_yu_release("The Better Life (Rarities Edition)", "2000-02-08",
                                                             "rg-r", secondary_types=["Live"])], "3 Doors Down"),
            "disambiguation": "live, 2003-02: Cynthia Woods Mitchell Pavilion, Houston, TX, USA"}
    _mock_search(monkeypatch, [live, _yu_recording("Here Without You", [_yu_release("Away From the Sun", "2002",
                                                                                    "rg-a")], "3 Doors Down")])
    assert music_brainz_fetcher.first_appearance_year("3 Doors Down", "Here Without You") == 2002


def test_a_various_artists_album_after_the_song_came_out_is_a_reissue():
    # Dido - "White Flag" (2003): a TV show's soundtrack of 2004 collected it
    various = [{"artist": {"id": music_brainz_fetcher.MUSICBRAINZ_VARIOUS_ARTISTS_ID, "name": "Various Artists"}}]
    soundtrack = {**_yu_release("Will & Grace: Let the Music Out!", "2004", "rg-w", secondary_types=["Soundtrack"]),
                  "artist-credit": various}
    promo = {**_yu_release("Promo Only: Mainstream Radio, August 2003", "2003-07", "rg-p",
                           secondary_types=["Compilation"]), "artist-credit": various}
    recordings = [_yu_recording("White Flag", [soundtrack]),
                  _yu_recording("White Flag", [promo, _yu_release("White Flag", "2004-03-30", "rg-s", "Single")])]
    assert _pick_release(recordings, title="White Flag")[0] == "White Flag"
    # A film's own song still gets its soundtrack
    assert _pick_release([_yu_recording("White Flag", [soundtrack])], title="White Flag")[0] == (
        "Will & Grace: Let the Music Out!")


def test_a_lone_early_compilation_date_doesnt_make_the_album_a_reissue(monkeypatch):
    # Dido - "White Flag" (2003): MusicBrainz lists the box "Life for Rent / No Angel" as 1999
    box = _yu_release("Life for Rent / No Angel", "1999", "rg-box", secondary_types=["Compilation"])
    _mock_search(monkeypatch, [_yu_recording("White Flag", [
        box, _yu_release("Life for Rent", "2003-09-29", "rg-l"), _yu_release("White Flag", "2004", "rg-s", "Single")], "Dido")])

    result = get_album_name("Dido", "White Flag")
    assert (result.album, result.year) == ("Life for Rent", None)  # the year is left to Years
    assert music_brainz_fetcher.first_appearance_year("Dido", "White Flag") == 2003


def test_a_versions_recording_and_a_bootleg_are_not_the_songs_album():
    # Avril Lavigne - "Losing Grip": a demo's "Let Go: Demo Tracks" (2001) a year before "Let Go"
    bootleg = {**_yu_release("Life for Rent", "2001", "rg-b"), "status": "Bootleg"}
    recordings = [
        _yu_recording("Losing Grip (Demo)", [_yu_release("Let Go: Demo Tracks", "2001", "rg-d")]),
        _yu_recording("Losing Grip", [bootleg, _yu_release("Let Go", "2002-06-04", "rg-l")]),
    ]
    assert _pick_release(recordings, title="Losing Grip")[0] == "Let Go"


# ==================== 2026-11-26: compilations and reissues over the album ====================

def _pixies(title, releases, disambiguation=None):
    recording = {"title": title, "artist-credit": [{"artist": {"id": "pixies", "name": "Pixies"}}],
                 "release-list": [{**r, "status": "Official", "artist-credit": [{"artist": {"id": "pixies"}}]}
                                  for r in releases]}
    if disambiguation:
        recording["disambiguation"] = disambiguation
    return recording


def test_a_song_flooded_with_live_recordings_is_searched_again_without_them(monkeypatch):
    # Pixies' "Where Is My Mind?": the 25 hits were concerts and compilations
    # ("Death to the Pixies", 1997, came from another module); the studio
    # recording on "Surfer Rosa" (1988) only came without the live ones
    live = [_pixies("Where Is My Mind?", [_release(f"2004-04-{d:02}: Concert", "Album", f"2004-04-{d:02}", ["Live"])],
                    disambiguation="live, 2004") for d in range(1, 24)]
    live += [_pixies("Where Is My Mind?", [_release("Death to the Pixies", "Album", "1997-10-06", ["Compilation"])])] * 2
    studio = _pixies("Where Is My Mind?", [_release("Death to the Pixies", "Album", "1997-10-06", ["Compilation"]),
                                           {**_release("Surfer Rosa", "Album", "1988-03-21"),
                                            "release-group": {"id": "surfer", "primary-type": "Album",
                                                              "secondary-type-list": []}}])
    searches = []

    def search(query, limit):
        searches.append(query)
        if "primarytype:album" in query:
            return {"recording-list": [live[-1]]}
        if "NOT comment:live" in query:
            return {"recording-list": [live[-1], studio]}
        return {"recording-list": live[:limit]}
    monkeypatch.setattr(music_brainz_fetcher.musicbrainzngs, "search_recordings", search)
    monkeypatch.setattr(music_brainz_fetcher.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(music_brainz_fetcher, "check_spelling", lambda artist, song: {"found": False})

    result = get_album_name("Pixies", "Where Is My Mind?")

    assert (result.album, result.year) == ("Surfer Rosa", 1988)
    assert len(searches) == 3 and searches[-1].endswith(" AND NOT comment:live")


def test_a_short_answer_isnt_searched_again():
    # Fewer than 25 hits were every hit: no search without the live ones
    searches = []

    def search(query, limit):
        searches.append(query)
        return {"recording-list": [_recording("Song", [_release("Hits", "Album", "2020", ["Compilation"])])]}
    original = music_brainz_fetcher.musicbrainzngs.search_recordings
    music_brainz_fetcher.musicbrainzngs.search_recordings = search
    try:
        assert music_brainz_fetcher._search_album("A", "Song") is None
    finally:
        music_brainz_fetcher.musicbrainzngs.search_recordings = original
    assert len(searches) == 2


def test_the_artists_own_soundtrack_album_beats_a_various_artists_one_found_first(monkeypatch):
    # The Immortals' "Techno Syndrome" got "A Gamer's Day" (2005, a games
    # compilation by Various Artists) from the first 5 hits; their own
    # "Mortal Kombat: The Album" (1994) was among the 25
    various = {"artist-credit": [{"artist": {"id": music_brainz_fetcher.MUSICBRAINZ_VARIOUS_ARTISTS_ID}}]}
    gamers_day = {"title": "Techno Syndrome (Mortal Kombat)", "artist-credit": [{"artist": {"id": "imm"}}],
                  "release-list": [{**_release("A Gamer's Day", "Album", "2005-01-11", ["Soundtrack"]), **various}]}
    own = {"title": "Techno Syndrome", "artist-credit": [{"artist": {"id": "imm"}}],
           "release-list": [{**_release("Mortal Kombat: The Album", "Album", "1994-05-31", ["Soundtrack"]),
                             "artist-credit": [{"artist": {"id": "imm"}}]}]}
    filler = [_recording("Other", [])] * 3
    monkeypatch.setattr(music_brainz_fetcher.musicbrainzngs, "search_recordings", lambda query, limit: {
        "recording-list": [gamers_day, *filler, own][:limit] if limit > 5 else [gamers_day, *filler, filler[0]]})

    result = music_brainz_fetcher._search_album("The Immortals", "Techno Syndrome")

    assert (result.album, result.year, result.album_type) == ("Mortal Kombat: The Album", 1994, "soundtrack")


def test_an_album_dated_only_by_later_editions_takes_its_release_groups_first_date(monkeypatch):
    # Robbie Williams' "The Road To Mandalay" got 2003: "Sing When You're
    # Winning" (2000) was among the hits only as a 2003 edition, after a 2001 compilation
    recordings = [{"title": "The Road to Mandalay", "artist-credit": [{"artist": {"id": "rw"}}], "release-list": [
        _release("Hit Club 2001.3", "Album", "2001", ["Compilation"]),
        {**_release("Sing When You're Winning", "Album", "2003-01-01"),
         "release-group": {"id": "swyw", "primary-type": "Album", "secondary-type-list": []}}]}]
    asked = []
    monkeypatch.setattr(music_brainz_fetcher, "_release_group_first_year", lambda group_id: asked.append(group_id) or 2000)

    title, recording, release = music_brainz_fetcher._pick_release_with_entry(recordings, "Robbie Williams",
                                                                              "The Road To Mandalay")
    result = music_brainz_fetcher._album_result(title, recording, release, "Robbie Williams", recordings)

    assert (result.album, result.year, asked) == ("Sing When You're Winning", 2000, ["swyw"])
    # Dated as early as the song in the hits: nothing asked
    asked.clear()
    recordings[0]["release-list"][1]["date"] = "2000-10-30"
    assert music_brainz_fetcher._album_result(title, recording, release, "Robbie Williams", recordings).year == 2000
    assert asked == []


def test_a_remix_album_is_no_songs_album():
    # Renman's original "Nemreš Bolivit" got "Space Cat, The Remixes" (from
    # another module: MusicBrainz has no such recording); "remix" is
    # blacklisted, "remixes" was not
    from utils.common.text_utils import is_blacklisted_album
    assert is_blacklisted_album("Space Cat, The Remixes")
    assert is_blacklisted_album("The Remixes")


def _muse(title, releases, disambiguation=None):
    recording = {"title": title, "artist-credit": [{"name": "Muse", "artist": {"id": "muse", "name": "Muse"}}],
                 "release-list": [{"status": "Official", "artist-credit": [{"artist": {"id": "muse"}}], **r}
                                  for r in releases]}
    if disambiguation:
        recording["disambiguation"] = disambiguation
    return recording


def test_a_live_versions_bonus_album_isnt_the_songs_album(monkeypatch):
    # Muse - "Sing for Absolution" got "Black Holes and Revelations" (2006):
    # the first 5 hits (recorded 2026-12-01, trimmed) had the studio recording
    # only on the 2020 "Absolution" edition and a compilation, and a
    # Glastonbury live recording that is a bonus track of a BHaR edition
    absolution = "rg-absolution"
    first_five = [
        _muse("Sing for Absolution", [_yu_release("Absolution", "2020", absolution)]),
        _muse("Sing for Absolution", [_yu_release("Brits 25", "2005-01-31", "rg-brits", secondary_types=["Compilation"])]),
        _muse("Sing for Absolution", [{**_yu_release("Kangaroo Blues", None, "rg-kb", secondary_types=["Live"]),
                                       "status": "Bootleg"}]),
        _muse("Sing for Absolution", [{**_yu_release("2004-04-21: Water Street Music Hall", "2004-04-21", "rg-ws",
                                                     secondary_types=["Live"]), "status": "Bootleg"}]),
        _muse("Sing for Absolution", [_yu_release("Black Holes and Revelations", "2006-07-11", "rg-bhar"),
                                      _yu_release("Absolution Tour", "2005-12-12", "rg-tour", secondary_types=["Live"])],
              disambiguation="live, 2004-06-27: Glastonbury Festival, Worthy Farm, Pilton, UK"),
    ]
    more = [_muse("Sing for Absolution", [_yu_release("Absolution XX", "2023-11-17", absolution),
                                          _yu_release("Absolution", "2003-09-15", absolution),
                                          _yu_release("Brits 25", "2005-01-31", "rg-brits", secondary_types=["Compilation"])])]
    searches = []

    def search(query, limit):
        searches.append(limit)
        return {"recording-list": first_five if limit == 100 else first_five + more}
    monkeypatch.setattr(music_brainz_fetcher.musicbrainzngs, "search_recordings", search)
    monkeypatch.setattr(music_brainz_fetcher.time, "sleep", lambda seconds: None)

    result = get_album_name("Muse", "Sing for Absolution")

    assert (result.album, result.year, searches) == ("Absolution", 2003, [100, 25])
    # Within the first five alone, the studio recording's reissue beats the live one's album
    assert music_brainz_fetcher._pick_release(first_five, "Muse", "Sing for Absolution")[0] == "Absolution"


def _official_answer(monkeypatch, *recordings):
    """MusicBrainz answering every recording search with `recordings`;
    returns the queries sent."""
    queries = []
    monkeypatch.setattr(music_brainz_fetcher.musicbrainzngs, "search_recordings",
                        lambda query, limit: queries.append(query) or {"recording-list": list(recordings)})
    return queries


def test_a_famous_songs_album_comes_from_one_search_on_official_albums(monkeypatch):
    # "Paranoid" got "Mob Rules", "The Final Countdown" "War of Kings": bonus
    # live tracks, titled as the studio recording (2026-12-25)
    concert = _recording("Paranoid", [_release("Mob Rules", "Album", "1981")])
    concert["disambiguation"] = "live, 1981-12-31: Hammersmith Odeon"
    queries = _official_answer(monkeypatch, concert, _recording("Paranoid", [_release("Paranoid", "Album", "1983")]))

    result = music_brainz_fetcher._search_album("Black Sabbath", "Paranoid")

    assert (result.album, result.year) == ("Paranoid", 1983)
    assert queries == ['recording:"Paranoid" AND artist:"Black Sabbath" AND primarytype:album AND status:official'
                       ' AND NOT comment:live']


def test_a_re_recordings_album_isnt_the_songs_album(monkeypatch):
    # Journey - "Separate Ways": "Revelation" (2008) holds a re-recording of it
    again = _recording("Separate Ways", [_release("Revelation", "Album", "2008")])
    again["disambiguation"] = "2008 re-recorded version"
    _official_answer(monkeypatch, again)
    assert music_brainz_fetcher._search_album("Journey", "Separate Ways") is None


def test_a_various_artists_sampler_isnt_the_songs_album(monkeypatch):
    # U2's "Pride" is also on "Music of the Millennium II", titled just "Pride"
    sampler = _release("Music of the Millennium II", "Album", "2002")
    sampler["artist-credit"] = [{"artist": {"id": music_brainz_fetcher.MUSICBRAINZ_VARIOUS_ARTISTS_ID}}]
    _official_answer(monkeypatch, _recording("Pride", [sampler]))
    assert music_brainz_fetcher._search_album("U2", "Pride") is None


def test_a_live_version_still_finds_its_concert_recording(monkeypatch):
    concert = _recording("Alive (Live)", [_release("Ten", "Album", "1991")])
    concert["disambiguation"] = "live, 1991-08-03: The Moore"
    queries = _official_answer(monkeypatch, concert)

    assert music_brainz_fetcher._search_album("Pearl Jam", "Alive (Live)").album == "Ten"
    assert not any("comment:live" in query for query in queries)


# Hiroshi Yoshimura - "Green" (recorded 2026-12-01, trimmed): the searches by
# his Latin name find only the 2020 "Remastered" edition, a release group of
# its own; the 1986 album's two groups are credited "吉村弘", the same artist id
YOSHIMURA = "9a197894-1a40-4650-89a2-928dcfcd1ef6"
GREEN_2020 = {"id": "02e5686e", "title": "Green", "status": "Official", "disambiguation": "Remastered",
              "date": "2020-06-26",
              "artist-credit": [{"name": "Hiroshi Yoshimura", "artist": {"id": YOSHIMURA, "name": "吉村弘"}}, " = ",
                                {"name": "吉村弘", "artist": {"id": YOSHIMURA, "name": "吉村弘"}}],
              "release-group": {"id": "85c1cd64", "title": "Green", "primary-type": "Album"}}
GREEN_RECORDING = {"title": "Green", "artist-credit": GREEN_2020["artist-credit"], "release-list": [GREEN_2020]}
GREEN_GROUPS = [{"title": "Green", "first-release-date": "1986", "primary-type": "Album"},
                {"title": "Green", "first-release-date": "1986", "primary-type": "Album"},
                {"title": "Green", "first-release-date": "2020-06-26", "primary-type": "Album"},
                {"title": "Green (Live)", "first-release-date": "1985", "primary-type": "Album",
                 "secondary-type-list": ["Live"]}]


def _yoshimura_searches(monkeypatch):
    queries = []

    def search_release_groups(query, limit):
        queries.append(query)
        return {"release-group-list": GREEN_GROUPS if f"arid:{YOSHIMURA}" in query else []}
    monkeypatch.setattr(music_brainz_fetcher.musicbrainzngs, "search_release_groups", search_release_groups)
    monkeypatch.setattr(music_brainz_fetcher.musicbrainzngs, "search_recordings",
                        lambda query, limit: {"recording-list": [GREEN_RECORDING]})
    monkeypatch.setattr(music_brainz_fetcher.time, "sleep", lambda seconds: None)
    return queries


def test_a_remastered_edition_filed_apart_is_dated_by_the_original_album(monkeypatch):
    queries = _yoshimura_searches(monkeypatch)

    assert music_brainz_fetcher.get_release_year("Hiroshi Yoshimura", "Green", is_single=False).year == 1986
    assert queries[-1] == f'releasegroup:"Green" AND (arid:{YOSHIMURA})'
    assert music_brainz_fetcher.get_release_year("Hiroshi Yoshimura", "Green", is_single=True).year == 1986
    assert get_album_name("Hiroshi Yoshimura", "Green").year == 1986


def test_a_demo_tape_titled_as_the_album_isnt_its_original_edition(monkeypatch):
    # 2026-12-26: Rage Against the Machine's 1991 demo gave "Killing in the Name" its id and year
    _yoshimura_searches(monkeypatch)
    demo = {"id": "demo", "title": "Green", "first-release-date": "1984", "primary-type": "Album",
            "secondary-type-list": ["Demo"]}
    monkeypatch.setattr(music_brainz_fetcher.musicbrainzngs, "search_release_groups",
                        lambda query, limit: {"release-group-list": [demo, *GREEN_GROUPS]})

    assert get_album_name("Hiroshi Yoshimura", "Green").year == 1986
    assert music_brainz_fetcher.get_release_year("Hiroshi Yoshimura", "Green", is_single=True).year == 1986
    # The stored album's year: the demo listed first loses to the album
    assert music_brainz_fetcher.get_release_year("Hiroshi Yoshimura", "Green", is_single=False).year == 1986


def test_only_a_demo_is_on_a_demo_tape():
    tape = _release("First Tape", "Album", "2001", ["Demo"])
    recordings = [_recording("Losing Grip (Demo)", [tape]), _recording("Losing Grip", [tape])]
    assert _pick_release(recordings, title="Losing Grip") == (None, None)
    assert _pick_release(recordings, title="Losing Grip (Demo)")[0] == "First Tape"


def test_a_release_that_isnt_a_later_edition_isnt_looked_up_again(monkeypatch):
    queries = _yoshimura_searches(monkeypatch)
    monkeypatch.setitem(GREEN_2020, "disambiguation", "")

    assert music_brainz_fetcher.get_release_year("Hiroshi Yoshimura", "Green", is_single=True).year == 2020
    assert queries == []


# ---- 2026-12-09: albums and years of the songs `requests answer` added ----
# Recorded answers (tests/data/musicbrainz_2026-12-09.json, trimmed to the
# fields the fetcher reads): the recording searches as _search_album() sent
# them, the release-group searches and the release groups' own first dates

import json
from pathlib import Path

RECORDED_2026_12_09 = json.loads((Path(__file__).parent / "data" / "musicbrainz_2026-12-09.json").read_text())


class _Answer:
    def __init__(self, data):
        self.data = data

    def json(self):
        return self.data


def _recorded_search(searches):
    """search_recordings() answering with the recorded `searches`: the first 5
    hits were every hit where no 25 were asked for; the search on official
    albums only is newer than the recordings, it finds nothing here."""
    recorded = {(s["query"], s["limit"]): s["recordings"] for s in searches}
    return lambda query, limit: {"recording-list": recorded.get((query, limit), recorded.get((query, 5), []))}


def _replay(monkeypatch, name, recordings=None):
    """MusicBrainz answering as it did on 2026-12-09 for `name` (or with
    `recordings` for every recording search); returns the release-group
    searches sent."""
    case = RECORDED_2026_12_09[name]
    asked = []
    monkeypatch.setattr(music_brainz_fetcher, "_group_first_years", {})
    monkeypatch.setattr(music_brainz_fetcher.musicbrainzngs, "search_recordings", _recorded_search(
        case["searches"]) if recordings is None else lambda query, limit: {"recording-list": recordings})

    def search_release_groups(query, limit):
        asked.append(query)
        groups = [g for r in case["release_groups"] for g in r["groups"]]
        return {"release-group-list": [{**g, "secondary-type-list": g.get("secondary-type-list", [])} for g in groups]}
    monkeypatch.setattr(music_brainz_fetcher.musicbrainzngs, "search_release_groups", search_release_groups)
    monkeypatch.setattr(music_brainz_fetcher, "mb_get", lambda url, params, **kwargs: _Answer(
        {"first-release-date": case["group_dates"].get(url.rstrip("/").rsplit("/", 1)[-1])}))
    return asked


def test_thriller_is_the_1982_album_not_an_anniversary_edition(monkeypatch):
    # The hits know the "Thriller" release group only by its "Thriller 25"
    # editions (2008): its own first date makes it the original
    _replay(monkeypatch, "mj")
    result = music_brainz_fetcher._search_album("Michael Jackson", "Thriller")
    assert (result.album, result.year, result.album_type) == ("Thriller", 1982, "album")
    assert result.album_ids == {"musicbrainz_release_group_id": "f32fab67-77dd-3937-addc-9062e28e4c37"}


def test_an_edition_filed_as_its_own_release_group_is_the_original_album(monkeypatch):
    # 2026-12-09 the album lookup saved "Thriller 25 - Super Deluxe Edition", no year
    edition = {"title": "Thriller", "artist-credit": [{"artist": {"id": "f27ec8db-af05-4f36-916e-3d57f91ecf5e"}}],
               "release-list": [{"title": "Thriller 25 - Super Deluxe Edition", "status": "Official", "date": "2008",
                                 "artist-credit": [{"artist": {"id": "f27ec8db-af05-4f36-916e-3d57f91ecf5e"}}],
                                 "release-group": {"id": "thriller25", "title": "Thriller 25 - Super Deluxe Edition",
                                                   "primary-type": "Album", "secondary-type-list": []}}]}
    asked = _replay(monkeypatch, "mj", recordings=[edition])

    result = music_brainz_fetcher._search_album("Michael Jackson", "Thriller")

    assert (result.album, result.year) == ("Thriller", 1982)
    assert result.album_ids == {"musicbrainz_release_group_id": "f32fab67-77dd-3937-addc-9062e28e4c37"}
    assert 'releasegroup:"Thriller"' in asked[0] and 'releasegroup:"Thriller 25 - Super Deluxe Edition"' in asked[0]


def test_hattie_carroll_takes_the_albums_first_year_not_a_later_editions(monkeypatch):
    # The 1964 recording is the "original mono studio mix", which read as a
    # remix; the album's only other recording is a 2015 "stereo remix"
    _replay(monkeypatch, "dylan")
    result = music_brainz_fetcher._search_album("Bob Dylan", "The Lonesome Death of Hattie Carroll")
    assert (result.album, result.year) == ("The Times They Are A‐Changin’", 1964)


def test_a_change_is_gonna_come_is_on_aint_that_good_news(monkeypatch):
    _replay(monkeypatch, "cooke")
    result = music_brainz_fetcher._search_album("Sam Cooke", "A Change Is Gonna Come")
    assert (result.album, result.year) == ("Ain’t That Good News", 1964)


def test_a_soundtrack_that_is_the_original_release_stays_the_album(monkeypatch):
    _replay(monkeypatch, "whitney")
    result = music_brainz_fetcher._search_album("Whitney Houston", "I Will Always Love You")
    assert (result.album, result.year, result.album_type) == (
        "The Bodyguard (Original Soundtrack Album)", 1992, "soundtrack")


def test_a_later_untyped_best_of_is_no_songs_album(monkeypatch):
    # Dolly Parton's "I Will Always Love You" (1974) got "Pure Country
    # Classics: The #1 Hits" when the hits held no "Jolene"
    dolly = [{"title": "I Will Always Love You", "artist-credit": [{"artist": {"id": "dolly"}}], "release-list": [
        {**_release("Pure Country Classics: The #1 Hits", "Album", "2010"),
         "release-group": {"id": "pure", "title": "Pure Country Classics: The #1 Hits", "primary-type": "Album"}},
        {**_release("I Will Always Love You", "Single", "1974-03"),
         "release-group": {"id": "single", "title": "I Will Always Love You", "primary-type": "Single"}}]}]
    monkeypatch.setattr(music_brainz_fetcher, "_group_first_years", {})
    title, _recording_, _release_ = music_brainz_fetcher._pick_release_with_entry(dolly, "Dolly Parton",
                                                                                  "I Will Always Love You")
    assert title == "I Will Always Love You"


@pytest.mark.parametrize("disambiguation, own", [
    ("original stereo studio mix", True),
    ("original mono studio mix", True),
    ("stereo remix", True),
    ("mono", True),
    ("360 Reality Audio mix", False),
    ("live, 1992", False),
])
def test_a_mix_of_the_original_recording_is_the_song(disambiguation, own):
    recording = {"title": "Song", "disambiguation": disambiguation}
    assert music_brainz_fetcher._is_queried_song(recording, "Song") is own


def test_an_albums_year_isnt_a_compilation_of_the_same_title_listed_first(monkeypatch):
    # Recorded release-group search for Bob Dylan's album (2026-12-09): the
    # 1988 compilation of that title ranked first and gave the song 1988
    groups = [
        {"title": "The Times They Are A-Changin'", "first-release-date": "1988", "primary-type": "Album",
         "secondary-type-list": ["Compilation"]},
        {"title": "The Times They Are A‐Changin’", "first-release-date": "1964-02-10", "primary-type": "Album"},
        {"title": "The Times They Are A-Changin' / Bob Dylan", "first-release-date": "1983-11",
         "primary-type": "Album", "secondary-type-list": ["Compilation"]},
        {"title": "The Times They Are A-Changin' b/w Like a Rolling Stone", "first-release-date": "2010-11-26",
         "primary-type": "Single"},
    ]
    for group in groups:
        group["artist-credit"] = [{"name": "Bob Dylan", "artist": {"name": "Bob Dylan"}}]
    monkeypatch.setattr(music_brainz_fetcher.musicbrainzngs, "search_release_groups",
                        lambda query, limit: {"release-group-list": groups})

    result = music_brainz_fetcher.get_release_year("Bob Dylan", "The Times They Are A‐Changin’", is_single=False,
                                                   delay=0)

    assert (result.year, result.matched_title) == (1964, "The Times They Are A‐Changin’")


# ==================== 2026-12-11: a various-artists release as a last resort ====================

RECORDED_2026_12_11 = json.loads((Path(__file__).parent / "data" / "musicbrainz_2026-12-11.json").read_text())


def _replay_searches(monkeypatch, name):
    """MusicBrainz's recording searches as recorded on 2026-12-11 for `name`
    (any other query: no hits)."""
    monkeypatch.setattr(music_brainz_fetcher, "_group_first_years", {})
    monkeypatch.setattr(music_brainz_fetcher.musicbrainzngs, "search_recordings",
                        _recorded_search(RECORDED_2026_12_11[name]["searches"]))


def test_under_pressure_searched_as_queens_gets_no_various_artists_medley(monkeypatch):
    # The album lookup searches the artist "Queen & David Bowie" cut at its
    # "&" first: Queen's own recordings are live ones and a cast album's,
    # and the only release left was "Julegave hits fra EMI-Medley" (1999, a
    # Various Artists Christmas compilation nobody typed), taken as a
    # reissue - the lookup never got to the untruncated name
    _replay_searches(monkeypatch, "queen_under_pressure")
    assert music_brainz_fetcher._search_album("Queen", "Under Pressure") is None


def test_under_pressure_searched_with_both_artists_is_hot_space(monkeypatch):
    _replay_searches(monkeypatch, "queen_david_bowie_under_pressure")
    result = music_brainz_fetcher._search_album("Queen & David Bowie", "Under Pressure")
    assert result.album == "Hot Space"  # (its year from the group's own date: mb_get, stubbed)


def test_a_later_various_artists_soundtrack_is_no_reissue_fallback():
    # Mountain - "Mississippi Queen" (1970): with "Climbing!" missing from
    # the hits, a 1987 Various Artists film soundtrack collecting it must not
    # be the song's album; the artist's own reissue still is
    various = [{"artist": {"id": music_brainz_fetcher.MUSICBRAINZ_VARIOUS_ARTISTS_ID, "name": "Various Artists"}}]
    soundtrack = {**_yu_release("He's My Girl - Original Motion Picture Soundtrack", "1987", "rg-girl",
                                secondary_types=["Soundtrack"]), "artist-credit": various}
    live = _yu_release("Twin Peaks", "1974", "rg-tp", secondary_types=["Live"])
    recordings = [_yu_recording("Mississippi Queen", [live]), _yu_recording("Mississippi Queen", [soundtrack])]
    assert _pick_release(recordings, "Mountain", "Mississippi Queen")[0] is None

    own_reissue = _yu_release("Climbing!", "1996", "rg-climb", artist="own")
    recordings.append(_yu_recording("Mississippi Queen", [own_reissue]))
    assert _pick_release(recordings, "Mountain", "Mississippi Queen")[0] == "Climbing!"


def test_a_late_release_of_type_other_is_no_last_resort():
    # Elvis Presley - "(You're The) Devil in Disguise" (1963) got "Bravo Elvis 85" (2019, type "Other")
    title = "Devil in Disguise"
    hits = _yu_recording(title, [_yu_release("Elvis' Gold", "1963", "rg-g", secondary_types=["Compilation"]),
                                 _yu_release("Golden Records", "1964", "rg-r", secondary_types=["Compilation"])])
    for primary_type in ("Other", None, "Broadcast"):
        late = _yu_recording(title, [_yu_release("Bravo Elvis 85", "2019", "rg-o", primary_type)])
        assert _pick_release([hits, late], title=title) == (None, None)
    # a late single is still one, and an "Other" from the song's own time still counts
    single = _yu_recording(title, [_yu_release(title, "1978", "rg-s", "Single")])
    assert _pick_release([hits, single], title=title)[0] == title
    early = _yu_recording(title, [_yu_release("Bravo", "1964", "rg-o", "Other")])
    assert _pick_release([hits, early], title=title)[0] == "Bravo"


# The 2026-12-25 misses, from the real hits: a guest's album, and a yearly sampler typed a soundtrack

def test_the_first_artists_release_comes_before_a_guests_album():
    route, jess = ("route-id", "Route 94"), ("jess-id", "Jess Glynne")
    guest_album = _by(_release("I Cry When I Laugh", "Album", "2015-07-31"), jess)
    single = _by(_release("My Love", "Single", "2014-02-28"), route, jess)
    recording = {"title": "My Love", "artist-credit": _credit(route, jess), "release-list": [guest_album, single]}
    assert _pick_release([recording], "Route 94", "My Love")[0] == "My Love"
    # ... stored under the guest, the guest's own album
    assert _pick_release([recording], "Jess Glynne", "My Love")[0] == "I Cry When I Laugh"

    robin, blunt = ("robin-id", "Robin Schulz"), ("blunt-id", "James Blunt")
    ok = {"title": "OK", "artist-credit": _credit(robin, blunt),
          "release-list": [_by(_release("The Afterlove", "Album", "2017-03-24"), blunt),
                           _by(_release("Uncovered", "Album", "2017-09-29"), robin)]}
    assert _pick_release([ok], "Robin Schulz", "OK")[0] == "Uncovered"
    # nothing else left: the guest's
    ok["release-list"].pop()
    assert _pick_release([ok], "Robin Schulz", "OK")[0] == "The Afterlove"


def test_a_joint_artists_album_is_either_ones():
    queen, bowie = ("queen-id", "Queen"), ("bowie-id", "David Bowie")
    recording = {"title": "Under Pressure", "artist-credit": _credit(queen, bowie),
                 "release-list": [_by(_release("Under Pressure", "Single", "1981"), queen, bowie),
                                  _by(_release("Hot Space", "Album", "1982"), queen)]}
    for artist in ("Queen", "David Bowie"):
        assert _pick_release([recording], artist, "Under Pressure")[0] == "Hot Space"


def test_a_recording_the_artist_is_only_a_guest_on_goes_last():
    # 2026-12-27: another song of the title, by Mouki & Loooech, gave "Death Love"
    laroi, mouki = ("laroi-id", "The Kid LAROI"), ("mouki-id", "Mouki & Loooech")
    recordings = [
        {"title": "Stay", "artist-credit": _credit(mouki, laroi),
         "release-list": [_by(_release("Death Love", "Album", "2021-04-15"), mouki)]},
        {"title": "STAY", "artist-credit": _credit(laroi, ("bieber-id", "Justin Bieber")),
         "release-list": [_by(_release("F*CK LOVE 3: OVER YOU", "Album"), laroi)]}]
    assert _pick_release(recordings, "The Kid LAROI", "STAY")[0] == "F*CK LOVE 3: OVER YOU"
    # nothing else left, or asked about the other artist
    assert _pick_release(recordings[:1], "The Kid LAROI", "STAY")[0] == "Death Love"
    assert _pick_release(recordings, "Mouki & Loooech", "Stay")[0] == "Death Love"


def test_a_song_of_two_main_artists_prefers_their_joint_recording(monkeypatch):
    # 2026-12-27: the 2017 recording got Frank Sinatra's own album of 1957. Among
    # the album hits it is only on a sampler, its single comes with the next search
    title, sinatra, seal = "Santa Claus Is Coming to Town", ("fs-id", "Frank Sinatra"), ("seal-id", "Seal")
    solo = {"title": title, "artist-credit": _credit(sinatra),
            "release-list": [_by(_release("A Jolly Christmas", "Album", "1957-09"), sinatra)]}
    joint = {"title": title, "artist-credit": _credit(sinatra, seal), "release-list": [
        _by(_release("Christmas All the Way 2019", "Album", "2019-11-22"), (VARIOUS_ARTISTS, "Various Artists"))]}
    single = {**joint, "release-list": [_by(_release(title, "Single", "2017-12-08"), sinatra, seal)]}
    queries = []
    monkeypatch.setattr(music_brainz_fetcher.musicbrainzngs, "search_recordings", lambda query, limit: queries.append(
        query) or {"recording-list": [joint, solo] if limit == 100 else [joint, single, solo]})

    found = music_brainz_fetcher._search_album("Frank Sinatra", title, ["Seal"])
    assert (found.album, found.year) == (title, 2017)
    assert '(artist:"Frank Sinatra" OR (artist:"Frank Sinatra" AND artist:"Seal"))' in queries[0]
    assert music_brainz_fetcher._search_album("Frank Sinatra", title).album == "A Jolly Christmas"
    # no joint recording known: the main artist's
    assert music_brainz_fetcher._search_album("Frank Sinatra", title, ["Dean Martin"]).album == "A Jolly Christmas"


def test_a_soundtrack_months_after_the_single_isnt_the_songs_album(monkeypatch):
    # 2026-12-27: "He's All That" (August 2021) for a single out in January; the
    # search on official albums has no single to hold it against
    atb = ("atb-id", "ATB")
    soundtrack = {"title": "Your Love (9PM)", "artist-credit": _credit(atb), "release-list": [
        _by(_release("He’s All That", "Album", "2021-08-27", ["Soundtrack"]), (VARIOUS_ARTISTS, "Various Artists"))]}
    single = _by(_release("Your Love (9PM)", "Single", "2021-01-15"), atb)
    everything = {**soundtrack, "release-list": [*soundtrack["release-list"], single]}
    monkeypatch.setattr(music_brainz_fetcher.musicbrainzngs, "search_recordings", lambda query, limit: {
        "recording-list": [soundtrack if limit == 100 else everything]})
    assert music_brainz_fetcher._search_album("ATB", "Your Love (9PM)").album == "Your Love (9PM)"
    single["date"] = "2021-06-11"  # a film's lead single
    assert music_brainz_fetcher._search_album("ATB", "Your Love (9PM)").album == "He’s All That"


def test_a_later_search_doesnt_bring_the_guests_album_back(monkeypatch):
    route, jess = ("route-id", "Route 94"), ("jess-id", "Jess Glynne")
    single = {"title": "My Love", "artist-credit": _credit(route, jess),
              "release-list": [_by(_release("My Love", "Single", "2014"), route, jess)]}
    album = {**single, "release-list": [_by(_release("I Cry When I Laugh", "Album", "2015"), jess)]}
    monkeypatch.setattr(music_brainz_fetcher.musicbrainzngs, "search_recordings",
                        lambda query, limit: {"recording-list": [single if limit == 100 else album]})
    assert music_brainz_fetcher._search_album("Route 94", "My Love").album == "My Love"


def test_a_various_artists_soundtrack_named_with_its_year_is_a_sampler():
    perry, various = ("perry-id", "Mike Perry"), (VARIOUS_ARTISTS, "Various Artists")

    def hits(title, date):
        return [{"title": "The Ocean", "artist-credit": _credit(perry),
                 "release-list": [_by(_release(title, "Album", date, ["Soundtrack"]), various),
                                  _by(_release("The Ocean", "Single", "2016-04-15"), perry)]}]
    assert _pick_release(hits("Berlin Tag & Nacht: Party & Feiern 2017", "2016-11-25"),
                         "Mike Perry", "The Ocean")[0] == "The Ocean"
    # a film's own soundtrack, its lead single out first ("Can't Stop the Feeling!")
    for film in ("Trolls: Original Motion Picture Soundtrack", "Cyberpunk 2077"):
        assert _pick_release(hits(film, "2016-09-23"), "Mike Perry", "The Ocean")[0] == film


# ==================== 2026-12-25: imported playlists ====================

def _good_times(*credits):
    """Recordings of "Good Times", (artist credit names, year) each."""
    return [{"title": "Good Times", "artist-credit": [{"name": name, "artist": {"name": name, "id": name}} for name in names],
             "release-list": [_grouped_release(f"Release of {year}", "Album", year, year)]} for names, year in credits]


def test_another_artist_whose_name_holds_the_asked_one_doesnt_date_the_song(monkeypatch):
    # Jungle's "Good Times" (2022) lost its year to Ruby Fruit Jungle's (1997)
    _mock_search(monkeypatch, _good_times((["Ruby Fruit Jungle"], "1997-10-01"), (["Jungle"], "2022-05-30")))
    assert music_brainz_fetcher.first_appearance_year("Jungle", "Good Times") == 2022
    assert music_brainz_fetcher.get_release_year("Jungle", "Good Times", is_single=True).year == 2022

    _mock_search(monkeypatch, _good_times((["Ruby Fruit Jungle"], "1997-10-01")))
    assert music_brainz_fetcher.first_appearance_year("Jungle", "Good Times") is None


@pytest.mark.parametrize("asked, credited", [
    ("Ани Лорак", ["Ani Lorak"]),  # another script
    ("Prodigy", ["The Prodigy"]),
    ("Queen", ["Queen & David Bowie"]),  # one MusicBrainz artist of a joined name
    ("Merk", ["Merk & Kremont"]),  # the name as the lookups shorten it
    ("Tyler", ["Tyler, the Creator"]),
    ("Queen & David Bowie", ["Queen", "David Bowie"]),
    ("Kremont", ["Merk", "Kremont"]),
])
def test_an_artist_credited_otherwise_still_dates_the_song(monkeypatch, asked, credited):
    _mock_search(monkeypatch, _good_times((credited, "1981")))
    assert music_brainz_fetcher.first_appearance_year(asked, "Good Times") == 1981


def test_an_artist_known_by_its_musicbrainz_alias_still_dates_the_song(monkeypatch):
    hits = _good_times((["吉村弘"], "1986"))
    hits[0]["artist-credit"][0]["artist"]["alias-list"] = [{"alias": "Hiroshi Yoshimura", "sort-name": "Yoshimura, Hiroshi"}]
    _mock_search(monkeypatch, hits)
    assert music_brainz_fetcher.first_appearance_year("Hiroshi Yoshimura", "Good Times") == 1986


def _edition(title, number, disc=1, discs=1, group="Slippery When Wet", release_id="cd"):
    release = _placed_release(title, "Album", number, disc, discs, release_id)
    release["release-group"].update({"id": "rg-album", "title": group})
    return release


def test_the_track_number_is_the_one_most_of_the_albums_releases_have(monkeypatch):
    # "Livin' on a Prayer" got 6, its place on the video release listed first
    loaded = []
    monkeypatch.setattr(music_brainz_fetcher.musicbrainzngs, "get_release_by_id",
                        lambda release_id, includes: loaded.append(release_id) or {"release": {}})
    _mock_search(monkeypatch, [
        _recording("Livin' on a Prayer", [_edition("Slippery When Wet: The Videos", "6", release_id="video")]),
        _recording("Livin' on a Prayer", [_edition("Slippery When Wet", "A3", release_id="vinyl"),
                                          _edition("Slippery When Wet", "3"), _edition("Slippery When Wet", "4"),
                                          _edition("Slippery When Wet", "3", 1, 2)]),
        _recording("Livin' on a Prayer (demo)", [_edition("Slippery When Wet", "14")] * 5),
    ])
    result = get_album_name("The Rare Occasions", "Livin' on a Prayer")
    assert (result.album, result.track_number, result.disc_number) == ("Slippery When Wet", 3, None)
    result.load_tracks()
    assert loaded == ["cd"]  # the other songs' numbers come from the same edition


def test_the_track_number_isnt_a_dvds_of_the_same_title(monkeypatch):
    # "All Along the Watchtower" got 4 on disc 2, a DVD titled as the album
    title = "Electric Ladyland"
    _mock_search(monkeypatch, [
        _recording("All Along the Watchtower", [_edition(title, "4", 2, 2, title)]),
        _recording("All Along the Watchtower", [_edition(title, "6", 2, 2, title), _edition(title, "15", 1, 1, title),
                                                _edition(title, "15", 1, 2, title)])])
    result = get_album_name("The Rare Occasions", "All Along the Watchtower")
    assert (result.track_number, result.disc_number) == (15, None)


def _breathe(title, *releases):
    return {"title": title, "artist-credit": _credit(("prodigy-id", "The Prodigy")), "release-list": list(releases)}


def test_a_remix_on_a_much_later_soundtrack_isnt_the_songs_album(monkeypatch):
    # The Prodigy's "Breathe" (1996) got "Fast & Furious 9" (2021), on it as a
    # remix titled otherwise, so first out there
    monkeypatch.setattr(music_brainz_fetcher, "_group_first_years", {})
    various = (VARIOUS_ARTISTS, "Various Artists")
    samplers = _breathe("Breathe", _by(_release("Club Mix 97", "Album", "1996", ["Compilation"]), various),
                        _by(_release("Hit Mix", "Album", "1997", ["Compilation"]), various))
    soundtrack = _breathe("Breathe (Liam H and Rene LaVice re-amp)",
                          _by(_release("Fast & Furious 9", "Album", "2021-06-17", ["Soundtrack"]), various))
    _mock_search(monkeypatch, [samplers, soundtrack])
    assert get_album_name("The Prodigy", "Breathe") is None
    # asked for by its own title it is the remix's album
    assert get_album_name("The Prodigy", "Breathe (Liam H and Rene LaVice re-amp)").album == "Fast & Furious 9"

    # The artist's album, among the hits only by a 2025 edition with a remix as its bonus track
    album = _by(_placed_release("The Fat of the Land", "Album", "11"), ("prodigy-id", "The Prodigy"))
    album.update({"date": "2025-08-08"})
    album["release-group"]["id"] = "fat"
    remix = _breathe("Breathe (Mefjus remix)", _by(_release("Breathe (Mefjus remix)", "Single", "2022", ["Remix"]),
                                                   ("prodigy-id", "The Prodigy")), album)
    monkeypatch.setattr(music_brainz_fetcher, "mb_get",
                        lambda url, params, **kwargs: _Answer({"first-release-date": "1997-06-30"}))
    _mock_search(monkeypatch, [samplers, soundtrack, remix])
    result = get_album_name("The Prodigy", "Breathe")
    assert (result.album, result.year, result.track_number) == ("The Fat of the Land", 1997, None)


def test_a_singles_year_isnt_that_of_a_collection_of_singles(monkeypatch):
    # Nipplepeople's "Sutra", on a 2010 sampler, got the 2015 of their "Singles"
    def hits(collection):
        return [_yu_recording("Sutra", [_yu_release(collection, "2015-07-19", "rg-s"),
                                        _yu_release("Yammat kompilacija", "2010-07-02", "rg-y",
                                                    secondary_types=["Compilation"])], "Nipplepeople")]
    for collection, year in (("Singles", 2010), ("Definitive Nipplepeople", 2010), ("Studio Album", 2015)):
        _mock_search(monkeypatch, hits(collection))
        assert music_brainz_fetcher.get_release_year("Nipplepeople", "Sutra", is_single=True).year == year


def test_musicbrainz_not_answering_is_no_not_found(monkeypatch):
    def busy(**kw):
        raise music_brainz_fetcher.musicbrainzngs.NetworkError("503")
    monkeypatch.setattr(music_brainz_fetcher.musicbrainzngs, "search_recordings", busy)
    monkeypatch.setattr(music_brainz_fetcher.musicbrainzngs, "search_release_groups", busy)
    for lookup in (lambda: get_album_name("Bee Gees", "Stayin' Alive"),
                   lambda: music_brainz_fetcher.get_release_year("Bee Gees", "Stayin' Alive", True),
                   lambda: music_brainz_fetcher.get_release_year("Bee Gees", "Saturday Night Fever", False)):
        with pytest.raises(music_brainz_fetcher.musicbrainzngs.WebServiceError):
            lookup()
    # nor is its silence about a release group's first date, or a later edition's year is saved
    monkeypatch.setattr(music_brainz_fetcher, "_group_first_years", {})
    monkeypatch.setattr(music_brainz_fetcher, "mb_get", lambda url, params, **kwargs: None)
    with pytest.raises(ConnectionError):
        music_brainz_fetcher._release_group_first_year("some-group")


def test_an_album_sampler_isnt_the_album(monkeypatch):
    # Out in the album's year: "She Hates Me" got the promo, listed first
    hits = [_recording("She Hates Me", [_release("Come Clean Album Sampler", "Album", "2001"),
                                        _release("Come Clean", "Album", "2001-08-28")])]
    assert _pick_release(hits, title="She Hates Me")[0] == "Come Clean"


def test_an_artist_filed_under_another_name_is_searched_by_id(monkeypatch):
    # "SEATBELTS" is credited on the 2022 series' soundtrack only, "シートベルツ" on the 1998 one
    def tank(credited, title, date, artist_id="belts"):
        return {"title": "Tank!", "artist-credit": [{"name": credited, "artist": {"id": artist_id, "name": "シートベルツ"}}],
                "release-list": [_grouped_release(title, "Album", date, title)]}
    late, first = tank("Seatbelts", "Netflix Series", "2022"), tank("シートベルツ", "COWBOY BEBOP", "1998")
    queries = []

    def search(query, limit):
        queries.append(query)
        return {"recording-list": [late, first] if "arid:belts" in query else [late]}
    monkeypatch.setattr(music_brainz_fetcher.musicbrainzngs, "search_recordings", search)

    result = get_album_name("SEATBELTS", "Tank!", delay=0)
    assert (result.album, result.year, result.matched_artist) == ("COWBOY BEBOP", 1998, "SEATBELTS")
    assert music_brainz_fetcher.first_appearance_year("SEATBELTS", "Tank!") == 1998
    # Two artists credited so: no telling which one is asked about
    assert music_brainz_fetcher._artist_filed_otherwise([late, tank("Seatbelts", "X", "2000", "other")], "SEATBELTS") is None


def test_the_first_appearance_is_looked_up_by_the_corrected_spelling(monkeypatch):
    # "Da Bog da lažem" is "Dabogda lažem" on MusicBrainz: Spotify's 2026 passed as nothing was known
    hits = [_yu_recording("Dabogda lažem", [_yu_release("Dvoje", "2004", "rg-d")], "Neverne bebe")]
    monkeypatch.setattr(music_brainz_fetcher.musicbrainzngs, "search_recordings", lambda query, limit: {
        "recording-list": hits if "Dabogda" in query else []})
    answer = {"found": True, "corrected_artist": "Neverne bebe", "corrected_title": "Dabogda lažem"}
    monkeypatch.setattr(music_brainz_fetcher, "check_spelling", lambda artist, title: answer)
    assert music_brainz_fetcher.first_appearance_year("Neverne bebe", "Da Bog da lažem") == 2004

    # A spelling MusicBrainz didn't answer about is no "unknown song"
    answer = {"found": None}
    for lookup in (music_brainz_fetcher.first_appearance_year, get_album_name):
        with pytest.raises(music_brainz_fetcher.musicbrainzngs.WebServiceError):
            lookup("Neverne bebe", "Da Bog da lažem")


# ==================== our recording's length and the album its video names (2026-12-31) ====================

def _timed(title, seconds, *releases, first=None, comment=None):
    recording = {**_yu_recording(title, list(releases), "Kat"), "length": str(seconds * 1000)}
    return recording | ({"first-release-date": first} if first else {}) | ({"disambiguation": comment} if comment else {})


def _answers(monkeypatch, by_release, others):
    queries = []

    def search(query, limit):
        queries.append(query)
        return {"recording-list": by_release if "release:" in query else others}
    monkeypatch.setattr(music_brainz_fetcher.musicbrainzngs, "search_recordings", search)
    return queries


def test_the_album_of_a_recording_as_long_as_ours_comes_first():
    # Berlin Manson: 223 s, and the album of a 51 s "first version" got it
    short = _timed("Song", 51, _yu_release("Later", "2020", "rg-1"))
    ours = _timed("Song", 220, _yu_release("Own", "2022", "rg-2"))
    another = _timed("Song", 190, _yu_release("Earlier", "2021", "rg-3"))
    pick = lambda hits, length: music_brainz_fetcher._pick_release_with_entry(hits, "Kat", "Song", length)[0]  # noqa: E731

    assert pick([short, another, ours], 223) == "Own"
    assert pick([short, another, ours], None) == "Later"
    # A clip of no hit's length: as without one, but never the far one while another is left
    assert pick([short, another, ours], 205) == "Earlier"
    assert pick([short], 223) == "Later"
    # "Song II" is another song, however long
    assert pick([_timed("Song II", 223, _yu_release("Two", "2023", "rg-4")), another], 223) == "Earlier"


def test_the_album_the_songs_video_names_wins_in_one_request(monkeypatch):
    # Kat's "Wyrocznia", the live "38 Minutes of Life", got the studio "666"
    live = _timed("Wyrocznia", 213, {**_yu_release("38 Minutes of Life", "1987", "rg-l"), "release-group": {
        "id": "rg-l", "title": "38 Minutes of Life", "primary-type": "Album", "secondary-type-list": ["Live"]}},
        comment="live, 1987")
    studio = _timed("Wyrocznia", 280, _yu_release("666", "1986", "rg-s"))
    queries = _answers(monkeypatch, [live], [studio])

    result = get_album_name("Kat", "Wyrocznia", delay=0, duration_s=213, video_album="38 Minutes of Life")
    assert (result.album, result.year, result.release_kind, result.length_s) == ("38 Minutes of Life", 1987, "live", 213)
    assert len(queries) == 1

    # Named as the song itself: a single's upload, nothing more is asked
    queries.clear()
    assert get_album_name("Kat", "Wyrocznia", delay=0, video_album="Wyrocznia").album == "666"
    assert not any("release:" in query for query in queries)


def test_a_compilation_the_video_names_is_no_album_and_a_later_edition_is_asked_for_its_first_date(monkeypatch):
    best = _timed("Song", 200, {**_yu_release("The Collection", "1985", "rg-c"), "release-group": {
        "id": "rg-c", "title": "The Collection", "primary-type": "Album", "secondary-type-list": ["Compilation"]}})
    own = _timed("Song", 200, _yu_release("Own", "1985", "rg-o"))
    _answers(monkeypatch, [best], [own])
    assert get_album_name("Kat", "Song", delay=0, video_album="The Collection").album == "Own"

    # Чайф's "Оранжевое настроение-II" (1996) is among the hits by its 2003 edition only
    monkeypatch.setattr(music_brainz_fetcher, "_group_first_years", {})
    monkeypatch.setattr(music_brainz_fetcher, "_mb_json", lambda url, params: {
        "first-release-date": "1996" if url.endswith("rg-2") else "2015"})
    reissued = _timed("Song", 178, _yu_release("Mood II", "2003", "rg-2"), first="1996")
    _answers(monkeypatch, [reissued], [own])
    result = get_album_name("Kat", "Song", delay=0, duration_s=178, video_album="Mood-II")
    assert (result.album, result.year) == ("Mood II", 1996)
    anthology = _timed("Song", 178, _yu_release("Mood II", "2015", "rg-3"), first="1996")
    _answers(monkeypatch, [anthology], [own])
    assert get_album_name("Kat", "Song", delay=0, duration_s=178, video_album="Mood II").album == "Own"


def test_a_recordings_own_first_date_dates_the_song(monkeypatch):
    # Kat's "666" (1986): the hits have its 1993 and 2023 editions, the recording says 1986-05
    monkeypatch.setattr(music_brainz_fetcher, "_group_first_years", {})
    monkeypatch.setattr(music_brainz_fetcher, "_mb_json", lambda url, params: {"first-release-date": "1986-05"})
    _answers(monkeypatch, [], [_timed("Czas zemsty", 290, _yu_release("666", "1993", "rg-666"), first="1986-05")])

    result = get_album_name("Kat", "Czas zemsty", delay=0)
    assert (result.album, result.year) == ("666", 1986)


def test_musicbrainzngs_keeps_the_recordings_first_date():
    from xml.etree import ElementTree
    ns = "http://musicbrainz.org/ns/mmd-2.0#"
    element = ElementTree.fromstring(f'<recording xmlns="{ns}" id="r"><title>Song</title>'
                                     "<first-release-date>1986-05</first-release-date></recording>")
    parsed = music_brainz_fetcher.musicbrainzngs.mbxml.parse_recording(element)
    assert (parsed["title"], parsed["first-release-date"]) == ("Song", "1986-05")


def test_a_singles_year_is_of_the_recording_as_long_as_ours(monkeypatch):
    # Toadies' "Possum Kingdom": 1994, an earlier take (296 s) is on a 1992 tape
    _answers(monkeypatch, [], [_timed("Song", 296, _yu_release("Velvet", "1992", "rg-v")),
                               _timed("Song", 309, _yu_release("Rubberneck", "1994", "rg-r"))])

    year = lambda length: music_brainz_fetcher.get_release_year("Kat", "Song", True, delay=0, duration_s=length).year  # noqa: E731
    assert (year(None), year(308)) == (1992, 1994)
