"""After a playlist compared with a YouTube playlist is saved: its tracks'
videos offered for their songs in one checkbox list
(utils/database/additional_videos.py) - as the song's own link when it has
none, else as an additional video, so Leina Radio recognises the video as
the song even when its title names it differently. Ticked: the certain
pairings (the same song, picked by hand under a resembling name); unticked:
those found only by resembling names, or picked by hand under another title,
and any video naming another version or artist than the song's."""


from config.constants import ADDITIONAL_VIDEO_FOLDER_PLAYLIST
from utils.common.output import ok, review_header, say, warn
from utils.database.additional_videos import apply_video_links, plan_video_links
from utils.database.database_sessions import submit_global_database_session
from utils.database.song_artists import song_artist_label
from utils.discoveries.folder_youtube_playlist import names_another_recording
from utils.ui.prompts import tick_items
from utils.common.cover_names import title_with_cover
from utils.common.project_names import song_project_name
from utils.ui.song_colors import song_tokens


def _choice_title(link) -> list:
    kind = "its own link" if link.main else "additional video"
    return song_tokens(song_artist_label(link.song), title_with_cover(link.song),
                       f"{kind}: https://youtu.be/{link.video_id}", song_project_name(link.song))


_UNSURE_NOTE = ("Unticked: pairs found by resembling names only or picked by hand under another title,"
                " and videos naming another version or artist"
                " - tick them if the video is the song.")


def review_video_links(session, pairs, unticked_note: str = _UNSURE_NOTE, entries=()) -> bool:
    """Ask which of these (song id, video id, sure) pairs to save, save the
    ticked ones and commit. False when there was nothing to ask about.
    `entries`: the playlist's YouTubeEntry rows, for names_another_recording()."""
    by_video = {entry.video_id: entry for entry in entries}

    def ticked(link) -> bool:
        entry = by_video.get(link.video_id)
        return link.sure and not (entry is not None and names_another_recording(entry, link.song))

    plan = plan_video_links(session, pairs)
    if not plan.links and not plan.conflicts:
        return False
    if plan.links:
        review_header(f"{len(plan.links)} YouTube video(s) of the playlist new to their songs",
                      "A song without a link gets the video as its own; a song with one keeps it and gets",
                      "the video as an additional one, which only helps Leina Radio recognise it.",
                      unticked_note)
        picked = tick_items("Save which?", plan.links, _choice_title, checked=ticked)
        if picked:
            main, added = apply_video_links(session, picked, ADDITIONAL_VIDEO_FOLDER_PLAYLIST)
            submit_global_database_session()
            ok(f"Saved {main} link(s) and {added} additional video(s).")
        else:
            say("No video saved on the songs.")
    if plan.conflicts:
        warn(f"{len(plan.conflicts)} video(s) not offered:")
        for song, video_id, why in plan.conflicts:
            say(f"  {song_artist_label(song)} - {song.title}: https://youtu.be/{video_id} - {why}")
    return True
