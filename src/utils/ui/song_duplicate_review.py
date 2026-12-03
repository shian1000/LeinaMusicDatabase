"""Manage database -> Resolve duplicates -> "Resolve duplicated songs": the
near-duplicate songs of each artist (utils/database/song_duplicates.py) in
one checkbox list, ticked except where the titles name different versions,
then one title credited to two main artists, unticked; the ticked groups are
merged into the song with the most data, and the unticked ones can be
remembered so they aren't offered again ("duplicated_songs" in checks.db:
a group is offered while one of its songs isn't marked - a new song joining
it, or a renamed one)."""


from utils.common.text_utils import similarity
from utils.database.artist_reassignment import is_unused, remove_unused_artist
from utils.database.database_sessions import open_and_set_global_database_sessions, submit_global_database_session
from utils.database.song_artists import song_artist_label
from utils.database.song_duplicates import (
    clean_title,
    credit_feat_artists,
    find_cross_artist_groups,
    find_duplicate_groups,
    looks_like_versions,
    merge_songs,
    missing_feat_artists,
)
from utils.database.datatables import Song
from utils.database.done_checks import Question, done_ids, mark_done
from utils.ui.prompts import ask_yes_no, leave_for_later, decided, tick_items


def _label(group: list) -> str:
    kept, *dropped = group
    others = "; ".join(f"[{s.id}] {s.title}" for s in dropped)
    result = clean_title(kept.title)
    return f"{kept.artist.name}: keep [{kept.id}] {result}  <-  {others}"


def _cross_label(group: list) -> str:
    kept, *dropped = group
    others = "; ".join(f"[{s.id}] {song_artist_label(s)} - {s.title}" for s in dropped)
    return (f"keep [{kept.id}] {song_artist_label(kept)} - {clean_title(kept.title)}  <-  {others}"
            f"  (credited to {kept.artist.name} only)")


def _ask_feat_credits(groups: list) -> dict | None:
    """For the groups whose dropped titles credit featured artists the kept
    song lacks ("APT feat. Bruno Mars" folded into "APT."), one checkbox list:
    credit them on the kept song? {id(kept song): [names]}; None on cancel."""
    offers = [(g[0], name) for g in groups for name in missing_feat_artists(g)]
    if not offers:
        return {}
    print("\nThe songs folded away credit featured artists the kept ones don't:")
    picked = tick_items("Credit which on the kept song?", offers,
                        lambda offer: f"{song_artist_label(offer[0])} - {clean_title(offer[0].title)}:  + {offer[1]} (feat.)",
                        checked=True, rule="duplicated_songs_feat", facts=lambda offer: {"name": offer[1]})
    # Unattended without that rule nothing is merged: the names would be lost with the titles
    if picked is None or len(decided(offers, picked)) < len(offers):
        return None
    credits = {}
    for kept, name in picked:
        credits.setdefault(id(kept), []).append(name)
    return credits


def _later(group) -> Question:
    """A group left for the owner's pending questions, asked again by this step from there."""
    return Question("duplicated_songs", [song.id for song in group], _label(group), "Merge them into one song?")


def _offer_to_remember(unticked: list) -> None:
    if unticked and ask_yes_no(f"Remember the {len(unticked)} unselected group(s) as different songs, "
                               "so they aren't proposed again?", later=list(map(_later, unticked))):
        mark_done("duplicated_songs", [song.id for group in unticked for song in group])
        print(f"Remembered {len(unticked)} group(s).")
    submit_global_database_session()


def resolve_duplicated_songs() -> None:
    session, _ = open_and_set_global_database_sessions()
    same_artist = find_duplicate_groups(session)
    cross = find_cross_artist_groups(session, skip_ids={s.id for g in same_artist for s in g})
    checked = done_ids("duplicated_songs")

    def remembered(group) -> bool:
        return all(song.id in checked for song in group)

    hidden = sum(remembered(g) for g in same_artist + cross)
    same_artist = [g for g in same_artist if not remembered(g)]
    cross = [g for g in cross if not remembered(g)]
    groups = same_artist + cross
    # The songs in no group are done (checks.db)
    asked = {song.id for group in groups for song in group}
    mark_done("duplicated_songs", [song_id for (song_id,) in session.query(Song.id)
                                   if song_id not in checked and song_id not in asked])
    if hidden:
        print(f"Left out: {hidden} group(s) you said aren't one song.")
    if not groups:
        submit_global_database_session()
        print("No duplicate songs found.")
        return
    print(f"{len(groups)} group(s) of songs that look like one song: the same artist, titles differing only in")
    print('a "feat." credit, spelling or an annotation like "(Visualiser)". The song with the most data is')
    print("kept and gets what the others have; tags, playlists and library files follow it.")
    print("Unticked: titles naming different versions (remix, cover, live, ...) - tick them only if they aren't.")
    if cross:
        print(f"Also unticked, last: {len(cross)} title(s) credited to different main artists who share another")
        print("artist or a link - tick one only if it's the same recording; the main artist of the song kept")
        print("stays, the other one's credit goes (use Song actions -> Change artist first to keep the other).")
    # Cross-artist groups never ticked at first, so never merged unattended
    cross_ids = {id(g) for g in cross}
    picked_groups = tick_items("Merge which?", groups,
                               lambda g: _cross_label(g) if id(g) in cross_ids else _label(g),
                               checked=lambda g: id(g) not in cross_ids and not looks_like_versions(g),
                               rule="duplicated_songs",
                               facts=lambda g: {"songs": len(g), "cross_artist": id(g) in cross_ids,
                                                "looks_like_versions": looks_like_versions(g),
                                                "title_similarity": round(min((similarity(g[0].title, s.title)
                                                                               for s in g[1:]), default=1.0), 3)})
    if picked_groups is None:
        leave_for_later(map(_later, groups))
        submit_global_database_session()
        print("Nothing merged.")
        return
    picked = [i for i, g in enumerate(groups) if any(g is p for p in picked_groups)]
    unticked = [g for i, g in enumerate(groups) if i not in set(picked)]
    if not picked:
        submit_global_database_session()
        print("Nothing merged.")
        _offer_to_remember(unticked)
        return

    feats = _ask_feat_credits([groups[i] for i in picked])
    if feats is None:
        submit_global_database_session()
        print("Nothing merged.")
        return
    emptied = []
    for i in picked:
        kept, *dropped = groups[i]
        mark_done("duplicated_songs", [kept.id])
        credit_feat_artists(session, kept, feats.get(id(kept), []))
        for song in dropped:
            dropped_artist = song.artist
            merge_songs(session, kept, song)
            if dropped_artist is not kept.artist:
                emptied.append((dropped_artist, kept.artist))
    removed = []
    for artist, heir in emptied:
        if artist not in removed and is_unused(session, artist):
            remove_unused_artist(session, artist, heir, keep_names=False)
            removed.append(artist)
    submit_global_database_session()
    print(f"Merged {sum(len(groups[i]) - 1 for i in picked)} duplicate song(s) in {len(picked)} group(s).")
    if removed:
        print(f"Removed {len(removed)} artist(s) left without songs: {', '.join(a.name for a in removed)}")
    _offer_to_remember(unticked)
