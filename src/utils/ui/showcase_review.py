"""Manage database -> "Find artists to keep off Leina Radio's showcase" (also a
Run all step) and "Artists kept off Leina Radio's showcase": the owner's
decisions about artists.showcase_hidden (utils/database/showcase.py). No
automation rule on purpose: the owner approves every artist, so a run nobody
answers marks nothing and remembers no "no"."""

from utils.common.output import review_header, say
from utils.database.database_sessions import open_and_set_global_database_sessions, submit_global_database_session
from utils.database.showcase import (
    ShowcaseCandidate, find_showcase_candidates, hidden_artists, remember_declined, set_showcase_hidden)
from utils.database.song_artists import song_artist_label
from utils.ui.menu_utils import search_and_pick_db_object
from utils.ui.prompts import ask_yes_no, choose, decided, tick_items, unattended_now

_SHOWCASE = "Home's 'Nowe w bazie' and Odkrywaj"


def _describe(candidate: ShowcaseCandidate) -> str:
    songs = "; ".join(f"{song_artist_label(song)} - {song.title}" for song in candidate.songs)
    return f"{candidate.artist.name}  <-  {songs}  ({', '.join(candidate.words)})"


def review_showcase_artists() -> int:
    """One list of artists credited on a song with a swear word in its title,
    nothing ticked; the ticked are kept off, the unticked remembered with
    their songs. Returns how many were marked."""
    music_session, _ = open_and_set_global_database_sessions()
    candidates = find_showcase_candidates(music_session)
    if not candidates:
        say("No new artists with a swear word in a song title.")
        return 0
    review_header(f"REVIEW: {len(candidates)} artist(s) with a swear word in a song title",
                  f"Ticked: Leina Radio keeps the artist's songs off {_SHOWCASE}; everything else keeps them.",
                  "Unticked: not asked again for these songs, only for a new one.")
    picked = tick_items("Which artists should Leina Radio keep off its showcase? (space toggles, enter confirms)",
                        candidates, _describe)
    if picked is None:
        say("Aborted, nothing marked or remembered.")
        return 0
    set_showcase_hidden([c.artist for c in picked], True)
    submit_global_database_session()
    # Nobody answering (the automation) is never a "no"
    declined = [c for c in decided(candidates, picked) if c not in picked]
    if declined:
        remember_declined(declined)
    say(f"Kept off the showcase: {len(picked)} artist(s); {len(declined)} left as they are.")
    return len(picked)


def confirm_inherited_flags(artists, source_name: str) -> None:
    """After a divide / split of an artist kept off the showcase: its parts
    took the flag (showcase.inherit_showcase_flag()); the owner is asked about
    each, a "no" unmarks it. Unattended they stay marked, as the songs were."""
    if not artists:
        return
    if unattended_now():
        say(f"Kept off Leina Radio's showcase like {source_name}: {', '.join(a.name for a in artists)}.")
        return
    for artist in artists:
        if not ask_yes_no(f"{source_name} was kept off Leina Radio's showcase. Keep {artist.name} off too?"):
            set_showcase_hidden([artist], False)


def manage_showcase_artists() -> None:
    """The artists kept off, to unmark; or one more marked by hand."""
    music_session, _ = open_and_set_global_database_sessions()
    while True:
        hidden = hidden_artists(music_session)
        say(f"\nKept off Leina Radio's showcase ({_SHOWCASE}): "
            f"{', '.join(a.name for a in hidden) if hidden else 'nobody'}.")
        action = choose("What now?", [*(["Show some of them again"] if hidden else []), "Keep an artist off"])
        if action is None:
            return
        if action == "Keep an artist off":
            artist = search_and_pick_db_object("Artist")
            if artist is not None and set_showcase_hidden([artist], True):
                submit_global_database_session()
                say(f"{artist.name} is kept off the showcase.")
            continue
        picked = tick_items("Which artists should Leina Radio show again? (space toggles, enter confirms)",
                            hidden, lambda a: a.name)
        if picked and set_showcase_hidden(picked, False):
            submit_global_database_session()
            say(f"Shown again: {', '.join(a.name for a in picked)}.")
