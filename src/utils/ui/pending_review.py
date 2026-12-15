"""Manage database -> "Pending questions (N)" and mdcli `pending`: the
questions the steps (Run all, their menu entries, the automation) asked about
one song / artist / album that the owner left unanswered - "no", an empty
answer, an unticked item, a cancelled list, or the automation with no rule
taking it (done_checks.ask_later(), prompts' `later=`). Their steps skip
those items until each is answered here: a value saved the way the step saves
it (SAVES), dismissed (done, nothing saved), asked again at the step's next
run, or left for later. A question whose value was filled in since, or whose
items are gone, is settled on its own when the questions are read."""

from collections import defaultdict
from datetime import date

import questionary

from config.constants import (DONE_CHECK_ALBUM, DONE_CHECK_ARTIST, DONE_CHECK_LABELS, LYRICS_SOURCE_MANUAL,
                              RUN_ALL_STEP_LABELS)
from utils.common.output import escape, review_header, say, show
from utils.database.database_sessions import open_and_set_global_database_sessions, submit_global_database_session
from utils.database.database_management import edit_db_entry
from utils.database.datatables import Album, Artist, Song
from utils.database.done_checks import Question, forget, pending_questions, settle
from utils.ui.prompts import ask_typed, ask_yes_no, choose

_MODELS = {DONE_CHECK_ALBUM: Album, DONE_CHECK_ARTIST: Artist}
# A step's part asked again by the whole step
_RUN_ALL_KEY = {"stored_years": "years", "spelling_duplicates": "duplicated_artists"}

DISMISS = "dismiss"  # done, nothing saved, not asked again
AGAIN = "again"      # its step asks again at its next run


def _year(value) -> str:
    year = int(str(value).strip())
    if not 1900 <= year <= date.today().year + 1:
        raise ValueError(f"{value} isn't a year between 1900 and {date.today().year + 1}")
    return str(year)


def _save_field(column, clean=str):
    def save(session, rows, value):
        for row in rows:
            edit_db_entry(row, column, clean(value))
    return save


def _save_genre(session, rows, value):
    from utils.database.genres import known_genre_spellings, set_song_genre
    known = known_genre_spellings(session)
    for song in rows:
        set_song_genre(session, song, str(value), known)


def _save_language(session, rows, value):
    for song in rows:
        song.language = str(value)  # the model's validator stores its code


def _save_latin(session, rows, value):
    from utils.database.latin_names import set_latin_form
    for row in rows:
        set_latin_form(row, str(value))


def _save_soundtrack_album(session, rows, value):
    from utils.database.soundtrack_albums import list_album_work
    _save_field("album")(session, rows, value)
    list_album_work(session, [str(value)])


def _save_swapped_album(session, rows, value):
    from utils.database.artist_identity import swap_song_names
    for song in rows:
        swap_song_names(session, song)
    _save_field("album")(session, rows, value)


def _save_artist_name(session, rows, value):
    from utils.ui.artist_change import rename_artist
    for artist in {id(song.artist): song.artist for song in rows}.values():
        if not rename_artist(artist, str(value).strip()):  # onto another artist's name: the merge offer
            artist.name = str(value).strip()


def _save_cover(session, rows, value):
    from utils.database.covers import name_cover
    for song in rows:
        name_cover(session, song, str(value).strip())


def _save_version(session, rows, value):
    """A version proposal ({"kind", "label", "title", "original"}, from Find
    versions), or a typed kind ("live") with the marker read from the title."""
    from utils.common.version_names import read_version
    from utils.database.datatables import Song
    from utils.database.versions import set_version
    for song in rows:
        if isinstance(value, dict):
            original = session.get(Song, value["original"]) if value.get("original") else None
            set_version([song], value["kind"], value.get("label"), original)
            song.title = value.get("title") or song.title
        else:
            reading = read_version(song.title)
            set_version([song], str(value).strip(), reading.label if reading else None, song.original)
            if reading:
                song.title = reading.title


def _lyrics(value):
    from utils.database.lyrics_store import Lyrics
    return Lyrics(**value) if isinstance(value, dict) else Lyrics(plain=str(value), source=LYRICS_SOURCE_MANUAL)


def _save_lyrics(session, rows, value):
    from utils.database.lyrics_store import lyrics_db_session, save_lyrics
    with lyrics_db_session() as lyrics_session:
        for song in rows:
            save_lyrics(lyrics_session, song.id, _lyrics(value))
        lyrics_session.commit()


def _save_instrumental(session, rows, value):
    from utils.database.lyrics_store import mark_instrumental
    if isinstance(value, dict):  # a source's "instrumental" text, kept as its answer
        _save_lyrics(session, rows, value)
    mark_instrumental(rows)


def _has_lyrics(song):
    from utils.database.lyrics_store import is_instrumental, lyrics_db_session, stored_lyrics
    if is_instrumental(song):
        return True
    with lyrics_db_session() as lyrics_session:
        return stored_lyrics(lyrics_session, song.id) is not None


def _latin(row):
    from utils.database.latin_names import latin_of
    return latin_of(row)


def _has_language(song):
    from utils.database.languages import has_language
    return has_language(song)


# Question.saves -> (save(session, rows, value), filled(row) or None): what a
# step's answer saves, and whether a row has that value already (filled in
# since, by the step or by hand - the question then settles on its own; None
# for a change of a value the row has anyway)
SAVES = {
    "album": (_save_field("album"), lambda song: song.album),
    "soundtrack_album": (_save_soundtrack_album, lambda song: song.album),
    "swapped_album": (_save_swapped_album, lambda song: song.album),
    "year": (_save_field("year", _year), lambda song: song.year),
    "year_change": (_save_field("year", _year), None),
    "genre": (_save_genre, lambda song: song.genre),
    "language": (_save_language, _has_language),
    "latin": (_save_latin, _latin),
    "lyrics": (_save_lyrics, _has_lyrics),
    "instrumental": (_save_instrumental, _has_lyrics),
    "set_album": (_save_field("album", lambda value: "" if str(value).strip() == "-" else str(value)), None),
    "set_title": (_save_field("title"), None),
    "artist_name": (_save_artist_name, None),
    "covered_artist": (_save_cover, lambda song: song.covered_artist_id or song.covered_title),
    "version": (_save_version, lambda song: song.version_kind),
}


def step_label(step: str) -> str:
    return DONE_CHECK_LABELS.get(step, step)


def _rows(session, question: Question) -> list:
    model = _MODELS.get(question.kind, Song)
    return [row for row in (session.get(model, item_id) for item_id in question.ids) if row is not None]


def _settled(session, question: Question) -> bool:
    """Its items gone, or every one with the value the question asks for."""
    rows = _rows(session, question)
    filled = SAVES.get(question.saves, (None, None))[1]
    return not rows or (filled is not None and all(filled(row) for row in rows))


def open_questions(session, settle_stale: bool = True) -> list[Question]:
    """The pending questions still open, oldest first; the settled ones
    (_settled()) are dropped at the next commit when `settle_stale`."""
    questions = []
    for question in pending_questions():
        if _settled(session, question):
            if settle_stale:
                settle(question, session)
        else:
            questions.append(question)
    return questions


def apply_answer(session, question: Question, answer, value=None) -> str:
    """Answer a pending question: DISMISS, AGAIN or "save" (`value`, saved the
    way its step saves it). Returns what was done; ValueError for an answer
    the question can't take. The caller commits."""
    if answer == DISMISS:
        settle(question, session)
        return "dismissed"
    if answer == AGAIN:
        forget(question.ids, question.kind, question.step, session)
        return f"asked again at the next {step_label(question.step)}"
    if answer != "save" or question.saves not in SAVES:
        raise ValueError(f"question {question.id} takes only {DISMISS} / {AGAIN}")
    # Only "instrumental" saves nothing more than its answer
    if question.saves != "instrumental" and not isinstance(value, dict) and (value is None or not str(value).strip()):
        raise ValueError(f"question {question.id}: an empty value")
    SAVES[question.saves][0](session, _rows(session, question), value)
    settle(question, session)
    return "saved"


def apply_rules(session) -> list[tuple]:
    """The open questions a rule takes now, answered and saved: the owner's
    rules (Settings -> "Automation" -> "My rules") on the facts the question
    was asked with, and for a song without a genre what its album's or
    artist's other songs share by now (genres_album_songs /
    genres_artist_songs, the built-in rule too when it is on) - a question
    left while the album's songs were all being looked up at once is
    answered once the rest have genres. Returns (question, value, rule, the
    owner's rule's name or None for a built-in one, facts) each; the caller
    commits."""
    from utils.common.automation_settings import rule_on, user_rule_taking
    taken, genres = [], None
    for question in open_questions(session, settle_stale=False):
        if question.saves not in SAVES:
            continue
        offers = []
        if question.step == "genres":
            genres = genres or _GenreRefresh(session)
            offers = genres.offers(question, _rows(session, question))
        elif question.rule and question.facts and question.proposals:
            offers = [(question.rule, question.facts, question.proposals[0][1], False)]
        for rule, facts, value, built_in in offers:
            by = "" if built_in and rule_on(rule) else user_rule_taking(rule, facts)
            if by is not None:
                apply_answer(session, question, "save", value)
                taken.append((question, value, rule, by or None, facts))
                break
    return taken


class _GenreRefresh:
    """The genre offers of pending genre questions, from the database as it
    is now (genre_review's album / artist lists and the unsure one's facts)."""

    def __init__(self, session):
        from utils.database.genres import album_genres, artist_genres
        from utils.ui.genre_review import load_misses
        from config.constants import GENRE_ALBUM_SONGS_MISSES, GENRE_ARTIST_SONGS_MISSES
        self.albums, self.artists = album_genres(session), artist_genres(session)
        misses = load_misses()
        self.album_turned_down = misses.get(GENRE_ALBUM_SONGS_MISSES, set())
        self.artist_turned_down = misses.get(GENRE_ARTIST_SONGS_MISSES, set())

    def offers(self, question: Question, songs: list) -> list:
        from config.constants import GENRE_ALBUM_MIN_SONGS, GENRE_ARTIST_MIN_SONGS, GENRE_ARTIST_TICK_SHARE
        from utils.database.genres import artist_genre_proposal
        from utils.ui.genre_review import _artist_agreement
        if len(songs) != 1:
            return []
        song, offers = songs[0], []
        if song.album_id and song.id not in self.album_turned_down and (proposal := artist_genre_proposal(
                self.albums.get((song.album_id, song.artist_id)), GENRE_ALBUM_MIN_SONGS)):
            genres, share, count = proposal
            offers.append(("genres_album_songs", {"genres": genres, "album_songs": count, "share": round(share, 3)},
                           genres, share >= GENRE_ARTIST_TICK_SHARE))
        if song.id not in self.artist_turned_down and (proposal := artist_genre_proposal(
                self.artists.get(song.artist_id))):
            genres, share, count = proposal
            offers.append(("genres_artist_songs", {"genres": genres, "artist_songs": count, "share": round(share, 3)},
                           genres, count >= GENRE_ARTIST_MIN_SONGS and share >= GENRE_ARTIST_TICK_SHARE))
        if question.rule and question.facts and question.proposals:
            value = question.proposals[0][1]
            facts = {**question.facts, **_artist_agreement(self.artists.get(song.artist_id), value)}
            offers.append((question.rule, facts, value, False))
        return offers


def count_pending() -> int:
    """For the menu label (no session: the stale ones count until opened)."""
    return len(pending_questions())


# ==================== the menu ====================

_ONE_BY_ONE = "Answer them one by one"
_AGAIN_ALL = "Ask them all again at the step's next run"
_DISMISS_ALL = "Dismiss them all (nothing saved, not asked again)"
_TYPE = "Type a value"
_STOP = "Stop here"


def _answer_one(session, question: Question, position: str) -> bool:
    """One question; False when the owner stops."""
    show(f"\n{position} [yellow]{escape(question.label)}[/yellow]")
    show(f"  {escape(question.question)}" + (f"  [dim](asked {question.asked_at[:10]})[/dim]"
                                            if question.asked_at else ""))
    if question.facts:
        show("  [dim]" + escape(", ".join(f"{k}: {v}" for k, v in question.facts.items())) + "[/dim]")
    choices = [questionary.Choice(f"Save: {label}", value=position)
               for position, (label, _) in enumerate(question.proposals) if question.saves in SAVES]
    if question.typed and question.saves in SAVES:
        choices.append(questionary.Choice(_TYPE, value=_TYPE))
    choices += [questionary.Choice("Ask it again at the step's next run", value=AGAIN),
                questionary.Choice("Dismiss (nothing saved, not asked again)", value=DISMISS),
                questionary.Choice(_STOP, value=_STOP)]
    picked = choose("What to do?", choices, back="Leave it for later", about=question.label)
    if picked == _STOP:
        return False
    if picked is None:
        return True
    value = None
    if picked == _TYPE:
        value = ask_typed(question.label, "Value (empty = leave it for later): ")
        if value is None:
            return True
        picked = "save"
    elif isinstance(picked, int):
        picked, value = "save", question.proposals[picked][1]
    try:
        say(f"  {apply_answer(session, question, picked, value)}")
    except ValueError as exc:
        say(f"  {exc} - left for later")
        return True
    submit_global_database_session()
    return True


def _answer_step(session, step: str, questions: list[Question], run_step) -> None:
    label = step_label(step)
    review_header(f"{label}: {len(questions)} question(s) waiting")
    for question in questions[:10]:
        show(f"  {escape(question.label)}")
    if len(questions) > 10:
        show(f"  ... and {len(questions) - 10} more")
    what = choose("What to do?", [_ONE_BY_ONE, _AGAIN_ALL, _DISMISS_ALL])
    if what == _ONE_BY_ONE:
        for position, question in enumerate(questions, 1):
            if not _answer_one(session, question, f"[{position}/{len(questions)}]"):
                break
    elif what == _DISMISS_ALL and ask_yes_no(f"Dismiss all {len(questions)}? Nothing is saved and the step "
                                             "won't ask about them again."):
        for question in questions:
            apply_answer(session, question, DISMISS)
        submit_global_database_session()
        say(f"Dismissed {len(questions)}.")
    elif what == _AGAIN_ALL:
        for question in questions:
            apply_answer(session, question, AGAIN)
        submit_global_database_session()
        key = _RUN_ALL_KEY.get(step, step)
        if run_step is not None and key in RUN_ALL_STEP_LABELS and ask_yes_no(
                f'Run "{RUN_ALL_STEP_LABELS[key]}" now?'):
            run_step(key)


def review_pending_questions(run_step=None) -> None:
    """The menu: the steps with questions waiting, then one step's.
    `run_step(key)`: runs a Run all step (offered after "ask again")."""
    session, _ = open_and_set_global_database_sessions()
    taken = apply_rules(session)
    submit_global_database_session()
    if taken:
        say(f"{len(taken)} question(s) answered by your rules: " + "; ".join(
            f"{question.label} -> {value}" for question, value, *_ in taken[:5]) + (" ..." if len(taken) > 5 else ""))
    while True:
        questions = open_questions(session)
        submit_global_database_session()  # the stale ones settled
        if not questions:
            say("No questions are waiting for you.")
            return
        by_step = defaultdict(list)
        for question in questions:
            by_step[question.step].append(question)
        order = [key for key in DONE_CHECK_LABELS if key in by_step] + [k for k in by_step if k not in DONE_CHECK_LABELS]
        step = choose("Pending questions - which step's?",
                      [questionary.Choice(f"{step_label(key)} ({len(by_step[key])})", value=key) for key in order])
        if step is None:
            return
        _answer_step(session, step, by_step[step], run_step)
