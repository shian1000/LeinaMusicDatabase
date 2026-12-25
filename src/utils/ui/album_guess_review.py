"""End of Fill missing data -> Albums: the albums only an unsure source knew
(Google's "first album" of a recording, maybe a compilation: "Folk Hit Maraton
4", or a live / much later release, AlbumMatch.doubt), in one checkbox list. Nothing is ticked: the caller saves only the ones
the owner picks. tick_album_pairs() is that list, shared by the other reviews
at the end of Albums (swapped names, soundtrack guesses, covers'
albums - review_cover_albums()). None of them has a rule: unattended,
nothing of them is saved. The pairs left unticked wait in the owner's
pending questions (done_checks.ask_later())."""

from utils.common.decision_log import plain
from utils.common.output import review_header, say
from utils.database.done_checks import Question
from utils.ui.prompts import tick_items
from utils.ui.song_colors import song_tokens


def tick_album_pairs(found: list, notes: list[str], question: str, nothing: str,
                     album=lambda pair: pair[1].album, swapped: bool = False,
                     value=lambda pair: pair[1].album, saves: str = "album") -> list:
    """Ask about these (song, album) pairs, nothing ticked, under the banner
    `notes`. Each reads "Artist - Title", or with `swapped` as it would after
    swapping the two (the swap review shows the names it proposes). Returns
    the pairs ticked (`nothing` said when none); the rest are left for later,
    `value(pair)` the album an answer saves the `saves` way (pending_review)."""
    if not found:
        return []
    review_header(*notes)

    def label(pair):
        names = (pair[0].title, pair[0].artist.name) if swapped else (pair[0].artist.name, pair[0].title)
        return song_tokens(*names, f"album: {album(pair)}")

    picked = tick_items(question, found, label, later=lambda pair: Question(
        "albums", [pair[0].id], f"{pair[0].artist.name} - {pair[0].title}", plain(question), saves=saves,
        proposals=[(plain(label(pair)), value(pair))], typed=True))
    if not picked:
        say(nothing)
    return picked or []


def review_album_guesses(found: list) -> list:
    """Ask about these (song, AlbumMatch) pairs. Returns the pairs ticked; the
    caller saves their albums and commits."""
    def album(pair):
        doubt = getattr(pair[1], "doubt", None)
        return f"{pair[1].album} ({doubt})" if doubt else pair[1].album

    return tick_album_pairs(found, [f"{len(found)} song(s) with an unsure album",
                                    "Google names the first release it knows a recording from, which may be a "
                                    "compilation; a live or much later release is rarely the song's own album.",
                                    "Ticked: the album is saved.",
                                    "Unticked: the song stays without an album."],
                            "Save which albums?", "None of these albums saved.", album=album)


def review_cover_albums(found: list) -> list:
    """Ask about these (song, AlbumMatch) pairs: covers whose album's artist
    the source didn't name (version_names.lookup_fits_version()) - the lookup
    searches by artist and title and finds the original's ("Sati Akura -
    Gurenge (LiSA cover)" got LiSA's EP). Nothing ticked. Returns the
    pairs ticked; the caller saves their albums (with the release's year) and
    commits."""
    def album(pair):
        match = pair[1]
        return f"{match.album} ({match.year})" if match.year else match.album

    return tick_album_pairs(found, [f"{len(found)} cover(s) with an album not known to be the performer's",
                                    "Albums are looked up by artist and title, which often finds the original's "
                                    "release.",
                                    "Ticked: the album (and its year) is saved.",
                                    "Unticked: the song stays without an album."],
                            "Save which albums?", "None of these albums saved.", album=album)
