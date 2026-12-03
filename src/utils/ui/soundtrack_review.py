"""Soundtrack albums, asked about in one checkbox list each: guesses at the end
of Fill missing data -> Albums (nothing ticked: a name ending in "Music" is only
a hint) and Manage database -> "Resolve soundtrack album names" (one soundtrack
spelt several ways ticked; a lone title, maybe its official name, not). The
works of the ticked ones go on the soundtrack works list
(soundtrack_albums.list_album_work())."""

from utils.common.output import ok, review_header, say
from utils.database.database_sessions import open_and_set_global_database_sessions, submit_global_database_session
from utils.database.soundtrack_albums import apply_soundtrack_variants, find_soundtrack_variants, list_album_work
from utils.ui.album_guess_review import tick_album_pairs
from utils.database.datatables import Song
from utils.database.done_checks import Question, done_ids, mark_done
from utils.ui.prompts import decided, tick_items


def review_soundtrack_guesses(found: list) -> list:
    """Ask about these (song, album) pairs. Returns the pairs ticked; the
    caller saves their albums and commits."""
    return tick_album_pairs(found, [f"{len(found)} song(s) whose artist may be the name of a game or film",
                                    "Ticked: the album is saved.",
                                    "Unticked: the song stays without an album."],
                            "Save which albums?", "No soundtrack album saved.", album=lambda pair: pair[1],
                            value=lambda pair: pair[1], saves="soundtrack_album")


def review_soundtrack_names() -> int:
    """Bring the ticked soundtracks to the one form of their name. Returns how
    many were changed."""
    session, _ = open_and_set_global_database_sessions()
    # Only soundtracks with a song not looked at yet (checks.db); a song whose
    # album text changes is looked at again
    checked = done_ids("soundtracks")
    found = [v for v in find_soundtrack_variants(session) if any(song.id not in checked for song in v.songs)]
    asked = {song.id for variants in found for song in variants.songs}
    mark_done("soundtracks", [song_id for (song_id,) in session.query(Song.id)
                              if song_id not in checked and song_id not in asked])
    if not found:
        submit_global_database_session()
        say("Every soundtrack album already has its one name.")
        return 0
    review_header(f"{len(found)} soundtrack album name(s) to bring to the form \"Title OST\"",
                  "Ticked by default: one soundtrack spelt several ways.",
                  "Unticked: a single title, which may be the album's official name.")
    picked = tick_items("Change which?", found,
                        lambda v: f"{' / '.join(v.titles)}  ->  {v.title}  ({len(v.songs)} song(s))",
                        checked=lambda v: len(v.titles) > 1, rule="soundtracks",
                        facts=lambda v: {"spellings": len(v.titles), "songs": len(v.songs)},
                        later=lambda v: Question("soundtracks", [song.id for song in v.songs],
                                                 f"{' / '.join(v.titles)}  ->  {v.title}", "Bring it to this name?"))
    if picked is not None:
        mark_done("soundtracks", [song.id for variants in decided(found, picked) for song in variants.songs])
    if not picked:
        submit_global_database_session()
        say("Nothing changed.")
        return 0
    for variants in picked:
        apply_soundtrack_variants(session, variants)
        list_album_work(session, [variants.title, *variants.titles])
    submit_global_database_session()
    ok(f"Changed {len(picked)} soundtrack album name(s).")
    return len(picked)
