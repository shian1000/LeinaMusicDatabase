"""Manage database -> "Find versions": the stored songs whose titles say they're
versions (utils/database/versions.py) in one checkbox list, those only their library
file's name says it of in another, and Song actions -> "Set version". The list goes through songs not looked at yet ("versions" in checks.db
in tag.db)."""
import questionary

from config.constants import VERSION_KIND_LABELS
from utils.common.output import error, review_header, say
from utils.common.version_names import READING_RULES, read_version, title_with_version, without_version_label
from utils.database.database_sessions import require_global_database_sessions, submit_global_database_session
from utils.database.datatables import Song
from utils.common.decision_log import plain
from utils.database.done_checks import (
    Question,
    done_ids,
    fingerprint,
    forget,
    forget_when_changed,
    mark_done,
    mark_nothing_to_ask,
    pending_questions,
)
from utils.database.files_index import song_file_names
from utils.database.versions import (
    apply_version_proposal,
    find_file_versions,
    find_versions,
    original_of,
    set_version,
)
from utils.ui.display_utils import display_songs
from utils.ui.prompts import ask_yes_no, decided, tick_items
from utils.ui.song_colors import song_tokens


def _marker(kind: str, label: str | None) -> str:
    return f"({label or VERSION_KIND_LABELS[kind]})"


def _proposal_title(proposal) -> list:
    original = proposal.original
    note = f"{VERSION_KIND_LABELS[proposal.kind].lower()} of #{original.id} {original.title}" if original \
        else f"{VERSION_KIND_LABELS[proposal.kind].lower()}, no original in the database"
    return [*song_tokens(proposal.song.artist.name, proposal.song.title), ("", "  ->  "),
            *song_tokens(proposal.song.artist.name, f"{proposal.title} {_marker(proposal.kind, proposal.label)}",
                         note)]


def review_versions() -> None:
    """The songs not looked at yet whose titles say they're versions, in one
    checkbox list; those naming a clear kind are ticked. Ticked ones are
    marked, their title loses the marker; all of them aren't offered again."""
    session, _ = require_global_database_sessions()
    # Other words a version is read by (version_names): the songs passed over that read as
    # one now are asked about again - those declined before too, nothing tells them apart.
    # A changed fingerprint forgets the whole step (the songs read as nothing are marked
    # again below, unasked); the first one only the marks made before it
    changed = forget_when_changed("versions", fingerprint(READING_RULES))
    checked = done_ids("versions")
    if changed:
        again = {song_id for song_id, title in session.query(Song.id, Song.title).filter(Song.version_kind.is_(None))
                 if song_id in checked and read_version(title)}
        forget(again, step="versions")
        checked -= again
    proposals = find_versions(session, checked)
    # The songs with nothing to ask about are done (checks.db)
    asked = {proposal.song.id for proposal in proposals}
    mark_nothing_to_ask("versions", session, checked, asked)
    if not proposals:
        submit_global_database_session()
        say("No new versions found by their titles.")
    else:
        _review_titled(session, proposals)
    _review_file_versions(session, checked)


def _later(proposal) -> Question:
    return Question("versions", [proposal.song.id], plain(_proposal_title(proposal)), "Mark it as this version?",
                    saves="version", proposals=[(plain(_proposal_title(proposal)),
                                                 {"kind": proposal.kind, "label": proposal.label,
                                                  "title": proposal.title,
                                                  "original": proposal.original.id if proposal.original else None})])


def _review_file_versions(session, checked: set[int]) -> None:
    """The songs only their library file's name says are versions
    (find_file_versions()), in a list of their own, none ticked and with no
    rule: nothing unattended takes them. "version_files" in checks.db: whose
    files were read; one is read again once "versions" isn't done with it
    ("again" in the pending questions). `checked`: done before this run."""
    file_names = song_file_names()
    read = done_ids("version_files")
    proposals = find_file_versions(session, file_names, (read & checked) | {
        song_id for q in pending_questions("versions") for song_id in q.ids})
    picked = []
    if proposals:
        review_header(f"{len(proposals)} song(s) whose library file is named as a version (live, remix, acoustic...)",
                      "The song's title doesn't say so: the file is another recording than the song, or the song is it.",
                      "Ticked ones are marked as that version; their album and year may be the original's.",
                      "Songs left unticked wait in Manage database -> \"Pending questions\".")
        picked = tick_items("Which songs do you want to mark?", proposals, _proposal_title,
                            checked=lambda proposal: False, later=_later)
        if picked is None:
            submit_global_database_session()
            say("Cancelled, the songs listed aren't marked as checked.")
            return
        for proposal in picked:
            apply_version_proposal(session, proposal)
        mark_done("versions", [proposal.song.id for proposal in decided(proposals, picked)])
        say(f"Marked {len(picked)} song(s)." if picked else "Nothing picked.")
    known = {song_id for (song_id,) in session.query(Song.id)}
    mark_done("version_files", (set(file_names) & known) - read)
    submit_global_database_session()


def _review_titled(session, proposals: list) -> None:
    review_header(f"{len(proposals)} song(s) are versions of a song (live, remix, acoustic...)",
                  "Ticked ones are marked, and renamed as shown after the arrow - shown with the marker.",
                  "Unticked: the title only says \"version\" - which one is a guess.",
                  "Songs left unticked wait in Manage database -> \"Pending questions\"; Song actions -> "
                  "\"Set version\" marks one by hand.")
    picked = tick_items("Which songs do you want to mark?", proposals, _proposal_title,
                        checked=lambda proposal: proposal.certain, rule="versions",
                        facts=lambda p: {"certain": p.certain, "kind": p.kind, "has_original": p.original is not None},
                        later=_later)
    if picked is None:
        submit_global_database_session()
        say("Cancelled, the songs listed aren't marked as checked.")
        return
    for proposal in picked:
        apply_version_proposal(session, proposal)
    mark_done("versions", [proposal.song.id for proposal in decided(proposals, picked)])
    submit_global_database_session()
    say(f"Marked {len(picked)} song(s)." if picked else "Nothing picked.")


def _ask_original(session, song: Song, title: str) -> Song | None | bool:
    """The original `song` is a version of: the one the artist has under
    `title`, if the owner agrees, else a song id typed in. False: cancelled."""
    if (found := original_of(session, song, title)) is not None:
        answer = ask_yes_no(f"A version of #{found.id} {found.artist.name} - {found.title}?")
        if answer is None:
            return False
        if answer:
            return found
    typed = questionary.text("Id of the original song (empty = not in the database)").ask()
    if typed is None:
        return False
    if not typed.strip():
        return None
    original = session.get(Song, int(typed)) if typed.strip().isdigit() else None
    if original is None:
        error(f"No song with id '{typed.strip()}'.")
        return False
    return original


def set_version_of_songs(songs: list[Song]) -> None:
    """Song actions -> "Set version", and the song editor for one song: the
    kind, the marker shown and the original. A title still holding the marker
    loses it."""
    session, _ = require_global_database_sessions()
    display_songs(songs)
    first = songs[0]
    reading = read_version(first.title) if len(songs) == 1 else None
    current = first.version_kind or (reading.kind if reading else None)
    choices = [questionary.Choice(label, value=kind) for kind, label in VERSION_KIND_LABELS.items()]
    choices += [questionary.Choice("Not a version", value="-"), questionary.Choice("Cancel", value=None)]
    kind = questionary.select("What kind of version is it?", choices=choices,
                              default=next((c for c in choices if c.value == current), None)).ask()
    if kind is None:
        say("Aborted")
        return
    if kind == "-":
        set_version(songs, None)
        submit_global_database_session()
        say(f"{len(songs)} song(s): not a version.")
        return
    shown = first.version_label or (reading.label if reading else None) or ""
    label = questionary.text(f"Marker to show (empty = '{VERSION_KIND_LABELS[kind]}')", default=shown).ask()
    if label is None:
        say("Aborted")
        return
    titled = first.title
    title = reading.title if reading else without_version_label(titled, label)
    original = _ask_original(session, first, title) if len(songs) == 1 else first.original
    if original is False:
        say("Aborted")
        return
    try:
        set_version(songs, kind, label.strip() or None, original)
    except ValueError as exc:
        session.rollback()
        error(str(exc))
        return
    if reading and first.title == titled:
        first.title = reading.title
    submit_global_database_session()
    say(f"{len(songs)} song(s): {', '.join(title_with_version(song) for song in songs)}"
        f"{f' - a version of #{original.id}' if original else ''}.")

