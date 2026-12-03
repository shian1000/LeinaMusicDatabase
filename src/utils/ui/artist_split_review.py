"""The one batch review in front of every artist split (see
utils/database/artist_splitting.py): list every proposal, let the user tick
which ones to apply, then optionally remember the rest as single artists."""

from utils.ui.prompts import ask_yes_no, leave_for_later, tick_items

from utils.database.artist_splitting import (
    SplitCandidate,
    apply_artist_split,
    find_split_candidates,
)
from utils.database.database_sessions import open_and_set_global_database_sessions, submit_global_database_session
from utils.database.datatables import Artist
from utils.database.done_checks import Question, done_ids, mark_done
from config.constants import DONE_CHECK_ARTIST
from utils.common.normalizer import normalize
from utils.common.output import escape, review_header, show
from utils.ui.showcase_review import confirm_inherited_flags


def _describe(candidate: SplitCandidate) -> str:
    def part(name: str) -> str:
        known = candidate.existing.get(name)
        if known is not None and normalize(known.name) != normalize(name):
            return f"{name} [existing: {known.name}]"  # "Jala" is "Jala Brat"
        return f"{name} [{'existing' if known is not None else 'new'}]"

    proposal = candidate.proposal
    text = " + ".join(part(n) for n in proposal.main)
    if proposal.feat:
        text += " feat. " + ", ".join(part(n) for n in proposal.feat)
    songs = f"{candidate.song_count} song{'s' if candidate.song_count != 1 else ''}"
    return f"{proposal.original}  ->  {text}  ({songs})"


def review_artist_splits(artists: list[Artist] | None = None) -> int:
    """Propose splitting joined artist names - all artists in the DB, or only
    `artists` (an import passes the ones it just created). Returns how many
    were split."""
    music_session, _ = open_and_set_global_database_sessions()
    not_joined = []
    candidates = find_split_candidates(music_session, artists, done_ids("split_artists", DONE_CHECK_ARTIST),
                                       not_joined)
    # The names that don't look joined are done (checks.db)
    mark_done("split_artists", [artist.id for artist in not_joined], DONE_CHECK_ARTIST)
    if not candidates:
        if artists is None:
            submit_global_database_session()
            show("No joined artist names to split.")
        return 0

    review_header(f"REVIEW: {len(candidates)} artist name(s) look like several artists", "Pre-selected: a feat./x credit, or every part already exists as an artist (here, or on MusicBrainz for a new name joined by 'and').")
    selected = tick_items("Select the names to split (space toggles, enter confirms):", candidates, _describe,
                          checked=lambda c: c.preselected, rule="split_artists",
                          facts=lambda c: {"confident": c.proposal.confident, "parts": len(c.proposal.names),
                                           "all_parts_exist": len(c.existing) == len(c.proposal.names),
                                           "songs": c.song_count})
    def later(c):  # left for the owner's pending questions, asked again by this step from there
        return Question("split_artists", [c.artist.id], _describe(c), "Split this name into several artists?",
                        DONE_CHECK_ARTIST)

    if selected is None:
        leave_for_later(map(later, candidates))
        submit_global_database_session()
        show("Aborted, nothing split.")
        return 0

    created = {}
    for candidate in selected:
        parts = apply_artist_split(music_session, candidate, created)
        show(f"Split [green]{escape(candidate.proposal.original)}[/green] into {escape(', '.join(a.name for a in parts))}")
        confirm_inherited_flags(candidate.showcase_inherited, candidate.proposal.original)
    submit_global_database_session()

    skipped = [c.proposal.original for c in candidates if c not in selected]
    if skipped and ask_yes_no(f"Remember the {len(skipped)} unselected name(s) as single artists, so they aren't proposed again?",
                              later=[later(c) for c in candidates if c not in selected]):
        mark_done("split_artists", [c.artist.id for c in candidates if c not in selected], DONE_CHECK_ARTIST)
        show(f"Remembered {len(skipped)} name(s).")
    submit_global_database_session()

    show(f"Split {len(selected)} artist name(s).")
    return len(selected)
