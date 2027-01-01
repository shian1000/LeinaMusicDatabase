from contextlib import nullcontext

from utils.common.output import GREEN, RED, RESET, error, review_header, say, warn
from utils.ui.cover_review import review_covers
from utils.ui.version_review import review_versions
from utils.ui.project_review import manage_projects
from utils.ui.menu_utils import execute_menu_item
from utils.common import decision_log, musicbrainz_artists, spellcheck_cache
from utils.common.debug import flog, slog
from menu.main_menu.enter_database.manage_database.fetch_database_data import fetch_database_data
from menu.main_menu.enter_database.manage_database.manual_management import manual_management
from menu.main_menu.enter_database.manage_database.resolve_duplicates import (
    remove_duplicate_artists, remove_duplicate_songs, resolve_duplicated_artists)
from menu.main_menu.enter_database.manage_database.merge_divide_menu import merge_artists_menu, divide_artists_menu
from menu.main_menu.enter_database.manage_database.clean_names import clean_names
from utils.common.sanitize import sanitize_field
from utils.common.text_utils import (check_spelling, name_numbers, similarity, spelling_change_worth_asking,
                                     spelling_correction_to_propose, spelling_lookup_failed)
from utils.database.database_getter import get_songs_from_db_session
from utils.ui.artist_split_review import review_artist_splits
from utils.ui.swapped_song_review import review_swapped_songs
from utils.ui.songless_artist_review import review_songless_artists
from utils.ui.album_resolution_review import review_multi_artist_albums
from utils.ui.soundtrack_review import review_soundtrack_names
from utils.ui.soundtrack_works_menu import manage_soundtrack_works
from utils.ui.language_review import fill_missing_languages, unify_language_and_country_names
from utils.ui.inbox_request_review import resolve_new_requests
from utils.ui.request_package_import import import_request_package
from utils.ui.leina_server_fetch import fetch_from_leina_server
from utils.database import leina_server
from menu.main_menu.enter_database.manage_database.fetch_database_data.fill_missing_data import fill_missing_for_import
from menu.main_menu.enter_database.manage_database.fetch_database_data.fill_missing_data.fill_missing_albums import fill_missing_albums
from menu.main_menu.enter_database.manage_database.fetch_database_data.fill_missing_data.fill_missing_years import fill_missing_years
from utils.ui.genre_review import fill_missing_genres
from utils.ui.album_tracks_review import fetch_albums, fill_incomplete_albums
from utils.ui.lyrics_review import fill_missing_lyrics
from utils.ui.pending_review import count_pending, review_pending_questions
from utils.ui.project_review import review_project_proposals
from utils.ui.latin_forms_review import fill_latin_forms
from utils.ui.synonym_duplicate_review import review_duplicate_synonyms
from utils.ui.file_fix_review import fix_file_names_and_tags
from utils.ui.song_duplicate_review import resolve_duplicated_songs
from utils.database.song_kinds import is_full_album
from utils.ui.full_album_review import review_full_albums
from utils.ui.showcase_review import manage_showcase_artists, review_showcase_artists
from utils.database.inbox_requests import count_new_requests
from utils.database.automation_log import settle
from utils.ui.prompts import (app_is_waiting, ask_yes_no, making_way, stop_requested, tick_items, time_limit,
                              unattended, unattended_now, writer_is_waiting)
from utils.common.automation_settings import interval_minutes
from utils.common.automation_settings import step_on as automation_step_on
from utils.ui.artist_change import has_artist_twin, rename_artist
from utils.database.database_sessions import (
    DatabaseCommitError, get_global_database_sessions, submit_global_database_session)
from utils.common.normalizer import rule_apostrophe_and_common_word_diff, rule_all_caps_correction, normalize
from utils.database.done_checks import Question, done_ids, forget_step, mark_done
from config.constants import DONE_CHECK_LABELS, RUN_ALL_STEP_LABELS, SPELLING_CHECK_THRESHOLD
from utils.common.run_all_settings import steps_turned_off


AUTO_CONFIRM_RULES = [
    rule_apostrophe_and_common_word_diff,
    rule_all_caps_correction,
]

def should_auto_confirm(old_title: str, new_title: str) -> bool:
    return any(rule(old_title, new_title) for rule in AUTO_CONFIRM_RULES)


def resolve_duplicates():
    action_map = {
        "Resolve duplicated artists": resolve_duplicated_artists,
        "Resolve duplicated songs": resolve_duplicated_songs,
        "Resolve duplicated additional names of artists": review_duplicate_synonyms,
    }

    execute_menu_item("Resolve duplicates", action_map)

_MENU_SPELLCHECK_CACHE = {}


def _find_local_spellcheck_match(song):
    """Return an existing same-artist song if a local title/artist match is already present.

    This keeps the menu logic fast: if the database already contains a close match,
    we avoid the expensive MusicBrainz request entirely. The remote site remains a
    fallback only when local evidence is missing.
    """
    artist_id = getattr(song.artist, "id", None)
    if artist_id is None:
        return None

    local_candidates = get_songs_from_db_session("artist id", artist_id)
    current_artist = normalize(song.artist.name or "")
    current_title = normalize(song.title or "")

    for candidate in local_candidates:
        if candidate.id == song.id:
            continue

        candidate_artist = normalize(getattr(candidate.artist, "name", "") or "")
        candidate_title = normalize(getattr(candidate, "title", "") or "")

        artist_sim = similarity(current_artist, candidate_artist)
        title_sim = similarity(current_title, candidate_title)

        if artist_sim >= SPELLING_CHECK_THRESHOLD and title_sim >= SPELLING_CHECK_THRESHOLD:
            return candidate

    return None


def _spelling_facts(old: str, new: str) -> dict:
    """What the owner's rules for a spell check correction compare (constants.AUTOMATION_QUESTIONS)."""
    return {"similarity": round(similarity(old, new), 3), "same_when_normalized": normalize(old) == normalize(new),
            "numbers_differ": name_numbers(old) != name_numbers(new)}


def _spelling_question(song, saves: str, old: str, new: str, facts: dict | None = None) -> Question:
    """A spell check correction not taken, left for the owner's pending
    questions; without `facts` no rule answers it there either."""
    what = "artist name" if saves == "artist_name" else "title"
    return Question("spell_check", [song.id], f"{song.artist.name} - {song.title}",
                    f"Correct the {what} '{old}' to MusicBrainz's spelling?", saves=saves,
                    proposals=[(new, new)], typed=True, facts=facts)


def _checked_spelling(song) -> dict:
    """check_spelling() of the song, asked once per artist and title while the app runs."""
    cache_key = (song.artist.name, song.title)
    if cache_key in _MENU_SPELLCHECK_CACHE:
        spell_check_results = _MENU_SPELLCHECK_CACHE[cache_key]
        slog(f"[CACHE HIT] Using cached spell-check result for {song.artist.name} - {song.title}", priority=1)
    else:
        print(f"Checking {song.artist.name} - {song.title}")
        spell_check_results = check_spelling(song.artist.name, song.title)
        # MusicBrainz not answering corrects nothing and is asked again next run
        if not spelling_lookup_failed(spell_check_results):
            _MENU_SPELLCHECK_CACHE[cache_key] = spell_check_results
    return spell_check_results


def _apply_or_queue_corrections(song, found: dict, artist_corrections: dict, title_corrections: list) -> bool:
    """What MusicBrainz spells otherwise: an obvious fix is made at once, one
    worth asking about queued for _review_spelling_corrections(). True = the
    song waits for no answer."""
    new_artist = found["corrected_artist"]
    corrected_title = found["corrected_title"]
    # MusicBrainz's title that Clean names would turn straight back into
    # ours isn't a correction: Porcupine Tree's "Light Mass Prayers" got
    # MusicBrainz's quotes and lost them again every automation run
    # (2026-12-12..15) - a changed title forgets the spell check mark
    if corrected_title and sanitize_field(corrected_title, "title", "stored",
                                          artist=song.artist.name) == song.title:
        corrected_title = song.title
    # A real fix without the punctuation / case it brings to other words
    new_title = spelling_correction_to_propose(song.title, corrected_title)

    if new_artist != song.artist.name:
        print(f"{RED}{song.artist.name}{RESET} -> {GREEN}{new_artist}{RESET}")
        # Never automatic onto a name another artist has: that's a merge
        # question, asked in the review below
        twin = has_artist_twin(song.artist, new_artist)
        if should_auto_confirm(song.artist.name, new_artist) and not twin:
            print("Auto-confirmed")
            song.artist.name = new_artist
        # Onto another artist's name it's a merge question, whatever the change
        elif not spelling_change_worth_asking(song.artist.name, new_artist) and not twin:
            print("Not proposed (case only, letters or words lost, a bracket added, or another name)")
        elif song.artist.id not in artist_corrections:
            artist_corrections[song.artist.id] = {
                "song": song,
                "artist": song.artist,
                "old_name": song.artist.name,
                "new_name": new_artist,
                "twin": twin,
            }

    if new_title != song.title:
        print(f"{RED}{song.title}{RESET} -> {GREEN}{new_title}{RESET}")
        if should_auto_confirm(song.title, new_title):
            print("Auto-confirmed")
            song.title = new_title
        elif not spelling_change_worth_asking(song.title, new_title):
            print("Not proposed (case only, letters or words lost, a bracket added, or another title)")
        else:
            title_corrections.append({
                "song": song,
                "old_title": song.title,
                "new_title": new_title,
            })
    return not any(c["song"] is song for c in [*artist_corrections.values(), *title_corrections])


def _review_spelling_corrections(artist_corrections: dict, title_corrections: list) -> None:
    """Ask about the queued corrections in one batch."""
    review_header(f"REVIEW: {len(artist_corrections)} artist name(s) and {len(title_corrections)} song title(s) need review")

    # Unattended, a correction its rule didn't take (or a merge) stays
    # unanswered: its song isn't marked, so it's asked the next time
    answered = []
    for correction in artist_corrections.values():
        print(f"{RED}{correction['old_name']}{RESET} -> {GREEN}{correction['new_name']}{RESET}")
        # Onto another artist's name it's a merge, only ever the owner's:
        # no rule takes it (a "case only" rule took "Beck" -> "BECK", the
        # Japanese band, every run from 2026-12-11, reported as done
        # while the merge question was skipped), and unattended it waits
        # in the pending questions instead of coming back every run
        facts = None if correction["twin"] else _spelling_facts(correction["old_name"], correction["new_name"])
        if ask_yes_no("Do you wish to correct this artist name?",
                      rule=None if correction["twin"] else "spell_check_artist",
                      about=f"{correction['old_name']} -> {correction['new_name']}", facts=facts,
                      later=[_spelling_question(correction["song"], "artist_name", correction["old_name"],
                                                correction["new_name"], facts)]):
            # An artist with that name already: merge into it instead
            if not rename_artist(correction["artist"], correction["new_name"]):
                print("Confirmed")
                correction["artist"].name = correction["new_name"]
            elif unattended_now():
                continue
            answered.append(correction)
        elif not unattended_now():
            answered.append(correction)

    for correction in title_corrections:
        song = correction["song"]
        print(f"{RED}{correction['old_title']}{RESET} -> {GREEN}{correction['new_title']}{RESET}")
        if ask_yes_no("Do you wish to correct this song title?", rule="spell_check_title",
                      about=f"{song.artist.name} - {correction['old_title']} -> {correction['new_title']}",
                      facts=_spelling_facts(correction["old_title"], correction["new_title"]),
                      later=[_spelling_question(song, "set_title", correction["old_title"],
                                                correction["new_title"],
                                                _spelling_facts(correction["old_title"], correction["new_title"]))]):
            print("Confirmed")
            song.title = correction["new_title"]
            answered.append(correction)
        elif not unattended_now():
            answered.append(correction)
    # A song with both corrections waits until both are answered
    waiting = {id(c["song"]) for c in [*artist_corrections.values(), *title_corrections]
               if c not in answered}
    for song in {id(c["song"]): c["song"] for c in answered}.values():
        if id(song) not in waiting:
            mark_done("spell_check", [song.id])


def check_spelling_menu():
    # One query for every checked song: a tag check per song took
    # two queries each, seconds of waiting when everything was checked
    checked = done_ids("spell_check")
    # MusicBrainz is asked about recordings; a whole album's title isn't one
    songs = [song for song in get_songs_from_db_session()
             if song.id not in checked and not is_full_album(song)]
    if not songs:
        say("Every song has been spell checked already.")
        return

    # Keyed by artist.id (not a list) because song.artist is a shared
    # SQLAlchemy object: several songs by the same artist would otherwise
    # queue the identical rename question once per song.
    artist_corrections = {}
    title_corrections = []
    for song in songs:
        if stop_requested():  # the automation: its time is up, or the app waits
            print("Stopped - the songs checked so far are kept.")
            break
        if local_match := _find_local_spellcheck_match(song):
            slog(f"[LOCAL MATCH] Skipping remote spell check for {song.artist.name} - {song.title} because {local_match.artist.name} - {local_match.title} already exists locally", priority=1)
            mark_done("spell_check", [song.id])
        else:
            found = _checked_spelling(song)
            settled = _apply_or_queue_corrections(song, found, artist_corrections, title_corrections)
            # One waiting for an answer is marked once it's answered; one
            # MusicBrainz didn't answer is asked again next time
            if settled and not spelling_lookup_failed(found):
                mark_done("spell_check", [song.id])
        submit_global_database_session()

    if artist_corrections or title_corrections:
        _review_spelling_corrections(artist_corrections, title_corrections)
        submit_global_database_session()


def _duplicates_after_spell_check():
    """A spelling corrected can make two artists or songs alike: the silent
    merges again (quietly - they already ran once), then the reviewed ones."""
    while remove_duplicate_songs(report_none=False) + remove_duplicate_artists(report_none=False):
        pass
    resolve_duplicated_songs()


# Every Manage database step that works on the whole catalog without being
# given a folder, a file or a pick, by its key in constants.RUN_ALL_STEP_LABELS,
# whose order "Run all" goes through:
# - the requests first: the songs they add get every later step too;
# - names cleaned and joined artists split before anything compares names,
#   then the silent duplicate merges, so spell check doesn't ask MusicBrainz
#   about one song twice; songs stored "Title - Artist" turned round before
#   spell check too (a fixed one may duplicate its artist's song); its
#   corrections can make new duplicates, so those are looked at again (and
#   the reviewed ones asked) only after it;
# - what a song is (a full album, a project's recording, a cover) before the
#   album lookup: it skips projects' recordings, and a full album is filed
#   under its own title; then the artists every step so far left without a
#   song removed (covers and projects are the last to move songs); then the
#   artists to keep off Leina Radio's showcase, once every song has its
#   artists and its title is clean;
# - albums found, then their names settled (soundtracks, titles shared by
#   several artists - which also gives those songs their album rows);
# - albums made whole once their names are settled (Fill incomplete albums
#   adds their missing tracks, which then get every step after it);
# - years after albums (Years looks a song up by its album and shares a
#   year across one), genres;
# - lyrics: the slowest lookup, and it compares the titles fixed above, then
#   languages, which read the lyrics;
# - Latin forms last, for every name by then: a song's language picks how a
#   Cyrillic or Japanese name is transcribed.
# Left out: imports and "Import a request package" (they need a source),
# "Fix names and tags for mp3 files ..." (a folder; it rewrites files),
# Manual management and Merge / Divide artists (the user picks the rows).
RUN_ALL_STEPS = {
    "requests": lambda: resolve_new_requests(after_import=fill_missing_for_import),
    "clean_names": clean_names,
    "split_artists": review_artist_splits,
    "duplicated_artists": resolve_duplicated_artists,
    "swapped_songs": review_swapped_songs,
    "spell_check": check_spelling_menu,
    "duplicated_songs": _duplicates_after_spell_check,
    "full_albums": review_full_albums,
    "projects": review_project_proposals,
    "covers": review_covers,
    "versions": review_versions,
    "songless_artists": review_songless_artists,
    "showcase_artists": review_showcase_artists,
    "albums": fill_missing_albums,
    "soundtracks": review_soundtrack_names,
    "shared_albums": review_multi_artist_albums,
    "incomplete_albums": fill_incomplete_albums,
    "years": fill_missing_years,
    "genres": fill_missing_genres,
    "lyrics": fill_missing_lyrics,
    "languages": fill_missing_languages,  # after lyrics: it reads them
    "latin_forms": fill_latin_forms,  # after languages: a song's language picks the transcription
}


def _undo_unsaved_changes():
    """What a step interrupted with Ctrl+C left unsaved is undone, so the next
    step's commit doesn't save half of it."""
    sessions = get_global_database_sessions()
    if sessions is not None:
        for session in sessions:
            session.rollback()


def run_all_steps():
    """RUN_ALL_STEPS in RUN_ALL_STEP_LABELS' order, after one checkbox list to
    leave some out this time (ticked: the steps on in Settings -> "Run all:
    steps"). Ctrl+C during a step stops it (its unsaved part undone) and asks
    whether to go on; a step whose save failed is reported, the rest still run."""
    turned_off = steps_turned_off()
    picked = tick_items("Which steps should run, in this order? (space toggles, enter confirms)",
                        list(RUN_ALL_STEP_LABELS), RUN_ALL_STEP_LABELS.get,
                        checked=lambda key: key not in turned_off)
    if not picked:
        say("Nothing picked.")
        return
    for position, key in enumerate(picked, 1):
        label = RUN_ALL_STEP_LABELS[key]
        review_header(f"STEP {position}/{len(picked)}: {label}")
        try:
            with decision_log.step(label):
                RUN_ALL_STEPS[key]()
        except DatabaseCommitError as exc:
            error(f"{exc}")
        except KeyboardInterrupt:
            _undo_unsaved_changes()
            warn(f"{label} stopped, its unsaved changes undone.")
            if position < len(picked) and not ask_yes_no("Go on with the next step?"):
                return
    say("All picked steps done.")
    if pending := count_pending():
        say(f'{pending} question(s) wait for you in Manage database -> "Pending questions".')


# The steps the automation timer runs with nobody to ask (prompts.unattended()),
# those that ask only through prompts' checkbox lists and yes/no questions:
# the clean-ups, which look nothing up on the internet, and the lookups, on an
# interval of their own. Left out: the requests (the timer's own pass runs
# right before) and "Resolve albums with several artists" (a pick per album).
# Which of them the timer runs is the owner's switch per step in Settings ->
# "Automation" -> "Steps" (automation_settings.step_on()): Languages and Fill
# incomplete albums start off (constants.AUTOMATION_STEPS_OFF_BY_DEFAULT) -
# Languages until the owner has reviewed its rules (2026-11-19), the albums
# because they add songs (2026-12-02; its rule "album_tracks" is off besides).
# A new step listed here runs on the real catalog within minutes unless it is
# in AUTOMATION_STEPS_OFF_BY_DEFAULT: add it there until the owner agrees.
# The Latin forms went in once the owner had looked at a sample (2026-11-25).
# The showcase artists have no rule (the owner approves each), so the timer
# marks nothing there and remembers no "no" - its list waits for the owner.
CLEAN_UP_STEPS = ("clean_names", "split_artists", "duplicated_artists", "swapped_songs", "duplicated_songs",
                  "full_albums", "projects", "covers", "versions", "songless_artists", "showcase_artists",
                  "soundtracks", "latin_forms")
LOOKUP_STEPS = ("spell_check", "albums", "incomplete_albums", "years", "genres", "lyrics", "languages")
AUTOMATION_STEPS = CLEAN_UP_STEPS + LOOKUP_STEPS


def run_unattended_steps(keys, make_way=None) -> list:
    """The steps of `keys` (CLEAN_UP_STEPS / LOOKUP_STEPS) that are on in
    Settings -> "Automation" -> "Steps", in RUN_ALL_STEPS' order, nothing asked: each
    checkbox list takes what its rule in Settings -> "Automation" allows, the
    steps' silent work runs as always. Returns what the lists took, (step,
    item) each (prompts.Taken, its subject settled). A failing step is rolled back and logged, its items dropped;
    the rest still run. `make_way()`: hands the databases to another writer
    waiting for them (app_lock.make_way()) before the next step, everything
    saved by then; False = they weren't given back, DatabasesGivenAway is
    raised with what was taken and nothing may be written any more."""
    run_all_off = steps_turned_off()
    with unattended() as taken, making_way() if make_way is not None else nullcontext():
        for key in RUN_ALL_STEP_LABELS:
            if key not in keys or not automation_step_on(key, run_all_off):
                continue
            if app_is_waiting():
                say("MusicDatabase is starting or an answer from MDB Portable waits - "
                    "the remaining steps wait for the next run.")
                break
            label = RUN_ALL_STEP_LABELS[key]
            before = len(taken)
            # A lookup stops after its minutes (Settings -> Automation), keeping what it found
            limit = interval_minutes("lookup_step") * 60 if key in LOOKUP_STEPS else float("inf")
            try:
                with decision_log.step(label), time_limit(limit):
                    RUN_ALL_STEPS[key]()
                # While the step's rows can be read: its added songs have their ids now
                settle(taken[before:])
            except Exception as exc:
                _undo_unsaved_changes()
                del taken[before:]
                flog(f"Automation: {label} failed: {exc!r}")
            if writer_is_waiting():
                _hand_over(make_way, taken)
        _answer_pending_by_rules(taken)
    return taken


class DatabasesGivenAway(Exception):
    """Another writer or the app has the databases now; `taken`: what the steps took before."""

    def __init__(self, taken: list):
        super().__init__("the databases were handed over and not given back")
        self.taken = taken


def _hand_over(make_way, taken: list) -> None:
    """Between two steps: save, let the waiting writer have the databases,
    then read everything anew - it may have changed or deleted any row."""
    say("Another program waits for the databases - making way for it.")
    submit_global_database_session()
    spellcheck_cache.read_again()
    musicbrainz_artists.forget_cache()
    if not make_way():
        raise DatabasesGivenAway(list(taken))
    for session in get_global_database_sessions() or ():
        session.expire_all()
    say("The databases are free again - going on.")


def _answer_pending_by_rules(taken: list) -> None:
    """The pending questions a rule takes by now (pending_review.apply_rules()),
    reported with what the steps took."""
    from utils.database.database_sessions import close_global_database_sessions, open_and_set_global_database_sessions
    from utils.ui.pending_review import _rows, apply_rules, step_label
    from utils.ui.prompts import Taken
    before, opened = len(taken), not get_global_database_sessions()
    try:
        session, _ = open_and_set_global_database_sessions()
        for question, value, rule, owner, facts in apply_rules(session):
            taken.append(Taken(step_label(question.step), f"{question.label}: {value}  [rule: {owner or rule}]",
                               rule, owner, facts, _rows(session, question)))
        submit_global_database_session()
        settle(taken[before:])
    except Exception as exc:
        _undo_unsaved_changes()
        del taken[before:]
        flog(f"Automation: answering pending questions by rules failed: {exc!r}")
    finally:
        if opened:  # not left for whatever runs next to queue its marks on
            close_global_database_sessions(commit=False)


def forget_done_steps():
    """Every step keeps which songs, artists and albums it is done with
    (checks.db) and never looks at them again; the ticked steps here forget
    all of theirs, and their pending questions - after a new lookup module, say."""
    picked = tick_items("Which steps should look at everything again? (space toggles, enter confirms)",
                        list(DONE_CHECK_LABELS), DONE_CHECK_LABELS.get)
    if not picked:
        say("Nothing forgotten.")
        return
    for key in picked:
        forget_step(key)
    say(f"Forgotten: {', '.join(DONE_CHECK_LABELS[key] for key in picked)}.")


def _manage_database_actions() -> dict:
    waiting = count_new_requests()
    pending = count_pending()
    return {
        "Run all clean-ups and lookups in order": run_all_steps,
        # Songs added from the requests: offered their missing data right after
        f"Resolve new requests{f' ({waiting})' if waiting else ''}":
            lambda: resolve_new_requests(after_import=fill_missing_for_import),
        # What the steps asked and nobody answered (checks.db)
        f"Pending questions{f' ({pending})' if pending else ''}":
            lambda: review_pending_questions(run_step=lambda key: RUN_ALL_STEPS[key]()),
        "Import a request package": lambda: import_request_package(after_import=fill_missing_for_import),
        # Only once Settings -> Server -> "Leina server" is set up
        **({} if leina_server.missing_setup() else {
            "Fetch requests from the Leina server":
                lambda: fetch_from_leina_server(after_import=fill_missing_for_import)}),
        "Fetch database data": fetch_database_data,
        "Fetch albums": fetch_albums,
        "Fill incomplete albums": fill_incomplete_albums,
        "Manual management": manual_management,
        "Resolve duplicates": resolve_duplicates,
        "Merge artists": merge_artists_menu,
        "Divide artists": divide_artists_menu,
        "Split joined artist names": review_artist_splits,
        "Find songs with artist and title swapped": review_swapped_songs,
        "Remove artists without songs": review_songless_artists,
        "Find artists to keep off Leina Radio's showcase": review_showcase_artists,
        "Artists kept off Leina Radio's showcase": manage_showcase_artists,
        "Find full albums": review_full_albums,
        "Projects": manage_projects,
        "Find covers": review_covers,
        "Find versions": review_versions,
        "Resolve albums with several artists": review_multi_artist_albums,
        "Resolve soundtrack album names": review_soundtrack_names,
        "Soundtrack works": manage_soundtrack_works,
        "Fill in Latin forms of names in other alphabets": fill_latin_forms,
        "Unify language and country names": unify_language_and_country_names,
        "Fix names and tags for mp3 files that are in the database": fix_file_names_and_tags,
        "Spell check existing data": check_spelling_menu,
        "Clean names": clean_names,
        "Look at everything again (forget finished steps)": forget_done_steps,
    }


def manage_database():
    # Built again each time: the counts of new requests and pending questions change under it
    execute_menu_item("Manage database", _manage_database_actions(), refresh=_manage_database_actions)