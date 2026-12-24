"""Songs' languages (songs.language).

Manage database -> "Unify language and country names": one checkbox list of
the stored languages and artists' origins whose spelling isn't the one kept
(languages.spelling_fixes()), all ticked.

Fill missing data -> "Languages": the get_language() modules (Settings ->
Discovery modules -> Languages) for the songs without one - only once their
lyrics are stored, that the Lyrics step is done with, or that every lyrics
module on has answered for, however long ago (_after_lyrics(); the rest wait for the Lyrics step, unmarked - owner,
2026-12-15) - at most max-songs-per-fetch of them a run (the rest unmarked,
taken next time); unattended, the stored lyrics of every song waiting are read
first, whatever that limit (_read_stored_lyrics()). The local ones (the stored lyrics read by langdetect)
first, then the sites for those still without a sure answer. Saved at
once: what a site says, and a reading of the lyrics with LANGUAGE_DETECT_SURE
in a language the artist isn't known not to sing. Asked at the end in one
list: the other readings, what a never_sure source found (YouTube's audio
language, last of the modules), and for a song nothing knows the language nearly all
its artist's other songs have (LANGUAGE_ARTIST_MIN_SONGS / _SHARE) - ticked
when the artist sings that language in at least half its songs. A Serbian /
Croatian / Bosnian answer that neither the artist's country nor the year
settles (language_names.yugoslav_language(), any module's) is never saved nor
guessed: the owner is asked whether to type those by hand now or look them up
again once the artists' origins are known (owner's choice, 2026-11-19). A
cover that isn't translated takes its original's stored language before any
module is asked, saved at once (languages.original_language(), owner's rule,
2026-11-20), and the Serbian / Croatian / Bosnian rule goes by its original's
year and artist (languages.words_basis()).
"""

import random
from dataclasses import dataclass, replace

from config.constants import LANGUAGE_ARTIST_MIN_SHARE, LANGUAGE_ARTIST_MIN_SONGS, LANGUAGE_INSTRUMENTAL
from utils.database.done_checks import Question, done_ids, mark_done
from utils.common.language_names import is_yugoslav, language_label, may_be_translation, yugoslav_language
from utils.common.output import escape, review_header, show
from utils.database.database_sessions import open_and_set_global_database_sessions, submit_global_database_session
from utils.database.fetch_data_settings import load_max_songs_per_fetch
from utils.database.languages import (apply_spelling_fix, artist_languages, artist_main_language, artist_share,
                                      has_language,
                                      original_language, songs_missing_language, spelling_fixes, words_artist,
                                      words_basis)
from utils.discoveries.discoveries_manager import discover_language, load_discovery_modules
from utils.database.lyrics_store import lyrics_db_session, songs_missing_lyrics
from utils.discoveries.discovery_settings import LANGUAGES, LYRICS
from utils.ui.prompts import ask_yes_no, stop_requested, tick_items, type_each, unattended_now


_ROWS = {"language": ("song", "songs"), "origin": ("artist", "artists")}


def _describe(fix) -> str:
    field, old, new, count = fix
    one, many = _ROWS[field]
    new = language_label(new) if field == "language" else new
    return f"{field}: {old!r}  ->  {new or '(not set)'}  ({count} {one if count == 1 else many})"


def unify_language_and_country_names() -> int:
    """Returns how many songs and artists were changed."""
    music_session, _ = open_and_set_global_database_sessions()
    fixes = [(field, *fix) for field in _ROWS for fix in spelling_fixes(music_session, field)]
    if not fixes:
        show("Every language and country is stored in its one spelling.")
        return 0

    review_header(f"REVIEW: {len(fixes)} spelling(s) of languages and countries to unify",
                  "Languages as their ISO 639-3 codes ('Polish', 'pl' -> 'pol'), other separators, countries in "
                  "one English form ('United Kingdom - England'), and origins that aren't a place cleared - "
                  "Leina Radio counts and searches by the exact value.")
    picked = tick_items("Tick the spellings to change (space toggles, enter confirms):",
                        fixes, _describe, checked=True)
    if picked is None:
        show("Aborted, nothing changed.")
        return 0

    changed = sum(apply_spelling_fix(music_session, field, old) for field, old, _, _ in picked)
    submit_global_database_session()
    show(f"Changed {changed} song(s) and artist(s).")
    return changed


@dataclass
class LanguageProposal:
    """A language to ask the owner about. confidence: the lyrics reading's;
    module: the one that found it, None for the artist's other songs' language."""
    song: object
    language: str
    from_lyrics: bool
    confidence: float | None
    artist_share: float
    artist_songs: int
    module: str | None = None

    def facts(self) -> dict:
        return {"language": self.language, "from_lyrics": self.from_lyrics, "confidence": self.confidence,
                "artist_share": round(self.artist_share, 3), "artist_songs": self.artist_songs,
                "module": self.module}

    @property
    def checked(self) -> bool:
        return (self.artist_share >= (LANGUAGE_ARTIST_MIN_SHARE if self.module is None else 0.5)
                and not may_be_translation(self.song.title, self.language))

    def label(self) -> str:
        source = f"lyrics, {self.confidence:.2f}" if self.from_lyrics else self.module or "the artist's other songs"
        known = f"; the artist: {round(self.artist_share * self.artist_songs)}/{self.artist_songs} songs" \
            if self.artist_songs else ""
        note = "; the lyrics may be a translation" if self.from_lyrics and may_be_translation(
            self.song.title, self.language) else ""
        return f"{self.song.artist.name} - {self.song.title}  ->  {language_label(self.language)}  ({source}{known}{note})"


def _proposal(song, match, counts: dict) -> LanguageProposal:
    share, songs = artist_share(counts.get(song.artist_id), match.result.language)
    return LanguageProposal(song, match.result.language, not match.result.never_sure, match.result.confidence,
                            share, songs, match.module_id)


def _foreign(song, match, counts: dict) -> bool:
    """A reading of the lyrics in a language none of the artist's songs has
    (romaji read as Swahili, Belarusian as Russian), however sure langdetect is.
    "Instrumental" is no reading: the lyrics are stored as having no words, and
    `counts` leaves such songs out, so no artist would ever have it."""
    if match.result.language == LANGUAGE_INSTRUMENTAL:
        return False
    share, songs = artist_share(counts.get(song.artist_id), match.result.language)
    return match.result.from_song and songs >= LANGUAGE_ARTIST_MIN_SONGS and share == 0


def _country_rule(song, match):
    """A site's (or YouTube's) Serbian / Croatian / Bosnian answer under the
    owner's rule (the stored lyrics' reading has had it already, with the text)."""
    result = match.result
    if (result.from_song and not result.never_sure) or not is_yugoslav(result.language):
        return match
    decided = yugoslav_language("", *words_basis(song))
    found = replace(result, language=decided) if decided else replace(result, needs_origin=True)
    return replace(match, result=found, sure=match.sure and decided is not None)


def _from_originals(songs: list) -> list:
    """Covers that aren't translated and versions get their original's stored language,
    saved at once (unattended too: a sure reading). Returns the other songs."""
    left = []
    for song in songs:
        language = original_language(song)
        if language is None:
            left.append(song)
            continue
        song.language = language
        show(f"{escape(song.artist.name)} - {escape(song.title)}: [green]{escape(language_label(language))}[/green] "
             f"[dim](the original's)[/dim]")
    return left


def _after_lyrics(session, songs: list) -> list:
    """The songs whose lyrics are stored, that the Lyrics step is done with
    (it never asks a module turned on since: 340 songs waited for that for
    good), or that every lyrics module on now has answered for, however long
    ago (lyrics_store.songs_missing_lyrics() with `retry` False): a language goes mainly by the words (owner,
    2026-12-15). The rest wait for the Lyrics step, not marked done, so they
    come back - whether that step runs or not; songs Lyrics never looks up
    (full albums, no words) never wait."""
    lyrics_modules = [module_id for module_id, _, _ in load_discovery_modules(LYRICS)]
    if not lyrics_modules or not songs:
        return songs
    with lyrics_db_session() as lyrics_session:
        waiting = {song.id for song, _ in songs_missing_lyrics(session, lyrics_session, lyrics_modules, songs=songs,
                                                                retry=False)} - done_ids("lyrics", session=session)
    if waiting:
        show(f"{len(waiting)} song(s) wait for the Lyrics step.")
    return [song for song in songs if song.id not in waiting]


def _look_up(songs: list, modules: list, counts: dict, guesses: dict, asked: list, undecided: dict,
             unanswered: set) -> list:
    """Ask `modules` about `songs`, saving the sure answers; an unsure one
    goes into `guesses` (song id -> match, a later sure one replaces it), one
    needing the artist's origin into `undecided` (song id -> (song, match)),
    each song asked into `asked`, the id of one a module couldn't be asked
    about (no network, MusicBrainz busy) into `unanswered`. Returns the songs still without a sure
    language and not undecided (not those a stop left)."""
    for _, _, module in modules:
        if hasattr(module, "prepare"):  # asks about many songs at once (YouTube: 50 videos a request)
            module.prepare(songs)
    left = []
    for position, song in enumerate(songs, 1):
        if stop_requested():  # the automation: its time is up, or the app waits
            show("Stopped - what was found so far is kept.")
            break
        asked.append(song)
        search = discover_language(song, modules)
        if search.failed:
            unanswered.add(song.id)
        match = search.match and _country_rule(song, search.match)
        if match is not None and match.result.needs_origin:
            undecided[song.id] = (song, match)
            guesses.pop(song.id, None)
            continue
        if match is not None and match.sure and not _foreign(song, match, counts):
            song.language = match.result.language
            guesses.pop(song.id, None)
            show(f"[{position}/{len(songs)}] {escape(song.artist.name)} - {escape(song.title)}: "
                 f"[green]{escape(language_label(song.language))}[/green] [dim]({escape(match.module_id)})[/dim]")
            continue
        if match is not None and song.id not in guesses:
            guesses[song.id] = match
        left.append(song)
    return left


def _read_stored_lyrics(session, songs: list, local: list, counts: dict) -> tuple[list, list]:
    """The local modules over every song they haven't read yet: 0.03 s a
    song, so max-songs-per-fetch would only leave thousands waiting whose
    lyrics are stored. The songs without a sure answer are remembered
    ("lyrics_language" in checks.db, forgotten with new lyrics) and take
    their turn at every module. Returns (the songs given a language, the rest)."""
    read = done_ids("lyrics_language", session=session)
    asked, unanswered = [], set()
    _look_up([song for song in songs if song.id not in read], local, counts, {}, asked, {}, unanswered)
    mark_done("lyrics_language", [song.id for song in asked if not has_language(song) and song.id not in unanswered],
              session=session)
    found = [song for song in asked if has_language(song)]
    show(f"Read the stored lyrics of {len(asked)} song(s): {len(found)} got a language.")
    return found, [song for song in songs if not has_language(song)]


def fill_missing_languages() -> int:
    """Returns how many songs got a language."""
    session, _ = open_and_set_global_database_sessions()
    modules = load_discovery_modules(LANGUAGES)
    if not modules:
        show("No language modules are on (Settings -> Discovery modules -> Languages).")
        return 0
    pending = songs_missing_language(session)
    # Covers and versions take their original's first, even one looked up
    # before the original had a language
    covers = len(pending)
    pending = _from_originals(pending)
    covers -= len(pending)
    # Not the songs looked up already, whatever was found, nor those with a
    # question waiting for the owner (checks.db; new lyrics forget both -
    # lyrics_store.save_lyrics())
    missed = done_ids("languages", session=session)
    pending = [song for song in pending if song.id not in missed]
    if not pending:
        if covers:
            submit_global_database_session()
            show(f"Saved the language of {covers} song(s).")
            return covers
        show("Every song has a language, or was looked up recently.")
        return 0
    show(f"{len(pending)} song(s) without a language.")
    pending = _after_lyrics(session, pending)
    counts = artist_languages(session)
    local = [module for module in modules if getattr(module[2], "LOCAL", False)]
    online = [module for module in modules if module not in local]
    read = []
    if unattended_now() and local:
        read, pending = _read_stored_lyrics(session, pending, local, counts)
    max_songs = load_max_songs_per_fetch()
    if unattended_now() and pending:
        # From another place each run: the songs that stay unmarked (a source
        # didn't answer, an origin isn't known) would otherwise be the first
        # of every run, the rest never reached
        start = random.randrange(len(pending))
        pending = pending[start:] + pending[:start]
    if len(pending) > max_songs:
        # The rest stay unmarked: the next run takes them
        show(f"Looking up the first {max_songs} (see Settings to change this).")
        pending = pending[:max_songs]
    guesses, undecided, unanswered = {}, {}, set()
    asked_locally, asked_online = [], []
    try:
        left = _look_up(pending, local, counts, guesses, asked_locally, undecided, unanswered) if local else pending
        if online and left:
            _look_up(left, online, counts, guesses, asked_online, undecided, unanswered)
    except KeyboardInterrupt:
        show("\nStopped - what was found so far is kept.")
    asked = list({song.id: song for song in read + asked_locally + asked_online}.values())
    saved = covers + sum(has_language(song) for song in asked)
    show(f"Saved the language of {saved} song(s).")
    # Only a song every module was asked about is given its artist's language, or remembered
    asked_all = asked_online if online else asked_locally
    proposals = _proposals(asked, guesses, counts, {song.id for song in asked_all})
    saved += _review(proposals)
    saved += _ask_undecided(list(undecided.values()))
    # Done: every module answered, found or not - but a proposal nobody
    # answered waits for the owner (in the pending questions), a song waiting
    # for its artist's origin is looked up again then, and one a module
    # couldn't be asked about next time
    waiting = unanswered | {song.id for song, _ in undecided.values()}
    if unattended_now():
        waiting |= {proposal.song.id for proposal in proposals}
    waiting -= {song.id for song in asked if has_language(song)}
    mark_done("languages", [song.id for song in asked if (song in asked_all or has_language(song))
                            and song.id not in waiting], session=session)
    submit_global_database_session()
    return saved


def _proposals(songs: list, guesses: dict, counts: dict, asked_all: set) -> list[LanguageProposal]:
    """The unsure readings, and for a song with none that every module was
    asked about (`asked_all`, ids) the language nearly all its artist's other
    songs have."""
    proposals = []
    for song in songs:
        if has_language(song):
            continue
        if song.id in guesses:
            proposals.append(_proposal(song, guesses[song.id], counts))
            continue
        main = artist_main_language(counts.get(song.artist_id)) if song.id in asked_all else None
        if main:
            proposals.append(LanguageProposal(song, main[0], False, None, *main[1:]))
    return proposals


def _review(proposals: list[LanguageProposal]) -> int:
    if not proposals:
        return 0
    review_header(f"REVIEW: {len(proposals)} language(s) no source is sure of",
                  "Read from the lyrics without certainty, or in a language none of the artist's songs has; "
                  "YouTube's audio language of the song's video (right about 94% of the time); "
                  "or nothing found and the artist's other songs nearly all in one language.",
                  "Pre-selected: the artist sings that language in most of its songs.")
    picked = tick_items("Tick the languages to save (space toggles, enter confirms):", proposals,
                        LanguageProposal.label, checked=lambda p: p.checked, rule="languages_unsure",
                        facts=LanguageProposal.facts,
                        later=lambda p: Question("languages", [p.song.id], f"{p.song.artist.name} - {p.song.title}",
                                                 "A language no source is sure of - save it?", saves="language",
                                                 proposals=[(p.label(), p.language)], typed=True, facts=p.facts()))
    if picked is None:
        show("Aborted, none of these saved.")
        return 0
    for proposal in picked:
        proposal.song.language = proposal.language
    show(f"Saved {len(picked)} more.")
    return len(picked)


def _ask_undecided(undecided: list) -> int:
    """The songs whose Serbian / Croatian / Bosnian lyrics neither the
    artist's country nor the year settle: typed by hand now, or left to be
    looked up again once the artists' origins are known. Returns how many
    were typed."""
    if not undecided:
        return 0
    review_header(f"{len(undecided)} song(s) in Serbian, Croatian or Bosnian whose artist's origin isn't known",
                  "Which of them it is goes by the artist's country and the song's year (before the country left "
                  "Yugoslavia: Serbo-Croatian) - neither is known for these. A cover goes by the artist it "
                  "covers, and by the original's year.")
    for song, match in undecided:
        artist = words_artist(song)
        cover = "" if artist is song.artist else f" - a cover of {escape(artist.name)}, whose origin isn't known"
        show(f"  {escape(song.artist.name)} - {escape(song.title)} ({song.year or 'year ?'}): read as "
             f"{escape(language_label(match.result.language))}{cover}")
    if not ask_yes_no("Type their languages by hand now? (no = look them up again later, once the artists' "
                      "origins are known - Artist actions -> Edit -> origin)"):
        show("Left without a language - looked up again next time.")
        return 0

    def save(item, typed):
        item[0].language = typed

    return type_each(undecided, lambda item: f"{escape(item[0].artist.name)} - {escape(item[0].title)} "
                                             f"({item[0].year or 'year ?'})",
                     "Language (an ISO 639-3 code or its English name; empty = later):", save, default=lambda item: item[1].result.language)
