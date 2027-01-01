"""
Songs Leina Radio asked to have added (the `song_requests` table of a request
file, app handoff docs/handoffs/musicdatabase-song-requests.md, answer
docs/handoffs/song-requests-for-musicdatabaseapp.md): a track the phone
played that music.db doesn't have - a YouTube video, a Spotify track or a file
on the phone - by its title and artist as the phone showed them. Nothing here
asks anything (ADR-0001); the review is utils/ui/inbox_request_review.py.

Adding a song was never automatic (the owner's decision, 2026-10-18) until
the owner's own rules (2026-11-13): the automatic pass (inbox_auto.py) adds
one only when a rule of the owner's for "song_request" (Settings ->
Automation -> "My rules") holds for its facts (song_request_facts()). Else
the owner adds it (through the import, run_import_batch(), which looks it up
like any other import), skips it for later, or rejects it. A rejected song goes to
music.db's rejected_song_requests (migration 0015), which the phone reads, so
it doesn't ask for that song again. A song found in the database or added goes
to settled_song_requests (migration 0024) with the song's id, one row per way
the phone named it: Leina Radio recognises its track as that song from the
next copy on even when nothing else connects them (a file on the phone with
no video, names its matcher can't reconcile), and a later request matching a
row is settled as that song without matching again. A requested song being
deleted can take its requests along as rejections (reject_settled_requests());
the ones added as a song deleted earlier are found again for the review by
deleted_song_requests() (song_request_rejections.py).

Cases: one per song, by normalized artist + title, from every report of
every file. Settled without asking (the automatic pass too):
- the song is in the database already (the phone's music.db was older, or
  the phone didn't recognise it) - LocalSongMatcher (a loose match is only
  offered, song_in_database()), or its YouTube video is a song's link; the request's videos become that song's (its link when it
  has none, else additional videos, as plan_video_links() allows), so Leina
  Radio recognises them from the next copy on (owner's choice, 2026-11-17:
  "Renata Przemyk - Aniolek" was settled so, its video kept nowhere, and
  the playlist holding it showed the song as not in the database);
- it was rejected before (a rejected_song_requests row with the same artist +
  title, YouTube video or Spotify track);
- it was settled before (a settled_song_requests row matching so) - as that
  song.

The parts, each in a module of its own: the case itself (song_request_case.py),
what its names may stand for (song_request_readings.py), the database's song it
may be (song_request_songs.py), MusicBrainz's suggestion for the review
(song_request_musicbrainz.py), what the owner's rules compare
(song_request_facts.py), rejected and deleted songs' requests
(song_request_rejections.py). Here: collecting and settling the cases.
"""

import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from itertools import islice

from sqlalchemy import inspect as sa_inspect

from config.constants import ADDITIONAL_VIDEO_IMPORT, VIDEO_CHECK_MAX_UNKNOWN, VIDEO_CHECK_WORKERS
from utils.common.debug import flog, mlog
from utils.common.normalizer import fold_diacritics, normalize
from utils.database.additional_videos import apply_video_links, plan_video_links
from utils.database.datatables import RejectedSongRequest, SettledSongRequest, Song
from utils.database.inbox_requests import RequestFile, load_decisions, now_iso, read_request_file
from utils.database.song_request_case import (
    ADD,
    ALREADY_IN_DATABASE,
    REJECTED_BEFORE,
    SOURCE_SPOTIFY,
    SongRequestCase,
    ask_api_about_videos,
    case_key,
    spotify_track_url,
    video_channel,
)
from utils.database.song_request_musicbrainz import MusicBrainzLookups, suggest_from_musicbrainz
from utils.database.song_request_readings import (
    BRACKETED,
    SUGGESTED_FROM_ARTIST_FIELD,
    SUGGESTED_FROM_CHANNEL_START,
    SUGGESTED_FROM_CLEANED,
    SUGGESTED_FROM_CO_ARTIST,
    SUGGESTED_FROM_JOINED,
    SUGGESTED_FROM_PIPE,
    SUGGESTED_FROM_SPOTIFY,
    SUGGESTED_FROM_SWAP,
    SUGGESTED_FROM_TITLE,
    artist_field_reading,
    cleaned_reading,
    co_artist_reading,
    guessed_against_video,
    known_at_channel_start,
    spotify_credits,
    suggest_from_channel_spelling,
    suggested_artist_title,
    video_readings,
    without_channel_titled,
)
from utils.database.song_request_rejections import request_keys, request_rows
from utils.database.song_request_songs import (
    ArtistNames,
    LibraryFiles,
    TitleIndex,
    drop_implausible_readings,
    joined_title_song,
    library_file_song,
    named_artist_song,
    offer_named_song,
    overlooked_song,
    performers_cover_inside,
    possible_doubt,
    possible_song,
    recording_as_long,
    song_in_database,
    video_titled_song,
)


def collect_song_request_cases(session, requests: list[RequestFile], lookups: "RequestLookups | None" = None,
                               fetch: bool = True, video_check=None) -> list[SongRequestCase]:
    """Group every supported file's song requests by song and settle what
    needs no answer (the videos of songs found in the database saved on
    them, see _settle(); the caller commits). Order: first report first. `lookups`:
    the run's, to go on using them for the cases left. `fetch` = False
    asks YouTube nothing (a video's description or title and channel).
    MusicBrainz isn't asked here: the review asks it for one case at a time,
    right before showing it (suggest_from_musicbrainz()) - asked for every
    case first, 24 requests kept the owner waiting ~12 minutes (2026-11-26).
    `video_check` (video id -> plays: True / False / None unknown, e.g.
    VideoCheck()): asked before a request's video is saved on the song it
    already is - one that doesn't play isn't saved (_settle()); None saves
    them unasked (the read-only `mdcli requests list`, tests)."""
    cases: dict[str, SongRequestCase] = {}
    for request in requests:
        if not request.supported:
            continue
        for report in request.song_requests:
            key = case_key(report.artist, report.title, report.youtube_video_id)
            cases.setdefault(key, SongRequestCase([])).reports.append(report)
    if not cases:
        return []
    fill_video_lengths(session, cases.values(), ask_youtube=fetch)
    if fetch:
        ask_api_about_videos(cases.values())

    lookups = lookups or RequestLookups(session)
    matcher, titles, names = lookups.matcher, lookups.titles, lookups.names
    known = request_rows(session, RejectedSongRequest), request_rows(session, SettledSongRequest)
    for key, case in cases.items():
        if case.latest.source == SOURCE_SPOTIFY:
            # Spotify's artist is a real credit, never a channel: nothing
            # to read out of the title ("Petite Meller" / "High Forever"
            # was "The High - Forever")
            case.suggested = spotify_credits(case.latest.artist, case.latest.title)
            case.suggested_from = SUGGESTED_FROM_SPOTIFY if case.suggested else None
        else:
            case.suggested = suggested_artist_title(case.latest.artist, case.latest.title, matcher)
            if case.suggested and fetch and guessed_against_video(case, matcher):
                case.suggested = None
            if case.suggested:
                case.suggested_from = _suggestion_source(case, matcher)
            elif (joined := joined_title_song(case, matcher, titles)) is not None:
                song, sure = joined
                if sure:
                    case.suggested, case.suggested_from = (song.artist.name, song.title), SUGGESTED_FROM_JOINED
                else:
                    case.possible = song, SUGGESTED_FROM_JOINED
        if not case.suggested and (cleaned := cleaned_reading(case)) is not None:
            case.suggested, case.suggested_from = cleaned, SUGGESTED_FROM_CLEANED
        if _settle(session, case, known, lookups, video_check):
            continue
        case.possible = case.possible or possible_song(case, matcher, titles)
        if not fetch:
            continue
        for readings, source in video_readings(session, case, matcher):
            (case.suggested, *case.also_suggested), case.suggested_from = readings, source
            if _settle(session, case, known, lookups, video_check) or source != SUGGESTED_FROM_PIPE:
                break
        else:
            _drop_channel_titled(case)
    for case in cases.values():
        if not case.pending:
            continue
        # Last, with the video data the steps above fetched
        case.possible = ((performers_cover_inside(case, matcher, by_channel=True) if fetch else None)
                         or case.possible or named_artist_song(case, names, titles, fetch)
                         or library_file_song(case, matcher, lookups.files, names, fetch)
                         or video_titled_song(case, titles)
                         or overlooked_song(case, matcher, titles, lookups.files))
        case.possible = recording_as_long(case, case.possible, lookups.files)
        if case.possible is not None:
            # The length says less than a doubt already there: not compared then
            files = None if case.possible_doubt else lookups.files
            case.possible_doubt = possible_doubt(case, case.possible[0], names, fetch, files) or case.possible_doubt
        drop_implausible_readings(case)
    return list(cases.values())


def _drop_channel_titled(case: SongRequestCase) -> None:
    """The case's readings less those titled with its video's channel name
    (without_channel_titled()); the channel is asked of yt-dlp only when a
    reading is titled with the request's artist, as a swap is."""
    asked = normalize(case.latest.artist or "")
    if not asked or not any(normalize(BRACKETED.sub("", t or "")) == asked for _, t in case.suggestions):
        return
    left = without_channel_titled(case.suggestions, video_channel(case))
    if len(left) == len(case.suggestions):
        return
    if case.suggested not in left:
        case.suggested, case.suggested_from = (left[0], case.suggested_from) if left else (None, None)
        left = left[1:]
    case.also_suggested = [r for r in left if r != case.suggested]


def fill_video_lengths(session, cases, ask_youtube: bool = True) -> None:
    """Gives the cases whose length Leina Radio didn't send (140 of 341 added
    requests by 2026-12-03) their video's length, so the owner's rules on
    video_minutes can hold: music.db's youtube_video_durations first, then
    YouTube's Data API for the rest, all cases' videos in one batched
    videos.list (video_durations.video_durations(); what it gets is stored
    in `session`, which the caller commits - or rolls back). Without the API
    (no key or token, an error) the rest stays unknown; a live stream's 0
    isn't a length. `ask_youtube` False reads only music.db."""
    from utils.database.video_durations import stored_video_durations, video_durations

    wanted = [c for c in cases if c.duration_s is None and c.youtube_video_ids]
    ids = [v for c in wanted for v in c.youtube_video_ids]
    if not ids:
        return
    lengths = None
    if ask_youtube:
        try:
            lengths = video_durations(session, ids, commit=False)
        except Exception as exc:
            flog(f"Inbox song requests: the videos' lengths couldn't be asked: {exc}")
    if lengths is None:  # what was stored before an error counts
        try:
            lengths = stored_video_durations(session, ids)
        except Exception as exc:
            flog(f"Inbox song requests: music.db's video lengths couldn't be read: {exc}")
            return
    for case in wanted:
        case.video_length_s = next((lengths[v] for v in case.youtube_video_ids if (lengths.get(v) or 0) > 0), None)


def _suggestion_source(case: SongRequestCase, matcher) -> str:
    """Where suggested_artist_title()'s reading of the case comes from."""
    artist, title = case.latest.artist, case.latest.title
    if artist_field_reading(artist, title, matcher) is not None:
        return SUGGESTED_FROM_ARTIST_FIELD
    if BRACKETED.sub("", case.suggested[1]).strip() == artist:
        return SUGGESTED_FROM_SWAP
    if (title and case.suggested[1] == title and (known := known_at_channel_start(artist, matcher)) is not None
            and case.suggested[0] == known.name):
        return SUGGESTED_FROM_CHANNEL_START
    if co_artist_reading(artist, title or "", matcher) == case.suggested:
        return SUGGESTED_FROM_CO_ARTIST
    return SUGGESTED_FROM_TITLE


class RequestLookups:
    """What one run over song requests looks songs up with, each index read
    at its first use and shared by every step of the run: `matcher`
    (LocalSongMatcher), `titles`, `names`, the library's `files` and MusicBrainz's `musicbrainz`."""

    def __init__(self, session, matcher=None):
        from utils.discoveries.import_engine import LocalSongMatcher

        self.matcher = matcher or LocalSongMatcher(session)
        self.titles = TitleIndex(session)
        self.names = ArtistNames(session)
        self.files = LibraryFiles(session)
        self.musicbrainz = MusicBrainzLookups()

    def suggest(self, case: SongRequestCase) -> None:
        """For the owner's review, right before the case is shown - one at a
        time, never all of them before the first question: the song it names
        (offer_named_song()), then the channel's name for a stylised artist,
        else MusicBrainz's suggestion."""
        offer_named_song(case, self.names, self.titles, self.matcher, self.files)
        if not suggest_from_channel_spelling(case, self.matcher):
            suggest_from_musicbrainz(case, self.matcher, self.musicbrainz)


class VideoCheck:
    """Whether a request's video plays, yt-dlp's video_playability() once
    per video per run - True plays, False doesn't (gone, or "UNPLAYABLE" as
    PocketMonstersMusic's Pokémon uploads, 2026-12-11), None unknown."""

    def __init__(self, ask=None):
        self.ask = ask
        self.known: dict = {}

    def __call__(self, video_id: str) -> bool | None:
        if video_id not in self.known:
            self.known[video_id] = (self.ask or video_plays)(video_id)
        return self.known[video_id]

    def ask_all(self, video_ids, progress=None) -> None:
        """Asks about these videos a few at a time, before they're needed one by one. Once
        VIDEO_CHECK_MAX_UNKNOWN get no answer (YouTube may be blocking) no more are started: those
        are left to __call__(). `progress(done, all)` after each answer."""
        ids = [v for v in dict.fromkeys(video_ids) if v and v not in self.known]
        ask = self.ask or video_plays
        waiting = iter(ids)
        with ThreadPoolExecutor(VIDEO_CHECK_WORKERS) as pool:
            running = {pool.submit(ask, v): v for v in islice(waiting, VIDEO_CHECK_WORKERS)}
            done = unknown = 0
            while running:
                finished = next(as_completed(running))
                self.known[running.pop(finished)] = answer = finished.result()
                done, unknown = done + 1, unknown + (answer is None)
                if progress is not None:
                    progress(done, len(ids))
                if unknown < VIDEO_CHECK_MAX_UNKNOWN and (following := next(waiting, None)):
                    running[pool.submit(ask, following)] = following


def video_plays(video_id: str) -> bool | None:
    """yt-dlp's answer (manage_youtube_playlists.video_playability()); tests
    replace it (conftest: unknown, never the network)."""
    from utils.youtube.manage_youtube_playlists import video_playability
    return video_playability(video_id)


def _playable_links(session, case: SongRequestCase, links: list, video_check) -> list:
    """The planned links whose video `video_check` doesn't find unplayable
    (unplayable_videos()). The request stays settled: the song is in the
    database, only its video is no good."""
    bad = unplayable_videos(session, case, [link.video_id for link in links], video_check)
    return [link for link in links if link.video_id not in bad]


def unplayable_videos(session, case: SongRequestCase, video_ids: list | None = None, video_check=None) -> list:
    """Those of `video_ids` (the case's videos by default) `video_check`
    (VideoCheck(); None asks nothing) finds unplayable: remembered in
    bad_youtube_videos (as the dead-link checks do,
    inbox_requests.check_link_cases()) so neither a later request nor the
    phone uses them, and listed in case.videos_unplayable, which
    metadata() then leaves out - an import never saves one either
    (2026-12-18: bFeBa0ly4EA, "Video unavailable", became a song's link
    through the review). Unknown (YouTube blocked the check) keeps it, as
    before."""
    if video_check is None:
        return []
    from config.constants import BAD_VIDEO_UNPLAYABLE
    from utils.database.inbox_requests import mark_bad_videos
    ids = case.youtube_video_ids if video_ids is None else video_ids
    bad = [v for v in dict.fromkeys(ids) if v not in case.videos_unplayable and video_check(v) is False]
    if bad:
        mark_bad_videos(session, bad, BAD_VIDEO_UNPLAYABLE)
        case.videos_unplayable = [*case.videos_unplayable, *bad]
        flog(f"Inbox song request {case.latest.artist} - {case.latest.title}: not saving "
             f"{', '.join(bad)}{f' on #{case.existing.id}' if case.existing else ''}, it doesn't play")
    return [v for v in ids if v in case.videos_unplayable]


def _settle(session, case: SongRequestCase, known: tuple, lookups: "RequestLookups", video_check=None) -> bool:
    """Settle the case if it was rejected before, settled before or is in
    the database already (by any of its suggestions too; it then goes to
    settled_song_requests and its videos are saved on that song, flushed -
    the caller commits); whether it was. `known`: request_rows() of
    rejected_song_requests and settled_song_requests."""
    rejected, settled = known
    keys = [*(k for r in case.reports for k in request_keys(r.artist, r.title, r.youtube_video_id,
                                                                r.spotify_track_id)),
            *(k for s in case.suggestions for k in request_keys(*s, case.latest.youtube_video_id))]
    if any(k in rejected for k in keys):
        case.status = REJECTED_BEFORE
        return True
    case.existing = (next((song for k in keys if k in settled and (song := session.get(Song, settled[k]))), None)
                     or song_in_database(session, case, lookups.matcher, lookups.files))
    if case.existing is not None:
        case.status = ALREADY_IN_DATABASE
        record_settled_request(session, case, case.existing.id)
        if case.spotify_track_ids and not case.existing.spotify_url:
            case.existing.spotify_url = spotify_track_url(case.spotify_track_ids[0])
        plan = plan_video_links(session, [(case.existing.id, v, False) for v in case.youtube_video_ids])
        case.videos_saved = apply_video_links(session, _playable_links(session, case, plan.links, video_check),
                                              ADDITIONAL_VIDEO_IMPORT)
        return True
    return False


def settle_as_song(session, case: SongRequestCase, song: Song, video_check=None) -> None:
    """The owner says the request is `song`, already in the database (the
    review's "It is #id ... already", offered for case.possible): settled as
    _settle() settles one found by itself - settled_song_requests, its
    videos and Spotify track saved on the song - and the answer recorded
    as added as that song (found_in_database), so deleting the song later
    finds the request again (deleted_song_requests()). `video_check`: as
    _settle()'s, a video that doesn't play isn't saved. The caller commits."""
    case.existing = song
    record_settled_request(session, case, song.id)
    if case.spotify_track_ids and not song.spotify_url:
        song.spotify_url = spotify_track_url(case.spotify_track_ids[0])
    plan = plan_video_links(session, [(song.id, v, False) for v in case.youtube_video_ids])
    case.videos_saved = apply_video_links(session, _playable_links(session, case, plan.links, video_check),
                                          ADDITIONAL_VIDEO_IMPORT)
    case.decide(ADD, session, found_in_database=True,
             added_as={"artist": song.artist.name if song.artist else None, "title": song.title, "song_id": song.id})


def record_settled_request(session, case: SongRequestCase, song_id: int) -> None:
    """The case is song `song_id`: in settled_song_requests, one row per
    distinct way the phone named it not there yet. The caller commits."""
    stored = {(r.artist, r.title, r.youtube_video_id, r.spotify_track_id): r
              for r in session.query(SettledSongRequest).filter(
                  SettledSongRequest.title.in_({r.title for r in case.reports}))}
    for report in case.reports:
        row = (report.artist, report.title, report.youtube_video_id, report.spotify_track_id)
        if row in stored:
            stored[row].song_id = song_id
            continue
        stored[row] = SettledSongRequest(artist=report.artist, title=report.title,
                                         youtube_video_id=report.youtube_video_id,
                                         spotify_track_id=report.spotify_track_id, song_id=song_id,
                                         settled_at=now_iso())
        session.add(stored[row])


SETTLED_REQUESTS_MIGRATION = "0024_settled_song_requests.sql"


def backfill_settled_requests(session, requests: list[RequestFile], decisions: dict,
                              lookups: "RequestLookups | None" = None) -> int:
    """settled_song_requests for requests settled before it existed
    (migration 0024; main.py runs it once, for Inbox/processed/): the cases
    collect_song_request_cases() settles now (YouTube not asked), and those
    added then - as the decision recorded it (its song_id, else the song its
    `added_as` names now). How many cases went in; the caller commits."""
    lookups = lookups or RequestLookups(session)
    cases = collect_song_request_cases(session, requests, lookups, fetch=False)
    settled = 0
    for case in cases:
        if case.status == ALREADY_IN_DATABASE:
            settled += 1
            continue
        added = (decisions.get(case.key) or {}).get("added_as") if case.pending else None
        if not added or not added.get("title"):
            continue
        song = (session.get(Song, added["song_id"]) if added.get("song_id")
                else lookups.matcher.match(case.metadata(added.get("artist"), added["title"])))
        if song is not None:
            record_settled_request(session, case, song.id)
            settled += 1
    return settled


def run_settled_requests_backfill() -> None:
    """Startup hook (main.py), run once right after migration 0024 lands."""
    from utils.database.inbox_requests import PROCESSED, _request_paths, inbox_available, load_decisions, read_request_file
    from utils.database.music_db_manager import get_music_session

    if not inbox_available():
        flog("settled_song_requests: the inbox isn't there (data drive), nothing backfilled")
        return
    session = get_music_session()
    try:
        requests = [read_request_file(path) for path in _request_paths(PROCESSED)]
        count = backfill_settled_requests(session, requests, load_decisions())
        session.commit()
        mlog(f"settled_song_requests: {count} song request(s) Leina Radio sent earlier recorded as their songs")
    except Exception as exc:
        session.rollback()
        flog(f"settled_song_requests: backfill failed: {exc!r}")
    finally:
        session.close()


def videos_saved_text(case: SongRequestCase) -> str:
    """What _settle() saved of the request's videos, as shown; "" for nothing."""
    main, added = case.videos_saved
    return ", ".join((["its video saved as the song's link"] if main else [])
                     + ([f"{added} video(s) saved as the song's additional videos"] if added else []))


_TRAILING_BRACKET_RE = re.compile(r"\s*[\[(]([^\[\]()]+)[\])]\s*$")


def requested_title_without_album(song: Song, album: str | None) -> str | None:
    """`song`'s title without a last bracket that only names `album` (case and
    accents aside), for a song a Leina Radio request settled
    (settled_song_requests) - its title was a video's: "Mandalay - Another
    [Empathy]" with album "Empathy" found -> "Another" (2026-11-25). None
    for any other song or title."""
    match = _TRAILING_BRACKET_RE.search(song.title or "") if album else None
    if match is None or not getattr(song, "id", None):
        return None
    def key(text):
        return " ".join(fold_diacritics(text).casefold().split())
    rest = song.title[:match.start()].strip()
    state = sa_inspect(song, raiseerr=False)
    if not rest or key(match[1]) != key(album) or state is None or state.session is None:
        return None
    requested = state.session.query(SettledSongRequest.id).filter(SettledSongRequest.song_id == song.id).first()
    return rest if requested is not None else None


def mark_song_added(session, case: SongRequestCase, artist: str | None, title: str, song_id: int,
                    by: str | None = None) -> None:
    """The import made song `song_id` of the request (added it, or found it
    there after all), as `artist` - `title`; only then - one it left out
    stays open. Recorded in settled_song_requests; the decision is saved
    when `session` commits (the caller commits). `by` = "auto" for the
    automatic pass."""
    record_settled_request(session, case, song_id)
    case.decide(ADD, session, added_as={"artist": artist, "title": title, "song_id": song_id},
             **({"by": by} if by else {}))
