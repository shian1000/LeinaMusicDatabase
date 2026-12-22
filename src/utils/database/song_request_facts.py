"""
What the owner's rules for adding a requested song compare
(song_request_facts(), constants.AUTOMATION_QUESTIONS["song_request"]), and what
holds one back in the automatic pass (inbox_auto.py).
"""

import re

from utils.common.normalizer import fold_diacritics, normalize, normalize_apostrophes
from utils.database.datatables import Song
from utils.database.latin_names import artist_synonyms
from utils.database.song_request_case import SongRequestCase, is_generic_channel_artist, video_info
from utils.database.song_request_musicbrainz import title_as_musicbrainz_spells
from utils.database.song_request_readings import TITLE_ARTIST_SEPARATOR, channel_base_name, known_exactly
from utils.database.song_request_songs import TitleIndex, related_keys


def artist_is_channel(artist: str | None, channel: str | None, matcher) -> bool | None:
    """Whether the request's `artist` is only its video's channel name
    (normalize()d, which folds "𝒫𝑒𝓇𝒻𝓊𝓂𝑒 𝑀𝒶𝒹𝑜𝓃𝓃𝒶"'s math letters too):
    "Bat Orkhon" / "Strange Fruit Lyrics Billie Holiday", "wigwambam" / "Nina
    Simone-I Loves You Porgy" were added under those channels' names by the
    owner's rule "Nowy artysta, krótki film" (2026-12-09). False for a
    channel that does name its artist - " - Topic", a channel affix
    ("JanetJacksonVEVO", channel_base_name()), an artist music.db knows, or
    one MusicBrainz knows by exactly that name (an artist's own channel is
    often called just the artist). None when the channel isn't known or
    MusicBrainz couldn't be asked."""
    if not channel or not artist:
        return None
    if not normalize(channel) or normalize(artist) != normalize(channel):
        return False
    if (re.search(r"\s-\s*topic\s*$", channel, re.IGNORECASE) or is_generic_channel_artist(channel)
            or channel_base_name(channel) is not None or known_exactly(artist, matcher) is not None):
        return False
    from utils.common.musicbrainz_artists import artist_on_musicbrainz
    known = artist_on_musicbrainz(artist)
    return None if known is None else not known


# What a video's title has and a song's title never does, as a word of its own:
# "Strange Fruit Lyrics Billie Holiday" (2026-12-09)
_RAW_TITLE_WORDS_RE = re.compile(
    r"(?<!\w)(?:lyrics?|official\s+(?:music\s+)?video|official\s+audio|music\s+video|video\s*clip)(?!\w)",
    re.IGNORECASE)
# A TV show a video was recorded at: "Sonny and Cher Top of the Pops 1965"
# (Leina Radio cut "I Got You Babe - Sonny and Cher Top of the Pops 1965" at
# its dash, 2026-12-09)
_TV_SHOW_RE = re.compile(
    r"(?<!\w)(?:top of the pops|totp|beat[- ]?club|musikladen|ed sullivan(?: show)?|soul train|american bandstand|"
    r"ready,? steady,? go!?|old grey whistle test|later\.*\s+with jools holland|saturday night live|"
    r"the tonight show|the late show|tiny desk(?: concert)?|ZDF[- ]?Hitparade)(?!\w)",
    re.IGNORECASE)
# A dash run on to both words around it: "Nina Simone-I Loves You Porgy"
_GLUED_DASH_RE = re.compile(r"^(?P<head>[^\-–—]*?\w)[-–—](?P<rest>\w.*)$")


def title_looks_raw(title: str | None, matcher, channel_artist: bool | None = False) -> bool:
    """Whether a request's `title` (as it would be stored) still reads as a
    video's raw title, not a song's: upload words ("Lyrics", "Official
    Video") as words of the title, a TV show ("Top of the Pops"), or
    "<artist>-<title>" with the dash run on to both words, the head an artist
    music.db knows by exactly that name - or any head when the request's
    artist is only the channel's name (`channel_artist`, artist_is_channel()):
    "Nina Simone-I Loves You Porgy", "The Supremes-You Keep Me Hangin' On"
    (2026-12-09). A hyphenated word alone ("Re-Light My Fire") is no such
    head."""
    title = (title or "").strip()
    if not title:
        return False
    if _RAW_TITLE_WORDS_RE.search(title) or _TV_SHOW_RE.search(title):
        return True
    glued = _GLUED_DASH_RE.match(title)
    if glued is None or TITLE_ARTIST_SEPARATOR.search(title):
        return False
    head = glued["head"].strip()
    return known_exactly(head, matcher) is not None or bool(channel_artist and " " in head)


def _closest_title_of(artist, title: str) -> float:
    """How alike `title` and the most alike title of `artist`'s own songs
    are (0-1, normalized); 0.0 for an artist the database doesn't have.
    closest_song_score compares the whole database, mostly by title: another
    artist's "Wena" scored 1.0 for Kaliber 44's, while Voo Voo's own
    "Czas pomyka II" (0.88) is what made the added "czas pomyka" doubtful
    (2026-11-21)."""
    from utils.common.text_utils import similarity

    if artist is None:
        return 0.0
    wanted = normalize(title)
    scores = [similarity(wanted, normalize(song.title)) for song in artist.songs if song.title]
    return round(max(scores, default=0.0), 3)


def twin_of_added_song(session, taken: list, matcher) -> dict[int, str]:
    """The requests of one automatic run not to add with the rest, by index
    of `taken` ((case, artist, title) each, in order), with why: one that
    would add the title (normalized, as the import would store it) another
    one of the run adds first for an artist of a related name
    (related_artist_names(), or the same database artist), or that an
    artist of a related name other than its own has in the database already
    - the same song, most likely, under the band's two names. An artist the
    matcher doesn't find is also related to a name its own ends with by
    whole words ("Carlos Santana" / "Santana"). They wait for the owner's
    review."""
    if not taken:
        return {}
    from utils.database.datatables import Artist

    artists = [(artist, [normalize(n) for n in (artist.name, *artist_synonyms(artist))])
               for artist in session.query(Artist)]
    twins, kept = {}, []
    for i, (case, artist, title) in enumerate(taken):
        key, wanted = normalize(case.metadata(artist, title).title), normalize(artist)
        own = matcher.artist(artist)
        ending = own is None
        earlier = next(((a, t) for a, t, k, o in kept if k == key and (
            related_keys(wanted, normalize(a), ending) or (own is not None and o is not None and own.id == o.id))),
            None)
        if earlier is not None:
            twins[i] = f'another request of this run adds "{earlier[0]} - {earlier[1]}" - the same song?'
            continue
        other = next((db_artist for db_artist, names in artists
                      if (own is None or db_artist.id != own.id)
                      and any(related_keys(wanted, n, ending) for n in names)
                      and any(normalize(song.title or "") == key for song in db_artist.songs)), None)
        if other is not None:
            twins[i] = f'the database\'s "{other.name}" (#{other.id}) has "{title}" already - the same song?'
            continue
        kept.append((artist, title, key, own))
    return twins


_DASHES_RE = re.compile(r"[\u2010-\u2015\u2212]")
_QUOTES_RE = re.compile(r"[“”„«»]")


def _spelled_alike_key(text: str) -> str:
    """`text` with only what tells no title apart evened out: case, accents,
    apostrophe, dash and quote characters, spaces."""
    text = normalize_apostrophes(fold_diacritics(text or "")).casefold()
    return " ".join(_QUOTES_RE.sub('"', _DASHES_RE.sub("-", text)).split())


def _stored_title_similarity(stored: str, musicbrainz: str) -> float:
    """How alike the title as it would be stored and MusicBrainz's are (0-1),
    by more than normalize(), which drops every bracket and symbol: check_spelling()
    rated "(∆) Breezeblocks" 1.0 against "Breezeblocks", so the owner's rule
    ("MusicBrainz agrees", title similarity >= 0.99) added the title MusicBrainz
    doesn't have (2026-11-22). 1.0 when they differ only as
    _spelled_alike_key() evens out."""
    from utils.common.text_utils import similarity

    a, b = _spelled_alike_key(stored), _spelled_alike_key(musicbrainz)
    return 1.0 if a == b else round(similarity(a, b), 3)


def same_title_other_artist(case: SongRequestCase, artist: str, title: str, matcher,
                            titles: TitleIndex) -> list[Song]:
    """The database's songs titled as the requested song would be stored
    (normalized; other titles and Latin forms counted) whose main artist
    isn't the request's own: "Виктор Цой" / "Группа Крови" next to "Кино" /
    "Группа крови" - Цой being Кино's singer, the automatic pass added a
    duplicate (2026-12-02)."""
    own = matcher.artist(artist) if artist else None
    stored = case.metadata(artist, title).title
    found = {s.id: s for t in {title, stored} for s in titles.songs(t)}
    return [s for s in found.values() if own is None or s.artist_id != own.id]


def artist_looks_joined(artist: str, matcher) -> bool | None:
    """Whether the import would make `artist` a new artist its split review
    proposes splitting (artist_splitting.proposed_split_of_new_name()) and
    the name isn't likelier one act's own (looks_like_one_band(): "Hall &
    Oates", "Sonny & Cher" stay whole) - the automatic pass, ticking nothing
    there, would add "Gloria Estefan, Miami Sound Machine" as one artist
    (2026-12-09). None when MusicBrainz couldn't tell."""
    from utils.database.artist_splitting import looks_like_one_band, proposed_split_of_new_name
    candidate = proposed_split_of_new_name(getattr(matcher, "session", None), artist)
    if candidate is None:
        return False
    one_band = looks_like_one_band(candidate)
    return None if one_band is None else not one_band


def song_request_facts(case: SongRequestCase, artist: str, title: str, senders: dict, matcher,
                       sender_may_add: bool, titles: TitleIndex | None = None) -> dict:
    """What the owner's rules for adding a requested song compare
    (constants.AUTOMATION_QUESTIONS["song_request"]), for the song as it
    would be added (`artist` - `title`). Asks MusicBrainz (check_spelling(),
    cached on disk). When MusicBrainz couldn't be reached, its facts are
    unknown (None) - musicbrainz_found too, so no rule holds on them.
    The video's channel comes from yt-dlp (video_info(), once per run) for
    artist_is_channel. `titles`: the songs by title, for
    same_title_other_artist (None without)."""
    from utils.common.text_utils import check_spelling, spelling_lookup_failed

    spelling = check_spelling(artist, title)
    found = None if spelling_lookup_failed(spelling) else bool(spelling.get("found"))
    title_similarity = spelling.get("title_similarity") if found else None
    if title_similarity is not None and spelling.get("corrected_title"):
        title_similarity = min(title_similarity, _stored_title_similarity(
            case.metadata(artist, title_as_musicbrainz_spells(artist, title)).title,
            case.metadata(artist, spelling["corrected_title"]).title))
    guesses = matcher.best_guesses(case.metadata(artist, title), 1, 0.0)
    users = {senders.get(r.file_name) for r in case.reports} - {None}
    known = known_exactly(artist, matcher)
    info = video_info(case) if case.youtube_video_ids else None
    channel_artist = artist_is_channel(artist, (info.get("channel") or info.get("uploader")) if info else None,
                                       matcher)
    return {
        "musicbrainz_found": found,
        "musicbrainz_title_similarity": title_similarity,
        "musicbrainz_artist_similarity": spelling.get("artist_similarity") if found else None,
        "musicbrainz_score": spelling.get("mb_score") if found else None,
        "artist_known": known is not None,
        "closest_song_score": round(guesses[0][1], 3) if guesses else 0.0,
        "closest_song_of_artist_score": _closest_title_of(known, title),
        "same_title_other_artist": (bool(same_title_other_artist(case, artist, title, matcher, titles))
                                    if titles is not None else None),
        "artist_is_channel": channel_artist,
        "title_looks_raw": title_looks_raw(case.metadata(artist, title).title, matcher, channel_artist),
        "artist_looks_joined": known is None and artist_looks_joined(artist, matcher),
        "has_youtube_video": bool(case.youtube_video_ids),
        "video_minutes": round(case.duration_s / 60, 1) if case.duration_s else None,
        "names_from": case.suggested_from if case.suggested == (artist, title) else "the request",
        "requests": len(case.reports),
        "users": len(users),
        "logged_in": senders.get(case.latest.file_name) is not None,
        "sender_may_add_songs": sender_may_add,
    }
