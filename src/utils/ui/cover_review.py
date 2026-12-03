"""Manage database -> "Find covers": the stored songs whose titles say they're
covers (utils/database/covers.py) in one checkbox list, and Song actions -> "Set
covered artist". The list goes through songs not looked at yet ("covers" in checks.db
in tag.db). Wherever a cover is marked, the owner ticks the translated ones
(songs.cover_translated, "Set translated cover"): their lyrics are then looked
up only as their own."""
import questionary


from utils.common.cover_names import cover_credit, covered_artist_name, title_with_cover
from utils.common.output import error, escape, review_header, say, show, styled
from utils.database.covers import (apply_cover_proposal, artist_named, find_covers, is_marked_cover, is_translated,
                                   name_cover, set_cover_translated, set_covered_artist, set_covered_title)
from utils.database.database_sessions import require_global_database_sessions, submit_global_database_session
from utils.database.datatables import Song
from utils.database.lyrics_store import ModuleMiss, forget_lookups, lyrics_db_session, stored_lyrics
from utils.common.decision_log import plain
from utils.database.done_checks import Question, done_ids, mark_done
from utils.ui.display_utils import display_songs
from utils.ui.prompts import ask_yes_no, decided, leave_for_later, tick_items, unattended_now
from utils.ui.song_colors import song_tokens


def _proposal_title(proposal) -> list:
    return [*song_tokens(proposal.song.artist.name, proposal.song.title), ("", "  ->  "),
            *song_tokens(proposal.performer or proposal.song.artist.name,
                         f"{proposal.title} {cover_credit(proposal.covered_name)}", proposal.note)]


def review_covers() -> None:
    """The songs not looked at yet saying they're covers, in one checkbox
    list; those naming a stored artist are ticked. Songs only saying "cover"
    are listed for "Set covered artist" and stay unchecked."""
    session, _ = require_global_database_sessions()
    checked = done_ids("covers")
    proposals, unnamed = find_covers(session, checked)
    # The songs with nothing to ask about are done (checks.db)
    asked = {proposal.song.id for proposal in proposals} | {song.id for song in unnamed}
    mark_done("covers", [song_id for (song_id,) in session.query(Song.id)
                         if song_id not in checked and song_id not in asked])
    if proposals:
        review_header(f"{len(proposals)} song(s) are covers",
                      "Ticked ones are marked, and renamed as shown after the arrow.",
                      "Unticked: the name isn't an artist in the database yet, or is only a guess.",
                      "Songs left unticked wait in Manage database -> \"Pending questions\".")
        picked = tick_items("Which songs do you want to mark?", proposals, _proposal_title,
                            checked=lambda proposal: proposal.certain, rule="covers",
                            facts=lambda p: {"certain": p.certain, "covered_artist_exists": p.covered is not None,
                                             "performer_differs": bool(p.performer)},
                            later=lambda p: Question("covers", [p.song.id], plain(_proposal_title(p)),
                                                     "Mark it as a cover?"))
        if picked is None:
            submit_global_database_session()
            say("Cancelled, the songs listed aren't marked as checked.")
            return
        for proposal in picked:
            apply_cover_proposal(session, proposal)
        mark_done("covers", [proposal.song.id for proposal in decided(proposals, picked)])
        submit_global_database_session()
        say(f"Marked {len(picked)} song(s)." if picked else "Nothing picked.")
        tick_translated([proposal.song for proposal in picked])
    else:
        submit_global_database_session()
        say("No new covers found by their titles.")
    if unnamed:
        say(f"{len(unnamed)} song(s) say they're covers but not whose:")
        display_songs(unnamed)
        if ask_yes_no("Name the covered artists now?", later=[_unnamed_question(song) for song in unnamed]):
            name_unnamed_covers(unnamed)
        submit_global_database_session()  # the questions left for later


def _unnamed_question(song) -> Question:
    """Whose song it covers, left for the owner's pending questions."""
    return Question("covers", [song.id], f"{song.artist.name} - {song.title}",
                    "It says it's a cover - of whose song?", saves="covered_artist", typed=True)


def name_unnamed_covers(songs: list[Song]) -> None:
    """Asks whose song each one covers, right after Find covers. "-" = not a
    cover (not offered again), empty or not reached (Ctrl+C) = left for the
    pending questions."""
    session, _ = require_global_database_sessions()
    named, not_covers = [], 0
    for position, song in enumerate(songs):
        show(styled(song.artist.name, "cyan") + " - " + styled(song.title, "yellow"))
        answer = questionary.text("Whose song is it a cover of? ('-' = not a cover, empty = later)").ask()
        if answer is None:
            leave_for_later(map(_unnamed_question, songs[position:]))
            break
        answer = answer.strip()
        if not answer:
            leave_for_later([_unnamed_question(song)])
            continue
        if answer == "-":
            mark_done("covers", [song.id])
            not_covers += 1
            continue
        try:
            name_cover(session, song, answer)
        except ValueError as exc:
            error(str(exc))
            continue
        named.append(song)
        say(f"  -> {song.artist.name} - {title_with_cover(song)}")
    submit_global_database_session()
    say(f"Named {len(named)} cover(s), {not_covers} marked as not a cover.")
    tick_translated(named)


def set_covered_artist_of_songs(songs: list[Song]) -> None:
    """Song actions -> "Set covered artist", and the song editor for one
    song. Empty answer: no change; "-": not a cover. The title stays as it is."""
    session, _ = require_global_database_sessions()
    display_songs(songs)
    current = covered_artist_name(songs[0]) if len(songs) == 1 else None
    answer = (questionary.text("Whose song is it a cover of? ('-' = not a cover, empty = cancel)",
                               default=current or "").ask() or "").strip()
    if not answer or answer == current:
        say("Aborted")
        return
    artist = None if answer == "-" else artist_named(session, answer)
    try:
        set_covered_artist(songs, artist)
    except ValueError as exc:
        session.rollback()
        error(str(exc))
        return
    submit_global_database_session()
    say(f"{len(songs)} song(s): {f'cover of {artist.name}' if artist else 'not a cover'}.")
    if artist is not None:
        tick_translated(songs)


def set_covered_title_of_songs(songs: list[Song]) -> None:
    """Song actions -> "Set covered title", and the song editor for one song:
    the original's title, for a traditional song or a cover under another name."""
    display_songs(songs)
    current = songs[0].covered_title if len(songs) == 1 else None
    answer = (questionary.text("What is the original song's title? ('-' = none, empty = cancel)",
                               default=current or "").ask() or "").strip()
    if not answer or answer == current:
        say("Aborted")
        return
    title = None if answer == "-" else answer
    set_covered_title(songs, title)
    submit_global_database_session()
    say(f"{len(songs)} song(s): original title {title or 'not set'}.")


def tick_translated(songs: list[Song]) -> None:
    """Which of these covers are translated - words of their own in another
    language than the original's - in one list, the ones marked so ticked;
    the ticked marked, the rest not. Song actions -> "Set translated cover",
    and after every way of marking a cover. Then offers the newly translated
    ones' own lyrics."""
    covers = [song for song in songs if is_marked_cover(song)]
    if len(covers) < len(songs):
        say(f"{len(songs) - len(covers)} song(s) aren't marked as covers - set their covered artist or title first.")
    if not covers:
        return
    picked = tick_items("Which are translated covers - words of their own in another language than the original's? "
                        "(none ticked = none)", covers, lambda song: song_tokens(song.artist.name, title_with_cover(song)),
                        checked=is_translated)
    # Unattended the list takes nothing, which mustn't unmark the ones marked by hand
    if picked is None or unattended_now():
        return
    newly = [song for song in picked if not is_translated(song)]
    set_cover_translated(picked, True)
    set_cover_translated([song for song in covers if song not in picked], False)
    submit_global_database_session()
    say(f"{len(picked)} translated cover(s), {len(covers) - len(picked)} singing the original's words.")
    _offer_own_lyrics(newly)


def _offer_own_lyrics(songs: list[Song]) -> None:
    """Newly translated covers with lyrics stored, or with sources' answers
    remembered (their text turned down, or not found) - often the original's
    words, found through the covered artist: everything stored and remembered
    goes on a yes, so Fill missing data -> Lyrics looks up their own words."""
    with lyrics_db_session() as lyrics_session:
        known = []
        for song in songs:
            lyrics = stored_lyrics(lyrics_session, song.id)
            answers = lyrics_session.query(ModuleMiss).filter(ModuleMiss.song_id == song.id).count()
            if lyrics is not None or answers:
                known.append((song, lyrics, answers))
        if not known:
            return
        review_header(f"{len(known)} translated cover(s) with lyrics stored or sources' answers remembered",
                      "Those may be the original's words, found through the covered artist.")
        for song, lyrics, answers in known:
            stored = f"stored from {lyrics.source}: {lyrics.first_line()!r}" if lyrics else "no text stored"
            show(f"  {styled(song.artist.name, 'cyan')} - {styled(song.title, 'yellow')}: {escape(stored)}; "
                 f"{answers} source answer(s) remembered")
        if not ask_yes_no("Forget them, so Fill missing data -> Lyrics looks up these songs' own words?"):
            return
        for song, _, _ in known:
            forget_lookups(lyrics_session, song.id)
        lyrics_session.commit()
    say(f"Forgotten for {len(known)} song(s).")
