"""Where a recording's music starts and ends, the owner's side
(utils/database/recording_trims.py): Song actions -> "Start and end of
recordings" shows and sets the trims of a song's videos and library files
(the owner's: Leina Radio's never replace them),
and "Resolve new requests" ends with the trims Leina Radio sent that wait for
the owner (the rule "recording_trims" off)."""

from utils.common.output import say, show
from utils.database.database_sessions import submit_global_database_session
from utils.database.recording_trims import (
    answer_held_trims,
    format_ms,
    held_trims,
    parse_ms,
    recording_text,
    song_recordings,
    store_trim,
    trim_label,
)
from utils.ui.prompts import ask_yes_no, choose, tick_items
from utils.ui.song_colors import as_rich_markup, song_tokens


def _typed_time(question: str, current: int | None) -> int | None | bool:
    """A time typed for `question`: ms, None for "-" (none), False = keep
    `current` (empty)."""
    while True:
        text = input(f"{question} [{format_ms(current, 'none')}] (Enter = keep, '-' = none): ").strip()
        if not text:
            return False
        if text == "-":
            return None
        try:
            return parse_ms(text)
        except ValueError as exc:
            say(str(exc))


def trims_of_songs(songs: list) -> None:
    """Song actions -> "Start and end of recordings": per song, pick one of
    its recordings and type where its music starts and ends."""
    from sqlalchemy.orm import object_session
    for song in songs:
        session = object_session(song)
        while True:
            recordings = song_recordings(session, song)
            show("\n" + as_rich_markup(song_tokens(song.artist.name, song.title)))
            if not recordings:
                say("It has no YouTube link, music video, additional video or library file.")
                break
            labels = {f"{r['what']}: {r['id']} - {trim_label(r['start_ms'], r['end_ms'])}"
                      + (" (yours)" if r["by_owner"] else ""): r for r in recordings}
            picked = choose("Which recording?", list(labels), about=f"{song.artist.name} - {song.title}")
            if picked is None:
                break
            recording = labels[picked]
            start = _typed_time("Where does the music start?", recording["start_ms"])
            end = _typed_time("Where does it end?", recording["end_ms"])
            start = recording["start_ms"] if start is False else start
            end = recording["end_ms"] if end is False else end
            if (start, end) == (recording["start_ms"], recording["end_ms"]):
                say("Nothing changed.")
                continue
            try:
                store_trim(session, recording["kind"], recording["id"], start, end)
            except ValueError as exc:
                say(f"Not saved: {exc}.")
                continue
            submit_global_database_session()
            say(f"{recording_text(recording['kind'], recording['id'])}: {trim_label(start, end)}.")


def review_held_trims(session) -> None:
    """The trims Leina Radio sent that wait for the owner: the ticked ones
    stored, the rest dropped on a yes, else left waiting."""
    held = held_trims()
    if not held:
        return
    show(f"\n{len(held)} start / end time(s) from Leina Radio wait for you "
         f"({held[0]['held']}).")
    taken = tick_items("Which should be saved?", held,
                       lambda e: (f"{e.get('artist') or '?'} - {e['title']}: {recording_text(e['kind'], e['id'])}, "
                                  f"{trim_label(e['start_ms'], e['end_ms'])} "
                                  f"(by {e.get('set_by') or 'someone not logged in'})"),
                       checked=True)
    if taken is None:
        return
    rest = [e for e in held if e not in taken]
    dropped = rest if rest and ask_yes_no(f"Drop the {len(rest)} not ticked?") else []
    for line in answer_held_trims(session, taken, dropped):
        say(line)
