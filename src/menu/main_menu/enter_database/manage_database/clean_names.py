from utils.common.output import RESET, YELLOW, review_header
from utils.database.database_getter import get_songs_from_db_session
from utils.common.text_utils import is_blacklisted_album, similarity
from utils.ui.prompts import ask_yes_no, decided, leave_for_later, tick_items, unattended_now
from utils.database.song_artists import song_artist_label
from utils.database.artist_reassignment import credit_unknown_artist_song, split_title_artists
from utils.database.database_management import edit_db_entry
from utils.database.database_sessions import require_global_database_sessions, submit_global_database_session
from utils.database.done_checks import Question, done_ids, fingerprint, forget_when_changed, mark_done
from utils.common.text_utils import copy_to_clipboard
from utils.common.sanitize import FEAT_TO_CREDITS, SOURCE_STORED, STEPS, is_enabled
from config.constants import SANITIZE_SWITCH_LABELS
from utils.database import name_cleanup
from utils.database.datatables import Artist
from utils.common.normalizer import strip_brackets
from utils.ui.artist_change import review_held_artist_renames
from utils.ui.artist_split_review import review_artist_splits


def _print_changes(changes, action_description):
    """One line per song (or album row) a pass changed."""
    for change in changes:
        fields = f"{YELLOW}{', '.join(change.fields)}{RESET}"
        if change.song is None:
            print(f"{action_description} {fields}")
        else:
            print(f"{action_description} {fields} for {YELLOW}{change.song.artist.name} - {change.song.title}{RESET}")


def _apply_step(songs, step_name, held=None):
    """sanitize's "stored" step `step_name` on every song."""
    label = SANITIZE_SWITCH_LABELS[STEPS[step_name].switch][1]
    _print_changes(name_cleanup.apply_step(songs, step_name, held), f"{label} -")


def repair_polish_mojibake(songs, held=None):
    """Polish names imported before the mp3 import repaired them
    (name_cleanup.repair_polish_mojibake()), nothing asked."""
    session, _ = require_global_database_sessions()
    _print_changes(name_cleanup.repair_polish_mojibake(session, songs, held), "Repaired Polish letters in")


def compose_decomposed_letters(held=None):
    """Names stored with decomposed letters composed, in every column
    (name_cleanup.compose_decomposed_letters()). Looks the same, so nothing
    is asked."""
    if not is_enabled("nfc", SOURCE_STORED):
        return
    session, _ = require_global_database_sessions()
    changes = name_cleanup.compose_decomposed_letters(session, held)
    if changes:
        print(f"Composed accented letters in {len(changes)} name(s):")
        for change in changes:
            print(f"  {YELLOW}{change}{RESET}")


# The review steps (sanitize MODE_REVIEW) Clean names asks about in one list each,
# with the list's header: what the names have
REVIEW_STEPS = {
    # "Вjörk", "Рiдна" in titles, artist names and albums
    "lookalike_letters": "mix Latin and Cyrillic look-alike letters",
    # "Sam (prod. Gibbs)" -> "Sam", in titles and albums
    "producer_credit": "carry a producer credit",
}


def review_step(songs, step_name: str, held=None) -> set[int]:
    """A review step's fixes in one checkbox list (all ticked), applied after
    the scan. One entry per artist and per album text, however many songs
    share it. An artist fix onto another artist's name is held. Returns the
    ids of the songs whose fix nobody answered."""
    if not is_enabled(step_name, SOURCE_STORED):
        return set()
    proposals = name_cleanup.review_step_proposals(songs, step_name)
    if not proposals:
        return set()

    review_header(f"REVIEW: {len(proposals)} name(s) {REVIEW_STEPS[step_name]}")
    def label(proposal):
        owners = proposal.songs
        where = f"{owners[0].artist.name} - {owners[0].title}" if proposal.field == "title" else f"{len(owners)} song(s)"
        return f"[{proposal.field}] {proposal.old}  ->  {proposal.new}  ({where})"
    selected = tick_items("Select the names to fix (space toggles, enter confirms):", proposals, label, checked=True,
                          rule=f"clean_names_{step_name}",
                          facts=lambda p: {"field": p.field, "songs": len(p.songs),
                                           "similarity": round(similarity(p.old, p.new), 3)},
                          later=lambda p: Question("clean_names", [song.id for song in p.songs], label(p),
                                                   f"Fix this name ({REVIEW_STEPS[step_name]})?"))
    if selected is None:
        print("Aborted, nothing fixed.")
        return {song.id for proposal in proposals for song in proposal.songs}
    fixed = name_cleanup.apply_proposals(selected, held)
    print(f"Fixed {fixed} name(s).")
    return _unanswered(proposals, selected, lambda proposal: proposal.songs)


def _unanswered(items, picked, songs_of) -> set[int]:
    """The ids of the songs of `items` nobody answered (unattended, not taken)."""
    answered = decided(items, picked)
    return {song.id for item in items if item not in answered for song in songs_of(item)}

def move_feat_credits(songs) -> set[int]:
    """Titles crediting featured artists ("Firestone ft. Conrad Sewell"): the
    names move to the song's featured artists, the title loses them - in one
    checkbox list, all ticked but a name that looks like more than one. The
    artists it creates are offered for splitting afterwards. Returns the ids
    of the songs nobody answered about."""
    if not is_enabled(FEAT_TO_CREDITS, SOURCE_STORED):
        return set()
    session, _ = require_global_database_sessions()
    moves = name_cleanup.feat_move_proposals(session, songs)
    if not moves:
        return set()
    review_header(f"REVIEW: {len(moves)} title(s) credit featured artists - move them to the songs' artists",
                  "(existing) = an artist the database has; unticked = a name that looks like more than one")
    def label(move):
        names = ", ".join(f"{name} ({'existing' if move.known[name] else 'new'})" for name in move.names)
        return f"{move.song.artist.name} - {move.song.title}  ->  {move.title}  + feat. {names}"
    selected = tick_items("Select the titles to change (space toggles, enter confirms):", moves, label,
                          checked=lambda move: not move.suspicious, rule="clean_names_feat",
                          facts=lambda move: {"names": len(move.names), "all_known": all(move.known.values()),
                                              "suspicious": move.suspicious},
                          later=lambda move: Question("clean_names", [move.song.id], label(move),
                                                     "Move the featured artists out of the title?"))
    if selected is None:
        print("Aborted, nothing changed.")
        return {move.song.id for move in moves}
    waiting = _unanswered(moves, selected, lambda move: [move.song])
    created = name_cleanup.apply_feat_moves(session, selected)
    print(f"Moved the featured artists of {len(selected)} title(s), {len(created)} new artist(s).")
    if created:
        submit_global_database_session()
        review_artist_splits(created)
    return waiting


def seek_nonsense_names(songs) -> set[int]:
    # Blacklisted album/title values used to ask "do you wish to edit it?" right
    # away, per song. Now the scan just tags and queues them, and the questions
    # (plus the free-text replacement each "yes" needs) are asked in one batch
    # once every song has been scanned - same pattern as the import pipeline and
    # the spell-check menu.
    pending_corrections = []
    auto_fixed_titles = []
    waiting = set()
    strip_junk = is_enabled("junk_phrases_any_bracket", SOURCE_STORED)
    albums = {}  # (artist, album) -> its correction: one question for all its songs
    for song in songs:
        queued = len(pending_corrections)
        known = name_cleanup.from_known_release(song)
        junk_album = not known and is_blacklisted_album(song.album)
        if junk_album:
            key = (song.artist.name, song.album)
            if key in albums:
                albums[key]["songs"].append(song)
            else:
                albums[key] = {"song": song, "songs": [song], "field": "album", "old_value": song.album}
                pending_corrections.append(albums[key])

        stripped_title = name_cleanup.junk_title_fix(song.title) if strip_junk else None
        if stripped_title:
            old_title = song.title
            edit_db_entry(song, "title", stripped_title)
            auto_fixed_titles.append(f"'{old_title}' -> {YELLOW}'{stripped_title}'{RESET}")

        if not known and is_blacklisted_album(song.title):
            pending_corrections.append({
                "song": song,
                "songs": [song],
                "field": "title",
                "old_value": song.title,
            })
        # Unattended, a junk field waits unmarked for someone to answer it
        if unattended_now() and (junk_album or len(pending_corrections) > queued):
            waiting.add(song.id)

    if auto_fixed_titles:
        review_header(f"Auto-stripped junk suffixes from {len(auto_fixed_titles)} title(s):",
                      *(f"  {change}" for change in auto_fixed_titles))

    def later(correction):  # left for the owner's pending questions
        song, field, others = correction["song"], correction["field"], len(correction["songs"]) - 1
        return Question("clean_names", [s.id for s in correction["songs"]], f"{song.artist.name} - {song.title}"
                        + (f" and {others} more" if others else "")
                        + (f" (album: {song.album})" if field == "album" else ""),
                        f"Its {field} '{correction['old_value']}' looks like junk - what should it be?",
                        saves=f"set_{field}", typed=True)

    if unattended_now():
        leave_for_later(map(later, pending_corrections))
    if not pending_corrections or unattended_now():
        return waiting

    review_header(f"REVIEW: {len(pending_corrections)} field(s) look like junk and need your review")
    for correction in pending_corrections:
        song = correction["song"]
        field = correction["field"]
        old_value = correction["old_value"]

        copy_to_clipboard(f"{song.artist.name} - {song.title}")

        # Questionary renders its own prompt text through prompt_toolkit's
        # formatted-text machinery, which doesn't interpret raw ANSI escape
        # codes embedded in a plain string (they'd show up as literal
        # garbage instead of color) - so the field label and the
        # color-highlighted context are printed as a plain line above the
        # prompt instead of being folded into questionary's own message.
        if field == "album":
            others = len(correction["songs"]) - 1
            context = (f"{song.artist.name} - {song.title}" + (f" and {others} more song(s)" if others else "")
                       + f" (album: {YELLOW}{song.album}{RESET})")
        else:
            context = f"{song.artist.name} - {YELLOW}{song.title}{RESET}"
        print(f"\n[{field.upper()}] {context}")

        confirmation = ask_yes_no(f"'{old_value}' looks like junk. Do you wish to edit it?",
                                  later=[later(correction)])
        if not confirmation:
            continue

        if field == "album":
            # Empty skips, as everywhere else; clearing the album takes a "-"
            new_name = input("Enter new album name (nothing = keep it, '-' = no album): ").strip()
            if new_name == "":
                print(f"Kept '{old_value}'")
            else:
                for each in correction["songs"]:
                    edit_db_entry(each, "album", "" if new_name == "-" else new_name)
        else:
            new_name = input("Enter new title: ")
            if new_name == "":
                new_name = strip_brackets(old_value)
            if new_name:
                edit_db_entry(song, "title", new_name)
            else:
                print("Can't delete title name entirely")
    return waiting

def resolve_unknown_artist(songs):
    """Songs by an unknown artist with an "Artist - Title" title are credited
    to that artist (artist_reassignment.credit_unknown_artist_song()); what
    changed is printed as one summary at the end."""
    _apply_with_summary(songs, credit_unknown_artist_song, "Credited {} song(s) of an unknown artist:")


def split_artists_from_titles(songs):
    """Titles written "Artists / Title" by the song's own artists, split
    (artist_reassignment.split_title_artists()); one summary at the end."""
    _apply_with_summary(songs, split_title_artists, "Took the artists out of {} title(s):")


def _apply_with_summary(songs, fix, header: str) -> None:
    """`fix(session, song)` on every song (None = left as it was), then one
    summary of the changed ones."""
    session, _ = require_global_database_sessions()
    changes = []
    for song in songs:
        old_label = f"{song.artist.name} - {song.title}"
        if fix(session, song) is not None:
            changes.append(f"song_id {song.id}: '{old_label}' -> {YELLOW}'{song_artist_label(song)}' - '{song.title}'{RESET}")
    if changes:
        review_header(header.format(len(changes)), *(f"  {change}" for change in changes))


def _load_songs():
    """All songs, with their artists loaded in one query. The artist list must
    be kept: the session holds its rows only weakly, so a discarded one is
    gone again and every song.artist becomes a query of its own."""
    songs = get_songs_from_db_session()
    music_session, _ = require_global_database_sessions()
    return songs, music_session.query(Artist).all()


def clean_names():
    print("Cleaning names . . . . . ")
    # Songs cleaned with other switches on are cleaned again (checks.db)
    forget_when_changed("clean_names", fingerprint(sorted(
        name for name in STEPS if is_enabled(name, SOURCE_STORED))))
    songs, _artists = _load_songs()
    # Only the songs not cleaned yet. Picked here, before the first commit: a
    # commit expires every loaded row, and reading song.id afterwards reloads
    # each song with a query of its own (~14 s for the whole catalog).
    checked_ids = done_ids("clean_names")
    unchecked = [song for song in songs if song.id not in checked_ids]
    unchecked_ids = {song.id for song in unchecked}
    if not unchecked:
        print("Every song's names have been cleaned already.")
        return
    held = {}
    # Every value step turned on for the database (Settings -> "Name cleanup"),
    # with the record-level repairs where "nfc" sits in the steps' order
    before, after = name_cleanup.stored_step_passes()
    for step_name in before:
        _apply_step(unchecked, step_name, held)
    repair_polish_mojibake(unchecked, held)
    compose_decomposed_letters(held)
    for step_name in after:
        _apply_step(unchecked, step_name, held)
    resolve_unknown_artist(unchecked)
    split_artists_from_titles(unchecked)
    submit_global_database_session()
    # The commit expired every song: reload them all in two queries rather
    # than one per song (~20 s)
    songs, _artists = _load_songs()
    unchecked = [song for song in songs if song.id in unchecked_ids]
    waiting = set()
    for step_name in REVIEW_STEPS:
        waiting |= review_step(unchecked, step_name, held)
    waiting |= move_feat_credits(unchecked)
    submit_global_database_session()
    waiting |= seek_nonsense_names(unchecked)
    # A song with a question nobody answered is looked at again next time
    mark_done("clean_names", unchecked_ids - waiting)
    submit_global_database_session()
    review_held_artist_renames(held)
