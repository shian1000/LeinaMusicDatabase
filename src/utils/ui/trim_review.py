"""Where a recording's music starts and ends and which songs are inside it, the
owner's side (utils/database/recording_trims.py, recording_tracklists.py): Song actions -> "Start and end of
recordings" / "Songs inside a recording" show and set them for a song's videos and
library files (the owner's: Leina Radio's never replace them),
and "Resolve new requests" ends with those Leina Radio sent that wait for
the owner (the rule "recording_trims" off)."""

import questionary

from utils.common.output import say, show
from utils.database.database_sessions import submit_global_database_session
from utils.database.recording_tracklists import (
    keep_song_ids,
    parse_tracklist,
    recording_tracklist,
    store_tracklist,
    tracklist_text,
)
from utils.database.recording_trims import (
    answer_held_trims,
    entry_text,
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


def _edit_recordings(songs: list, state, edit) -> None:
    """Per song, pick one of its recordings - shown with `state(session,
    recording)` - and `edit(session, recording)` it: True = changed."""
    from sqlalchemy.orm import object_session
    for song in songs:
        session = object_session(song)
        while True:
            recordings = song_recordings(session, song)
            show("\n" + as_rich_markup(song_tokens(song.artist.name, song.title)))
            if not recordings:
                say("It has no YouTube link, music video, additional video or library file.")
                break
            labels = {f"{r['what']}: {r['id']} - {state(session, r)}": r for r in recordings}
            picked = choose("Which recording?", list(labels), about=f"{song.artist.name} - {song.title}")
            if picked is None:
                break
            recording = labels[picked]
            try:
                changed = edit(session, recording)
            except ValueError as exc:
                say(f"Not saved: {exc}.")
                continue
            if not changed:
                say("Nothing changed.")
                continue
            submit_global_database_session()
            after = next(r for r in song_recordings(session, song)
                         if (r["kind"], r["id"]) == (recording["kind"], recording["id"]))
            say(f"{recording_text(after['kind'], after['id'])}: {state(session, after)}.")


def _yours(by_owner: bool) -> str:
    return " (yours)" if by_owner else ""


def trims_of_songs(songs: list) -> None:
    """Song actions -> "Start and end of recordings": type where a
    recording's music starts and ends."""
    def edit(session, recording) -> bool:
        before = (recording["start_ms"], recording["end_ms"])
        typed = (_typed_time("Where does the music start?", before[0]), _typed_time("Where does it end?", before[1]))
        times = tuple(old if new is False else new for old, new in zip(before, typed))
        return times != before and store_trim(session, recording["kind"], recording["id"], *times)

    _edit_recordings(songs, lambda _, r: trim_label(r["start_ms"], r["end_ms"]) + _yours(r["by_owner"]), edit)


def tracklists_of_songs(songs: list) -> None:
    """Song actions -> "Songs inside a recording": paste or edit the list of
    a compilation's songs, one "time artist - title" a line."""
    def state(session, recording) -> str:
        stored = recording_tracklist(session, recording["kind"], recording["id"])
        tracks = stored["tracks"]
        if not tracks:
            return "no songs listed" + _yours(stored["by_owner"])
        known = sum(t["song_id"] is not None for t in tracks)
        return f"{len(tracks)} songs listed, {known} of them in the database" + _yours(stored["by_owner"])

    def edit(session, recording) -> bool:
        before = recording_tracklist(session, recording["kind"], recording["id"])["tracks"]
        show("[dim]One song a line: 4:38 Pearl Jam - Even Flow. Muted ones start with a star when a line says "
             "\"* = muted\". Esc then Enter saves, an empty text clears the list.[/dim]")
        text = questionary.text("Songs:", default=tracklist_text(before), multiline=True).ask()
        if text is None or text.strip() == tracklist_text(before):
            return False
        tracks = keep_song_ids(parse_tracklist(text), before)
        if text.strip() and not tracks:
            raise ValueError("no line has a time and a song")
        return store_tracklist(session, recording["kind"], recording["id"], tracks)

    _edit_recordings(songs, state, edit)


def review_held_trims(session) -> None:
    """The trims and song lists Leina Radio sent that wait for the owner: the ticked ones
    stored, the rest dropped on a yes, else left waiting."""
    held = held_trims()
    if not held:
        return
    show(f"\n{len(held)} start / end time(s) or song list(s) of recordings from Leina Radio wait for you "
         f"({held[0]['held']}).")
    taken = tick_items("Which should be saved?", held,
                       lambda e: f"{e.get('artist') or '?'} - {e['title']}: {entry_text(e)}",
                       checked=True)
    if taken is None:
        return
    rest = [e for e in held if e not in taken]
    dropped = rest if rest and ask_yes_no(f"Drop the {len(rest)} not ticked?") else []
    for line in answer_held_trims(session, taken, dropped):
        say(line)
