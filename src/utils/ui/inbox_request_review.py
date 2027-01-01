"""Manage database -> "Resolve new requests": requests in the inbox (so far
only the phone sends them, through the sharing server; other sources may
follow, so the screen never says where a request came from). The logic is utils/database/inbox_requests.py; this
only shows it and asks. Files nobody has looked at yet (new/) first go
through the same automatic pass the background timer runs
(utils/database/inbox_auto.py); then everything it left to the owner
(review/) is asked about, with the pass's note on why. Like the other
reviews, the slow YouTube checks run first for every report (reusing the
pass's check while it's fresh) and the questions come after, in one go: dead
links first, then links found for songs without one (inbox_found_links.py),
then field corrections (inbox_field_corrections.py), then songs Leina Radio
asked to have added (inbox_song_requests.py; the approved ones go through the
import together at the end of that part) - after the whole albums Leina Radio
asked for (inbox_album_requests.py; fetched one by one, utils/ui/album_tracks_review.py),
so a song also asked for alone is in the database by then -, last the songs Leina Radio asked
for that were added and deleted since (song_request_rejections.deleted_song_requests(),
only rejecting or skipping them - Leina Radio never asks for a song twice).
Anything skipped stays in review/ for next time. The screen also lists what
the automatic pass changed."""

import questionary
from utils.database.recording_trims import held_trims
from utils.ui.trim_review import review_held_trims
from utils.ui.prompts import ask_yes_no, choose, tick_items
from utils.ui.song_colors import as_rich_markup, song_tokens

from config.constants import INBOX_CHECK_MAX_AGE_HOURS, SONG_KIND_FULL_ALBUM, VERSION_KIND_LABELS, VERSION_KINDS, VERSION_OTHER
from utils.database.database_sessions import open_and_set_global_database_sessions, submit_global_database_session
from utils.database.inbox_auto import auto_resolve
from utils.database.inbox_field_corrections import (
    ACCEPT,
    EDIT,
    MERGE_ARTIST,
    MOVE_TO_ARTIST,
    NEW_ARTIST,
    REJECT,
    RENAME_ALBUM,
    album_title_twin,
    apply_field_correction,
    artist_choices,
    artist_twins,
    check_correction_videos,
    coerce_field_value,
    collect_field_correction_cases,
    credit_target_song,
    latin_form_to_check,
    covered_artist_error,
    rename_looks_like_other_artist,
    replaced_artist,
    replaced_video,
    settled_meanwhile,
    song_album_to_rename,
    version_label_error,
)
from utils.database.inbox_found_links import REJECTED, apply_found_link_decision, collect_found_link_cases
from utils.database.inbox_album_requests import (
    collect_album_request_cases,
    mark_album_fetched,
    reject_album_request,
)
from utils.database.inbox_song_requests import (
    RequestLookups,
    VideoCheck,
    collect_song_request_cases,
    mark_song_added,
    settle_as_song,
    unplayable_videos,
    videos_saved_text,
)
from utils.database.song_request_case import full_album_offer, is_generic_channel_artist
from utils.database.song_request_rejections import (
    deleted_song_requests,
    reject_deleted_song_request,
    reject_song_request,
    rejected_requests,
    reopen_rejected_requests,
)
from utils.database.inbox_field_corrections import OPEN as FIELD_OPEN
from utils.database.inbox_field_corrections import UNSUPPORTED as FIELD_UNSUPPORTED
from utils.database.latin_names import LATIN_COLUMNS, name_of
from utils.database.artist_reassignment import is_unused
from utils.database.datatables import Artist, RejectedSongRequest
from utils.database.song_artists import additional_artist_role, count_artist_songs, song_artist_label
from utils.database.song_kinds import looks_like_full_album
from utils.ui.artist_change import ask_old_artist_role, offer_removing_emptied
from utils.common.cover_names import title_with_cover
from utils.common.version_names import title_with_version, video_names_version, video_version
from utils.common.romanize import suggest_latin
from utils.database.inbox_requests import (
    INBOX_DIR,
    KEEP,
    NO_VIDEO,
    USE_VIDEO,
    apply_dead_link_decision,
    auto_report,
    check_link_cases,
    mark_checked_videos,
    collect_dead_link_cases,
    describe_files,
    finish_request_files,
    inbox_available,
    inbox_unavailable_message,
    load_case_checks,
    mark_auto_report_shown,
    new_request_paths,
    read_new_requests,
    read_review_requests,
    set_aside_unreadable,
    review_request_paths,
    videos_correct_together,
)
from config.constants import NO_VIDEO_SENTINEL
from utils.youtube.manage_youtube_playlists import extract_video_id
from utils.common.output import escape, say, show, warn

_PASTE = "Paste another link"
_SEVERAL = "Several of these links are correct"
_KEEP_AS_MAIN = "Keep the current link as the main one"
_BACK = "Back"
_NO_VIDEO = f'No YouTube video for this song ("{NO_VIDEO_SENTINEL}")'
_KEEP = "Keep the current link"
_SKIP = "Skip for now"
_STOP = "Stop here (the rest stays for next time)"


def _url(video_id: str) -> str:
    return f"https://youtu.be/{video_id}"


def _plays(value: bool | None) -> str:
    if value is None:
        # Rate limiting / YouTube's bot wall: says nothing about the video
        return "[yellow]couldn't check (YouTube blocked it)[/yellow]"
    return "[green]plays here[/green]" if value else "[red]doesn't play here[/red]"


def _plays_of(case, video_id: str) -> str:
    """_plays() of one of the case's videos; a stream says so."""
    if video_id in case.streams:
        return "[yellow]a live stream, or one that ended (YouTube API) - not counted as playing[/yellow]"
    return _plays(case.plays.get(video_id))


def _not_playing_note(value: bool | None) -> str:
    return " - didn't play here" if value is False else ""


def _video_title(case, video_id: str) -> str | None:
    """The video's title as Leina Radio sent it, else as YouTube lists it
    (the check's Data API call - the only one our search's video has)."""
    sent = next((r.title for r in case.all_replacements() if r.video_id == video_id and r.title), None)
    return sent or (case.videos.get(video_id) or {}).get("title")


def _unasked_version(case, video_id: str) -> str | None:
    """"a remix (Space Cat Remix)" when the video's title names a version
    the song isn't - 2026-11-25: "Nemreš Bolivit (Space Cat Remix)" was
    offered first for Renman's original; a concert's date counts as live
    (version_names.video_version(): Myslovitz's "... Forty Kleparz
    04.07.2021", 2026-12-15). None otherwise."""
    reading = video_version(_video_title(case, video_id))
    if reading is None or reading.kind == case.song.version_kind:
        return None
    return f"a {VERSION_KIND_LABELS[reading.kind].lower()}" + (f" ({reading.label})" if reading.label else "")


def _version_warning(case, video_id: str) -> str | None:
    """Why the video may be another recording than the song: its title names
    a version the song isn't (_unasked_version()), or the song is a version
    its title doesn't name - Alabama Shakes' live "Gimme All Your Love" had
    our search's "(Official Audio)" look right, 2026-12-15. None when
    neither, or nothing tells the video's title."""
    if version := _unasked_version(case, video_id):
        return f"names {version}, the song isn't one"
    kind, title = case.song.version_kind, _video_title(case, video_id)
    if kind and kind != VERSION_OTHER and title and not video_names_version(title, kind):
        return f"doesn't say {VERSION_KIND_LABELS[kind].lower()}, the song is that version"
    return None


def _version_note(case, video_id: str) -> str:
    warning = _version_warning(case, video_id)
    return f" - its title {warning}" if warning else ""


def _offered_later(case, video_id: str) -> bool:
    """A video not to offer first: a stream, or one that may be another
    recording (_version_warning()) - the other video comes first then
    (questionary's default)."""
    return video_id in case.streams or _version_warning(case, video_id) is not None


def _about(case, video_id: str, replacement=None) -> str:
    """'  "Full video title" - Channel': as YouTube lists the video (the
    check's Data API call), else as the request sent it; "" when neither
    knows."""
    listed = case.videos.get(video_id) or {}
    sent = (replacement.title, replacement.channel) if replacement else (None, None)
    title, channel = listed.get("title") or sent[0], listed.get("channel") or sent[1]
    parts = ([f'"{escape(title)}"'] if title else []) + ([f"[cyan]{escape(channel)}[/cyan]"] if channel else [])
    return f"  {' - '.join(parts)}" if parts else ""


def _show_bad(case) -> None:
    for r in case.bad_replacements:
        show(f"    [dim]Found bad:    {_url(r.video_id)}  {escape(case.bad[r.video_id])}[/dim]{_about(case, r.video_id, r)}")


def _show_ours(case) -> None:
    if case.our_video_id:
        same = " [green](same as Leina Radio's)[/green]" if any(
            r.video_id == case.our_video_id for r in case.replacements) else ""
        warning = _version_warning(case, case.our_video_id)
        show(f"    Our search:   {_url(case.our_video_id)}  {_plays_of(case, case.our_video_id)}{same}"
             f"{_about(case, case.our_video_id)}" + (f"  [yellow]{escape(warning)}[/yellow]" if warning else ""))
    elif case.search_failed:
        show("    Our search:   [yellow]didn't answer (yt-dlp timed out)[/yellow]")
    else:
        show("    Our search:   [dim]found nothing[/dim]")


def _show_case(case, position: str) -> None:
    """A dead link case, or a found link one (no dead_video_id)."""
    song = case.song
    show(f"\n{position} [yellow]{escape(song_artist_label(song))} - {escape(title_with_version(song))}[/yellow]  (song #{song.id})")
    if case.title_differs:
        shown = ", ".join(sorted({f"{r.artist} - {r.title}" for r in case.reports}))
        show(f"    [red]The request showed it as[/red] {escape(shown)}")
    if case.dead_video_id:
        current = song.youtube_video_id or "none (cleared)"
        dead = "[red]gone (YouTube API)[/red]" if case.dead_still_plays is False else "[dim]reported dead[/dim]"
        show(f"    Dead link:    {_url(case.dead_video_id)}  {dead}"
              + ("" if song.youtube_video_id == case.dead_video_id else f"  [dim](now in database: {current})[/dim]")
              + _about(case, case.dead_video_id))
    else:
        show("    Now:          [dim]no YouTube link[/dim]")
    for i, r in enumerate(case.replacements):
        latest = ("  [dim](its latest pick)[/dim]" if not case.dead_video_id and i == 0
                  and len(case.replacements) > 1 else "")
        version = _version_warning(case, r.video_id)
        warning = f"  [yellow]{escape(version)}[/yellow]" if version else ""
        show(f"    {'Suggested:  ' if case.dead_video_id else 'Leina Radio:'}  {_url(r.video_id)}  "
             f"{_plays_of(case, r.video_id)}" + _about(case, r.video_id, r) + warning + latest)
    _show_bad(case)
    _show_ours(case)
    files = escape(describe_files({r.file_name for r in case.reports}))
    show(f"    [dim]{'Reported' if case.dead_video_id else 'Found'} in {files}[/dim]")
    _show_auto_note(case)


def _show_auto_note(case) -> None:
    if case.auto_note:
        show(f"    [cyan]Left for you by the automatic check: {escape(case.auto_note)}[/cyan]")


def _video_choices(case, label: str) -> list:
    """The phone's videos, ours, those found bad before, paste, "N/A".
    "Use ..." takes a new video; "Keep ..." (_KEEP) only ever means leaving
    what the database has.
    Offered even when the check said it doesn't play - the user may know better.
    A stream or a version the song isn't comes after the other video
    (_offered_later()), so it isn't the one pre-selected."""
    choices = []
    for r in case.replacements:
        also = " - our search found it too" if r.video_id == case.our_video_id else ""
        note = _not_playing_note(case.plays.get(r.video_id)) + _version_note(case, r.video_id)
        choices.append(questionary.Choice(f"Use {label} ({r.video_id}){also}{note}", (USE_VIDEO, r.video_id)))
    if case.our_video_id and not any(r.video_id == case.our_video_id for r in case.replacements):
        note = _not_playing_note(case.plays.get(case.our_video_id)) + _version_note(case, case.our_video_id)
        choices.append(questionary.Choice(f"Use the link our search found ({case.our_video_id}){note}", (USE_VIDEO, case.our_video_id)))
    choices.sort(key=lambda choice: _offered_later(case, choice.value[1]))  # stable: the order otherwise
    for r in case.bad_replacements:
        choices.append(questionary.Choice(f"Use {label} ({r.video_id}) - found bad before: {case.bad[r.video_id]}",
                                          (USE_VIDEO, r.video_id)))
    together = videos_correct_together(case)
    if len(together) == 2:
        choices.append(questionary.Choice(f"Both links are correct ({together[0]}, {together[1]})", _SEVERAL))
    elif together[2:]:
        choices.append(questionary.Choice(_SEVERAL, _SEVERAL))
    return choices + [
        questionary.Choice(_PASTE, _PASTE),
        questionary.Choice(_NO_VIDEO, (NO_VIDEO, None)),
    ]


def _choices(case) -> list:
    choices = _video_choices(case, "the suggested link")
    if case.song.youtube_video_id == case.dead_video_id:
        choices.append(questionary.Choice(_KEEP, (KEEP, None)))
    choices += [questionary.Choice(_SKIP, _SKIP), questionary.Choice(_STOP, _STOP)]
    return choices


def _video_label(case, video_id: str) -> str:
    theirs = any(r.video_id == video_id for r in case.replacements)
    ours = video_id == case.our_video_id
    source = "Leina Radio and our search" if theirs and ours else "Leina Radio" if theirs else "our search"
    return f"{_url(video_id)}  (from {source})"


def _ask_several(case):
    """Which of the case's videos are correct and which is the main link:
    (decision, video id, additional video ids), or None to go back. A song's
    link is dead or missing on this screen, so the main link is always asked;
    a reported link YouTube didn't confirm gone may stay the main one."""
    videos = videos_correct_together(case)
    if len(videos) > 2:
        choices = [questionary.Choice(_video_label(case, v), v) for v in videos]
        videos = questionary.checkbox("Which links are correct?", choices=choices).ask() or []
        if not videos:
            return None
    if len(videos) == 1:
        return USE_VIDEO, videos[0], []
    choices = [questionary.Choice(_video_label(case, v), v) for v in videos]
    if case.dead_video_id and case.song.youtube_video_id == case.dead_video_id and case.dead_still_plays is not False:
        choices.append(questionary.Choice(f"{_KEEP_AS_MAIN} ({case.dead_video_id})", _KEEP_AS_MAIN))
    main = choose("Which one is the song's main link? The rest are saved as additional videos.", choices, back=_BACK)
    if main is None:
        return None
    if main == _KEEP_AS_MAIN:
        return KEEP, None, videos
    return USE_VIDEO, main, [v for v in videos if v != main]


def _ask(case, choices: list):
    """(decision, video id, additional video ids), _SKIP or _STOP."""
    while True:
        answer = questionary.select("What should the database do?", choices=choices).ask()
        if answer is None:
            return _STOP
        if answer == _SEVERAL:
            several = _ask_several(case)
            if several:
                return several
            continue
        if answer != _PASTE:
            return answer if isinstance(answer, str) else (*answer, [])
        url = (questionary.text("YouTube video link (nothing = back):").ask() or "").strip()
        if not url:
            continue
        video_id = extract_video_id(url)
        if video_id:
            return USE_VIDEO, video_id, []
        show(f"'{escape(url)}' isn't a YouTube video link.")


def request_cases(session, requests: list, lookups: RequestLookups, fetch: bool = True):
    """(kind, its cases) of every kind of request, in the order the review -
    this one and mdcli's - asks about them, each collected only when it's
    reached: albums before songs, so the songs Leina Radio also asked for one
    by one from an album fetched just before are in the database already."""
    yield "dead_link", collect_dead_link_cases(session, requests)
    yield "found_link", collect_found_link_cases(session, requests)
    yield "field_correction", collect_field_correction_cases(session, requests)
    yield "album_request", collect_album_request_cases(session, requests)
    yield "song_request", collect_song_request_cases(session, requests, lookups, fetch)


def _show_settled(cases: list, what: str, describe) -> None:
    """The cases needing no answer: "<count> <what>", then `describe(case)` each."""
    settled = [c for c in cases if not c.pending]
    if settled:
        show(f"\n{len(settled)} {what}:")
        for case in settled:
            show(f"    {describe(case)}")


def _check(cases: list, what: str, save: bool = True) -> None:
    """The automatic pass's check, while fresh; YouTube only for the rest.
    The videos found not to play are saved at once; not `save`: left to the
    caller to roll back (`mdcli requests list`)."""
    load_case_checks(cases, INBOX_CHECK_MAX_AGE_HOURS)
    unchecked = [c for c in cases if not c.checked_at]
    if save:
        mark_checked_videos([c for c in cases if c.checked_at])
    if not unchecked:
        return
    show(f"\nLooking for videos for {len(unchecked)} {what}...")
    stats = check_link_cases(
        unchecked,
        on_case=lambda i, case: show(f"  [{i}/{len(unchecked)}] {escape(case.song.artist.name)} - {escape(case.song.title)}"),
    )
    if save:
        submit_global_database_session()
    _print_check_stats(stats)


def check_corrections(cases: list) -> list:
    """The same for the YouTube links field corrections set; the ones YouTube was asked about."""
    load_case_checks(cases, INBOX_CHECK_MAX_AGE_HOURS)
    unchecked = [c for c in cases if c.video_id and not c.checked_at]
    if unchecked:
        show(f"\nChecking {len(unchecked)} YouTube link(s) set in Leina Radio...")
        _print_check_stats(check_correction_videos(unchecked))
    return unchecked


def _print_check_stats(stats: dict) -> None:
    if not stats["api"]:
        show("[yellow]YouTube Data API not available (no YOUTUBE_API_KEY in .env and no valid login) - "
              "checked with yt-dlp only.[/yellow]")
    if stats.get("blocked"):
        show(f"[yellow]YouTube blocked {stats['blocked']} yt-dlp check(s) (rate limiting / \"confirm you're not a bot\")"
              f"{' - the API still lists those videos, so they count as playing' if stats['api'] else ''}.[/yellow]")


# ==================== found links ====================

def _found_choices(case) -> list:
    return _video_choices(case, "Leina Radio's link") + [
        questionary.Choice("Wrong video - leave the song without a link (not offered again)", (REJECTED, None)),
        questionary.Choice(_SKIP, _SKIP),
        questionary.Choice(_STOP, _STOP),
    ]


def _review_links(cases: list, choices, apply) -> bool:
    """Ask about each open link case (checked already), `choices(case)`
    offered and `apply` storing the answer; whether the owner stopped."""
    for i, case in enumerate(cases, 1):
        _show_case(case, f"[{i}/{len(cases)}]")
        answer = _ask(case, choices(case))
        if answer == _STOP:
            return True
        if answer == _SKIP:
            continue
        decision, video_id, additional = answer
        apply(case, decision, video_id, additional=additional)
        submit_global_database_session()
    return False


def _link_label(case, videos: str) -> str:
    report = case.reports[0]
    return f"{escape(report.artist)} - {escape(report.title)} ({videos}): {case.status}"


def _review_dead_links(cases: list) -> bool:
    """Whether the owner stopped, as every _review_*()."""
    _show_settled(cases, "dead link report(s) need no answer", lambda case: _link_label(case, case.dead_video_id))
    open_cases = [c for c in cases if c.pending]
    if open_cases:
        _check(open_cases, "dead link report(s)")
    return _review_links(open_cases, _choices, apply_dead_link_decision)


def _review_found_links(cases: list) -> bool:
    _show_settled(cases, "link(s) found by Leina Radio need no answer",
                  lambda case: _link_label(case, ", ".join(r.video_id for r in case.all_replacements())))
    open_cases = [c for c in cases if c.pending]
    if open_cases:
        _check(open_cases, "song(s) Leina Radio found a link for")
        show(f"\n{len(open_cases)} link(s) Leina Radio found for songs without one:")
    return _review_links(open_cases, _found_choices, apply_found_link_decision)


# ==================== field corrections ====================

def _value(value) -> str:
    if value is None or value == "":
        return "[dim]empty[/dim]"
    return f'"{escape(str(value))}"' if isinstance(value, str) else escape(str(value))


def _artist_ref(session, artist_id) -> str:
    """The song's (covered) artist as shown: songs.artist_id by name."""
    artist = session.get(Artist, artist_id) if isinstance(artist_id, int) else None
    if artist is None:
        return f"#{artist_id} [dim](no longer in the database)[/dim]" if artist_id is not None else _value(None)
    return f'"{escape(artist.name)}" (#{artist.id}, {count_artist_songs(session, artist.id)} song(s))'


def _field_value(case, value) -> str:
    """A value as shown: a YouTube column's video as a link."""
    if case.is_video and value and value != NO_VIDEO_SENTINEL:
        return _url(str(value))
    if case.is_video and value == NO_VIDEO_SENTINEL:
        return f'"{NO_VIDEO_SENTINEL}" [dim](not on YouTube)[/dim]'
    return _value(value)


def _row_label(session, case) -> str:
    row = case.row
    if case.table_name == "artists":
        return f'artist #{row.id} "{escape(row.name)}", {count_artist_songs(session, row.id)} song(s)'
    if case.table_name == "albums":
        return f'album #{row.id} "{escape(row.title)}", {len(row.songs)} song(s)'
    return f"song #{row.id}"


def _show_correction(session, case, position: str) -> None:
    report = case.latest
    song = case.song
    if song is not None:
        show(f"\n{position} [yellow]{escape(song_artist_label(song))} - {escape(title_with_version(song))}[/yellow]  (song #{song.id})")
    else:
        show(f"\n{position} [yellow]{escape(report.artist)} - {escape(report.title)}[/yellow]  [red](that song is gone)[/red]")
    if case.title_differs:
        shown = ", ".join(sorted({f"{r.artist} - {r.title}" for r in case.reports}))
        show(f"    [red]The request showed it as[/red] {escape(shown)}")
    show(f"    Field:           {case.label}  [dim]({_row_label(session, case)})[/dim]")
    if case.row is not None and case.column_name == LATIN_COLUMNS[type(case.row)][1]:
        name = name_of(case.row)
        suggestion = suggest_latin(name, getattr(case.row, "language", None))
        hint = f"  [dim](suggested: {escape(suggestion)})[/dim]" if suggestion else ""
        show(f"    Written as:      {escape(name)}{hint}")
    if case.not_on_song:
        kind = "artist" if case.table_name == "artists" else "album"
        show(f"    [red]This {kind} isn't that song's any more - check it's the one meant.[/red]")
    had, now = ((_artist_ref(session, report.old_value), _artist_ref(session, case.current)) if case.names_artist
                else (_field_value(case, report.old_value), _field_value(case, case.current)))
    show(f"    Leina Radio had: {had}")
    changed = "  [yellow](changed since Leina Radio's copy)[/yellow]" if case.changed_since else ""
    show(f"    Now:             {now}{changed}")
    error = f"  [red]can't be stored: {escape(case.error)}[/red]" if case.error else ""
    shown = case.new_value if case.is_video and not case.error else report.new_value
    plays = f"  {_plays(case.plays.get(case.video_id))}" if case.video_id and case.checked_at else ""
    show(f"    Correction:      {_field_value(case, shown)}{plays}{error}")
    if case.bad:
        show(f"    [yellow]That video was found bad before: {escape(case.bad)}[/yellow]")
    if case.earlier_values:
        show(f"    [dim]Earlier asked for: {', '.join(_field_value(case, v) for v in case.earlier_values)}[/dim]")
    if case.is_artist:
        show("    [dim]Only this song moves to that artist - its current artist is not renamed.[/dim]")
    elif case.is_covered_artist:
        show("    [dim]Marks only this song" + (" as a cover of that artist" if case.new_value is not None
             else " as no cover of an artist (its original's title stays)") + " - the title isn't changed.[/dim]")
    elif rename_looks_like_other_artist(case, case.new_value) and credit_target_song(case) is not None:
        show("    [yellow]The new name doesn't look like a spelling fix - maybe only this song is by another "
              "artist.[/yellow]")
    if case.is_video:
        show("    [dim]Leina Radio already uses this link; keeping the current value leaves it on that link "
              "until the database's value changes.[/dim]")
    files = escape(describe_files({r.file_name for r in case.reports}))
    show(f"    [dim]Corrected {escape(report.corrected_at or '?')}, in {files}[/dim]")
    _show_auto_note(case)


def _value_notes(session, case, value) -> list:
    """Warnings for one value the owner might store."""
    notes = []
    for twin in artist_twins(session, case, value):
        notes.append(f'[yellow]Another artist is already called "{escape(twin.name)}" (#{twin.id}, '
                     f"{count_artist_songs(session, twin.id)} song(s)) - the same artist spelt twice?[/yellow]")
    latin = latin_form_to_check(case, value)
    if latin:
        notes.append(f'[yellow]Its Latin form "{escape(latin)}" stays as it is - change it in the editor '
                     f"if it no longer fits.[/yellow]")
    twin = album_title_twin(session, case, value)
    if twin is not None:
        notes.append(f'[yellow]The artist already has an album "{escape(twin.title)}" (#{twin.id}) - '
                     f"saving merges the two.[/yellow]")
    return notes


def _artist_target_choices(session, case, name, prefix: str = "") -> list:
    """The answers crediting the song to (or marking it a cover of) an artist called `name`."""
    verb, verb_new = (("Mark the song as a cover of", "Mark it as a cover of") if case.is_covered_artist
                      else ("Credit the song to", "Credit it to"))
    choices = [questionary.Choice(
        f'{prefix}{verb} "{twin.name}" (#{twin.id}, {count_artist_songs(session, twin.id)} song(s))',
        (MOVE_TO_ARTIST, twin)) for twin in artist_choices(session, case, name)]
    also = " (another artist of that name)" if choices else ""
    choices.append(questionary.Choice(f'{prefix}{verb_new} a new artist "{name}"{also}', (NEW_ARTIST, name)))
    return choices


def _correction_choices(session, case) -> list:
    if case.names_artist:
        old = replaced_artist(case)
        targets = ([] if case.error
                   else [questionary.Choice("Save: no cover of an artist", (ACCEPT, None))] if case.new_value is None
                   else _artist_target_choices(session, case, case.new_value))
        return [
            *targets,
            questionary.Choice("Type another artist", EDIT),
            questionary.Choice(f"Keep {_plain(old.name if old is not None else None)}", (REJECT, None)),
            questionary.Choice(_SKIP, _SKIP),
            questionary.Choice(_STOP, _STOP),
        ]
    choices = []
    # An artists.name correction may really mean "this song is another artist's"
    credit = [] if case.error or credit_target_song(case) is None else \
        _artist_target_choices(session, case, case.new_value, prefix="Only this song: ")
    other_artist = rename_looks_like_other_artist(case, case.new_value)
    if other_artist:
        choices += credit
    if not case.error:
        choices.append(questionary.Choice(
            f'Rename the artist for all its songs ({_plain(case.new_value)})' if credit
            else f"Save the correction ({_plain(case.new_value)})", (ACCEPT, None)))
        album = song_album_to_rename(case)
        if album is not None and case.new_value is not None:
            choices.append(questionary.Choice(
                f'Rename its whole album instead (#{album.id} "{album.title}", {len(album.songs)} songs)',
                (RENAME_ALBUM, None)))
        for twin in artist_twins(session, case, case.new_value):
            choices.append(questionary.Choice(
                f'Merge this artist into "{twin.name}" (#{twin.id}, which stays)', (MERGE_ARTIST, twin)))
    if not other_artist:
        choices += credit
    if version_label_error(case, case.new_value) is None:  # else no marker can be saved
        choices.append(questionary.Choice("Edit the value before saving", EDIT))
    choices += [
        questionary.Choice(f"Keep the current value ({_plain(case.current)})", (REJECT, None)),
        questionary.Choice(_SKIP, _SKIP),
        questionary.Choice(_STOP, _STOP),
    ]
    return choices


def _plain(value) -> str:
    return "empty" if value is None or value == "" else f'"{value}"' if isinstance(value, str) else str(value)


def _ask_correction(session, case):
    """(decision, value), _SKIP or _STOP."""
    for note in _value_notes(session, case, case.new_value):
        show(f"    {note}")
    while True:
        answer = questionary.select("What should the database do?", choices=_correction_choices(session, case)).ask()
        if answer is None:
            return _STOP
        if answer != EDIT:
            return answer
        if case.names_artist:
            typed = questionary.text("Artist's name:", default=case.new_value or "").ask()
            if not typed or not typed.strip():
                continue
            error = covered_artist_error(case, typed.strip())
            if error:
                show(f"[red]{escape(error)}[/red]")
                continue
            picked = questionary.select("Which artist?", choices=[
                *_artist_target_choices(session, case, typed.strip()),
                questionary.Choice("Back", None)]).ask()
            if picked is None:
                continue
            return picked
        start = case.new_value if case.new_value is not None else (case.latest.new_value or "")
        hint = (f'link or id, "{NO_VIDEO_SENTINEL}" = not on YouTube, ' if case.column_name == "youtube_video_id"
                else "link or id, " if case.is_video
                else f'"{SONG_KIND_FULL_ALBUM}" = a whole album, ' if case.column_name == "kind"
                else f'{", ".join(VERSION_KINDS)}, ' if case.column_name == "version_kind" else "")
        typed = questionary.text(f"New {case.label} ({hint}empty = no value):", default=str(start)).ask()
        if typed is None:
            continue
        value, error = coerce_field_value(case.table_name, case.column_name, typed)
        if error:
            show(f"[red]{escape(error)}[/red]")
            continue
        notes = _value_notes(session, case, value)
        for note in notes:
            show(f"    {note}")
        if notes and not ask_yes_no(f"Save {_plain(value)} anyway?"):
            continue
        return EDIT, value


def _credit_to_artist(session, case, decision, value) -> None:
    """A songs.artist_id / covered_artist_id answer, with the questions around
    it: what the old artist becomes when the new one is already on the song,
    and what to do with an old artist left without songs (as in the song
    editor) - a covered one only when another covered artist takes its place."""
    song = credit_target_song(case)
    old = replaced_artist(case)
    keep_old_as = None
    if decision == MOVE_TO_ARTIST and not case.is_covered_artist and additional_artist_role(song, value):
        keep_old_as = ask_old_artist_role(song, value)
        if keep_old_as is False:
            return
    apply_field_correction(session, case, decision, value, keep_old_as=keep_old_as)
    show(f"Now: {escape(song_artist_label(song))} - {escape(title_with_cover(song))}")
    heir = song.covered_artist if case.is_covered_artist else song.artist
    if old is not None and heir is not None and old.id != heir.id and is_unused(session, old):
        offer_removing_emptied(session, [old], heir)


def _review_field_corrections(session, cases: list) -> bool:
    unsupported = [c for c in cases if c.status == FIELD_UNSUPPORTED]
    open_cases = [c for c in cases if c.status == FIELD_OPEN]
    _show_settled(cases, "field correction(s) need no answer", lambda case: (
        f"{escape(case.latest.artist)} - {escape(case.latest.title)}, {case.label} -> "
        f"{_value(case.latest.new_value)}: {case.status}"))
    if unsupported:
        names = sorted({f"{c.table_name}.{c.column_name}" for c in unsupported})
        show(f"[yellow]{len(unsupported)} correction(s) of {', '.join(names)}, which this version can't correct - "
              f"their files stay in the inbox.[/yellow]")
    if open_cases:
        check_corrections(open_cases)
        show(f"\n{len(open_cases)} field correction(s) to look at:")
    for i, case in enumerate(open_cases, 1):
        if settled_meanwhile(case):
            continue
        _show_correction(session, case, f"[{i}/{len(open_cases)}]")
        answer = _ask_correction(session, case)
        if answer == _STOP:
            return True
        if answer == _SKIP:
            continue
        decision, value = answer
        if decision in (MOVE_TO_ARTIST, NEW_ARTIST) or (case.is_covered_artist and decision == ACCEPT):
            _credit_to_artist(session, case, decision, value)
            submit_global_database_session()
            continue
        old_video_wrong = False
        if decision in (ACCEPT, EDIT):
            old = replaced_video(case, case.new_value if decision == ACCEPT else value)
            if old:
                old_video_wrong = bool(ask_yes_no(f"Also remember the replaced video ({old}) as wrong for this song? "
                    "(It won't be used for it again, here or in Leina Radio.)"))
        apply_field_correction(session, case, decision, value, old_video_wrong=old_video_wrong)
        submit_global_database_session()
    return False


# ==================== songs to add ====================

_ADD = "add"
_ADD_SUGGESTED = "add suggested"
_ADD_FULL_ALBUM = "add full album"
_CORRECT = "correct"
_REJECT_SONG = "reject"
_SAME_SONG = "same song"


def _song_label(artist, title) -> str:
    return f"{artist or '(no artist)'} - {title}"


def _colored_song_label(artist, title) -> str:
    """_song_label() as rich markup, the artist and the title in song_colors'
    colours - a name with " - " in it otherwise hides where one ends."""
    return as_rich_markup(song_tokens(artist or "(no artist)", title))


def _show_song_request(case, position: str) -> None:
    report = case.latest
    show(f"\n{position} {_colored_song_label(report.artist, report.title)}")
    other = sorted({(r.artist, r.title) for r in case.reports} - {(report.artist, report.title)},
                   key=lambda pair: _song_label(*pair))
    if other:
        show(f"    Also asked for as {', '.join(_colored_song_label(*pair) for pair in other)}")
    show(f"    From:         {escape(', '.join(case.sources))}")
    if case.duration_s:
        minutes, seconds = divmod(case.duration_s, 60)
        # A 32-minute mix came named "<mix name> - After Dark" (2026-11-21)
        hint = ("  [yellow]as long as a full album or a mix - its names may be the video's, not a song's"
                "[/yellow]" if looks_like_full_album(None, case.duration_s) else "")
        show(f"    Length:       {minutes}:{seconds:02d}{hint}")
    album, year = case.metadata()["album"], case.metadata()["year"]
    if album or year:
        show(f"    Album, year:  {escape(str(album or '-'))}, {year or '-'}")
    for i, suggestion in enumerate(case.suggestions):
        label = "Looks like:" if i == 0 else "or:"
        show(f"    {label:<14}{_colored_song_label(*suggestion)}  [dim]({escape(case.suggested_from or '')})[/dim]")
    if case.suggestions and case.reading_doubt:
        show(f"    [dim]{'':<14}not pre-selected: {escape(case.reading_doubt)}[/dim]")
    if case.possible is not None:
        song, why = case.possible
        show(f"    {'May be:':<14}#{song.id} {_colored_song_label(song_artist_label(song), song.title)}"
             f"  [dim]({escape(why)})[/dim]")
        if getattr(case, "possible_doubt", None):
            show(f"    [dim]{'':<14}not pre-selected: {escape(case.possible_doubt)}[/dim]")
    for video_id in case.youtube_video_ids:
        show(f"    YouTube:      {_url(video_id)}")
    for track_id in case.spotify_track_ids:
        show(f"    Spotify:      https://open.spotify.com/track/{track_id}")
    files = escape(describe_files({r.file_name for r in case.reports}))
    show(f"    [dim]Asked {escape(report.requested_at or '?')}, in {files}[/dim]")
    _show_auto_note(case)


def _song_request_choices(case) -> list:
    """The answers offered for a song request, the first one pre-selected. A
    request as long as a full album or a mix (full_album_offer()) is offered
    as one first: mixes are added, not rejected (owner, 2026-11-26)."""
    report = case.latest
    suggested = case.suggested
    offer = full_album_offer(case)
    as_full_album = ([questionary.Choice([("", "Add it as a full album / mix ("),
                                          *song_tokens(report.artist, report.title), ("", ")")], _ADD_FULL_ALBUM)]
                     if offer is not False and report.artist and not is_generic_channel_artist(report.artist)
                     and case.metadata().title else [])
    # A song of the database it may be, though nothing settled it, first
    # ("Defekt Muzgó" / "Defekt mózgu", 2026-12-02)
    same = ([questionary.Choice([("", f"It is #{case.possible[0].id} "),
                                 *song_tokens(song_artist_label(case.possible[0]), case.possible[0].title),
                                 ("", " already - nothing to add")], (_SAME_SONG, case.possible[0]))]
            if case.possible is not None else [])
    # A title of junk only ("(HQ)") is no title once cleaned: nothing to add as
    readings = [questionary.Choice([("", "Add it as "), *song_tokens(*suggestion)], (_ADD_SUGGESTED, suggestion))
                for suggestion in case.suggestions if case.metadata(*suggestion).title]
    # A generic Topic channel ("Release") is never the artist
    as_asked = ([questionary.Choice([("", "Add it as asked (" if suggested else "Add it to the database ("),
                                     *song_tokens(report.artist, report.title), ("", ")")], _ADD)]
                if report.artist and not is_generic_channel_artist(report.artist) and case.metadata().title else [])
    # A reading MusicBrainz doubts goes after the names as asked
    # ("Mountain" / "Mississippi Queen" isn't Queen's "Mississippi", 2026-12-11)
    in_order = [*as_asked, *readings] if case.reading_doubt and as_asked else [*readings, *as_asked]
    # ... and a song of another performer than the one the request names
    # after them (Песняры's "Пагоня" asked as Багдановіч's, 2026-12-11)
    doubted = bool(getattr(case, "possible_doubt", None))
    return [
        *([] if doubted else same),
        *(as_full_album if offer else []),
        *in_order,
        *(same if doubted else []),
        *(as_full_album if offer is None else []),
        questionary.Choice("Correct the artist / title, then add it", _CORRECT),
        questionary.Choice("Reject - Leina Radio won't ask for it again", _REJECT_SONG),
        questionary.Choice(_SKIP, _SKIP),
        questionary.Choice(_STOP, _STOP),
    ]


def _ask_song_request(case):
    """(_ADD, artist, title, full_album), (_SAME_SONG, song), _REJECT_SONG, _SKIP or _STOP."""
    report = case.latest
    suggested = case.suggested
    offer = full_album_offer(case)
    choices = _song_request_choices(case)
    while True:
        answer = questionary.select("What should the database do?", choices=choices).ask()
        if answer is None:
            return _STOP
        if isinstance(answer, tuple) and answer[0] == _ADD_SUGGESTED:
            return _ADD, *answer[1], False
        if isinstance(answer, tuple) and answer[0] == _SAME_SONG:
            return answer
        if answer in (_ADD, _ADD_FULL_ALBUM):
            return _ADD, report.artist, report.title, answer == _ADD_FULL_ALBUM
        if answer != _CORRECT:
            return answer
        default_artist, default_title = suggested or (report.artist, report.title)
        artist = (questionary.text("Artist:", default=default_artist or "").ask() or "").strip()
        title = (questionary.text("Title:", default=default_title or "").ask() or "").strip()
        if not (artist and title and case.metadata(artist, title).title):
            show("[red]Both the artist and the title are needed. A title of upload words only (\"(HQ)\") is none.[/red]")
            continue
        full_album = offer is not False and bool(ask_yes_no("Add it as a full album / mix (no = a song)?"))
        return _ADD, artist, title, full_album


def _add_requested_songs(session, approved: list, after_import=None) -> None:
    """The approved songs ((case, artist, title, full_album) each) through
    the import, in one batch (its questions about similar artists / songs
    come at the end, as for any import), then `after_import(result)` - the
    menu's offer to fill in their missing data."""
    if not approved:
        return
    from utils.discoveries.import_engine import ImportResult, run_import_batch

    show(f"\nAdding {len(approved)} song(s) Leina Radio asked for...")
    # A video that doesn't play is neither the new song's link nor the found one's
    check = VideoCheck()
    videos = [v for case, *_ in approved for v in case.youtube_video_ids]
    if videos:  # yt-dlp, seconds each
        say("Checking that their videos play...")
        check.ask_all(videos, lambda done, total: done % 10 == 0 and say(f"   {done}/{total}"))
    for case, *_ in approved:
        unplayable_videos(session, case, video_check=check)
    entries = [case.metadata(artist, title, full_album=True) if full_album else case.metadata(artist, title)
               for case, artist, title, full_album in approved]
    result = run_import_batch(entries)
    submit_global_database_session()
    left_out = []
    for (case, artist, title, _), entry in zip(approved, entries):
        if entry.song_id is None:
            case.left_out = result.why_skipped(entry) if isinstance(result, ImportResult) else None
            left_out.append(f"{artist} - {title}" + (f" ({case.left_out})" if case.left_out else ""))
        else:
            mark_song_added(session, case, artist, title, entry.song_id)
    submit_global_database_session()
    if left_out:
        warn(f"The import left out {len(left_out)} of them - they stay to be resolved: " + "; ".join(left_out))
    if after_import is not None:
        after_import(result)


def _settled_song_label(case) -> str:
    also = (f" (#{case.existing.id} {escape(song_artist_label(case.existing))} - {escape(case.existing.title)}"
            f"{', ' + videos_saved_text(case) if any(case.videos_saved) else ''})"
            if case.existing is not None else "")
    return f"{escape(_song_label(case.latest.artist, case.latest.title))}: {case.status}{also}"


def _review_song_requests(session, cases: list, lookups: RequestLookups, after_import=None) -> bool:
    _show_settled(cases, "song(s) Leina Radio asked for need no answer", _settled_song_label)
    open_cases = [c for c in cases if c.pending]
    if open_cases:
        load_case_checks(open_cases, INBOX_CHECK_MAX_AGE_HOURS)
        show(f"\n{len(open_cases)} song(s) Leina Radio played that aren't in the database:")
    approved = []
    stopped = False
    for i, case in enumerate(open_cases, 1):
        lookups.suggest(case)
        _show_song_request(case, f"[{i}/{len(open_cases)}]")
        answer = _ask_song_request(case)
        if answer == _STOP:
            stopped = True
            break
        if answer == _SKIP:
            continue
        if answer == _REJECT_SONG:
            reject_song_request(session, case)
            submit_global_database_session()
            continue
        if answer[0] == _SAME_SONG:
            settle_as_song(session, case, answer[1], VideoCheck())
            submit_global_database_session()
            continue
        _, artist, title, full_album = answer
        approved.append((case, artist, title, full_album))
    # What was approved before a stop is still added
    _add_requested_songs(session, approved, after_import)
    return stopped


_FETCH_ALBUM = "fetch album"
_CORRECT_ALBUM = "correct album"
_REJECT_ALBUM = "reject album"


def _album_request_choices(case) -> list:
    """The answers offered for an album request, the first one pre-selected."""
    report = case.latest
    return [
        questionary.Choice(f"Fetch the album ({report.artist} - {report.album})", _FETCH_ALBUM),
        questionary.Choice("Correct the artist / album, then fetch it", _CORRECT_ALBUM),
        questionary.Choice("Reject - Leina Radio won't ask for it again", _REJECT_ALBUM),
        questionary.Choice(_SKIP, _SKIP),
        questionary.Choice(_STOP, _STOP),
    ]


def _show_album_request(case, position: str) -> None:
    report = case.latest
    show(f"\n{position} [bold]{escape(report.artist)} - {escape(report.album)}[/bold]"
         + (f" ({case.year})" if case.year else ""))
    show(f"    From {', '.join(case.sources)}; {describe_files(r.file_name for r in case.reports)}")
    if case.spotify_album_id:
        show(f"    Leina Radio found it on Spotify: https://open.spotify.com/album/{case.spotify_album_id}")
    if case.youtube_playlist_id:
        show(f"    ... and on YouTube: https://www.youtube.com/playlist?list={case.youtube_playlist_id}")


def fetch_requested_album(session, case, artist: str, album: str) -> bool:
    """Fetch the album (album_tracks_review.fetch_album()); recorded as fetched
    once the database has songs of it - else (no tracklist found, nothing
    ticked) the case stays open. Commits."""
    from utils.ui.album_tracks_review import fetch_album
    ids = {"spotify_album_id": case.spotify_album_id} if case.spotify_album_id else {}
    song_ids = fetch_album(artist, album, ids)
    if not song_ids:
        show("[yellow]Left for later.[/yellow]")
        return False
    mark_album_fetched(session, case, artist, album, song_ids)
    submit_global_database_session()
    return True


def _review_album_requests(session, cases: list) -> bool:
    _show_settled(cases, "album(s) Leina Radio asked for need no answer",
                  lambda case: f"{escape(case.latest.artist)} - {escape(case.latest.album)}: {case.note}")
    open_cases = [c for c in cases if c.pending]
    if open_cases:
        show(f"\n{len(open_cases)} whole album(s) Leina Radio asked for:")
    for i, case in enumerate(open_cases, 1):
        _show_album_request(case, f"[{i}/{len(open_cases)}]")
        answer = questionary.select("What should the database do?", choices=_album_request_choices(case)).ask()
        if answer in (None, _STOP):
            return True
        if answer == _SKIP:
            continue
        if answer == _REJECT_ALBUM:
            reject_album_request(session, case)
            submit_global_database_session()
            continue
        artist, album = case.latest.artist, case.latest.album
        if answer == _CORRECT_ALBUM:
            artist = (questionary.text("Artist:", default=artist).ask() or "").strip()
            album = (questionary.text("Album:", default=album).ask() or "").strip()
            if not (artist and album):
                show("[red]Both the artist and the album are needed - skipped.[/red]")
                continue
        fetch_requested_album(session, case, artist, album)
    return False


def _review_deleted_requests(session) -> bool:
    """The songs Leina Radio asked for that were added and deleted since:
    reject each (Leina Radio then shows it as rejected) or skip it. Whether
    the owner stopped."""
    items = deleted_song_requests(session)
    if not items:
        return False
    show(f"\n{len(items)} song(s) Leina Radio asked for were deleted since:")
    show("    [dim]Leina Radio won't ask for them again by itself - it shows them as not in the database.[/dim]")
    for i, item in enumerate(items, 1):
        report = item.case.latest
        show(f"\n[{i}/{len(items)}] {_colored_song_label(report.artist, report.title)}")
        added = item.added_as
        show(f"    Added as:     {_colored_song_label(added.get('artist'), added.get('title') or '?')}"
             f"  [dim](#{item.song_id}, deleted since)[/dim]")
        for video_id in item.case.youtube_video_ids:
            show(f"    YouTube:      {_url(video_id)}")
        for track_id in item.case.spotify_track_ids:
            show(f"    Spotify:      https://open.spotify.com/track/{track_id}")
        files = {r.file_name for r in item.case.reports if r.file_name}
        if files:
            show(f"    [dim]Asked {escape(report.requested_at or '?')}, in {escape(describe_files(files))}[/dim]")
        answer = questionary.select("What should the database do?", choices=[
            questionary.Choice("Reject - Leina Radio won't ask for it again", _REJECT_SONG),
            questionary.Choice(_SKIP, _SKIP),
            questionary.Choice(_STOP, _STOP),
        ]).ask()
        if answer in (None, _STOP):
            return True
        if answer == _REJECT_SONG:
            reject_deleted_song_request(session, item)
            submit_global_database_session()
    return False


def _rejected_label(item) -> str:
    when = (item.rejected_at or "?")[:16].replace("T", " ")
    videos = ", ".join(_url(v) for v in item.youtube_video_ids) or "no video"
    return f"{_song_label(item.artist, item.title)}  ({videos}; rejected {when})"


def _reopen_rejected(session) -> bool:
    """Manage database -> "Resolve new requests" -> "Reopen rejected
    requests": tick rejections to undo (song_request_rejections.reopen_rejected_requests());
    whether any were. Nothing is ticked at first."""
    items = rejected_requests(session)
    if not items:
        show("No rejected song requests.")
        return False
    show(f"\n{len(items)} rejected song request(s), newest first. A reopened one is no longer rejected "
         "(Leina Radio stops showing it so) and the next review asks about it again.")
    picked = tick_items("Which ones to reopen (space toggles, enter confirms)?", items, _rejected_label)
    if not picked:
        show("Nothing reopened.")
        return False
    moved = reopen_rejected_requests(session, picked)
    show(f"[green]Reopened {len(picked)} request(s)[/green]; {len(moved)} file(s) moved back to "
         f"{INBOX_DIR / 'review'}.")
    without_file = [item for item in picked if not item.files or not set(item.files) & set(moved)]
    if without_file:
        warn(f"{len(without_file)} of them had no file left in processed/ - the next review can't ask about "
             "them; add those songs by hand if they're wanted: "
             + "; ".join(_song_label(item.artist, item.title) for item in without_file))
    return True


def show_auto_changes(entries: list[dict]) -> None:
    for entry in entries:
        when = (entry.get("at") or "?")[:16].replace("T", " ")
        show(f"  [dim]{escape(when)}[/dim]  {escape(entry.get('text', '?'))}")


def _auto_pass(session) -> None:
    """The automatic pass over new/, shown as it goes."""
    requests = read_new_requests()
    show(f"Checking {len(requests)} new request file(s) automatically first...")
    result = auto_resolve(
        session, requests, shown=True,
        on_case=lambda i, n, case: show(f"  [{i}/{n}] {escape(case.song.artist.name)} - {escape(case.song.title)}"))
    for request in result.rejected:
        show(f"[red]{escape(request.name)}[/red] isn't a readable request ({escape(request.error)}) - "
              f"moved to {INBOX_DIR / 'rejected'}")
    if result.check_stats:
        _print_check_stats(result.check_stats)
    if result.changes:
        show(f"\n[green]Changed automatically ({len(result.changes)}):[/green]")
        show_auto_changes(result.changes)
    show(f"{len(result.moved)} file(s) done, {len(result.left)} left for you to review.")


def resolve_new_requests(after_import=None) -> None:
    """Manage database -> "Resolve new requests". `after_import(result)` is
    called once the approved song requests are added (an ImportResult)."""
    if not inbox_available():
        show(f"The inbox isn't available: {inbox_unavailable_message()}")
        return
    new_count, review_count = len(new_request_paths()), len(review_request_paths())
    session = open_and_set_global_database_sessions()[0]
    deleted_count = len(deleted_song_requests(session))
    held_count = len(held_trims())
    history = auto_report()
    show(f"New request files (not checked yet): {new_count}")
    show(f"Waiting for your review (checked automatically): {review_count}")
    if deleted_count:
        show(f"Songs Leina Radio asked for, deleted since: {deleted_count}")
    if held_count:
        show(f"Start / end times and song lists of recordings from Leina Radio waiting for you: {held_count}")
    rejected_count = session.query(RejectedSongRequest).count()
    review_label = "Review the requests"
    history_label = f"Show what the automatic check changed ({len(history)})"
    reopen_label = "Reopen rejected requests (asked again in the next review)"
    choices = (([review_label] if new_count or review_count or deleted_count or held_count else [])
               + ([history_label] if history else []) + ([reopen_label] if rejected_count else []))
    if not choices:
        show("No new requests in the inbox.")
        return
    answer = questionary.select("What now?", choices=choices + ["Back"]).ask()
    # Back to the question after these: the report alone ended Run all's
    # requests step unreviewed
    while answer in (history_label, reopen_label):
        if answer == history_label:
            show_auto_changes(history)
            mark_auto_report_shown()
        elif _reopen_rejected(session):
            if review_label not in choices:
                choices.insert(0, review_label)
        choices.remove(answer)
        if not choices:
            return
        answer = questionary.select("What now?", choices=choices + ["Back"]).ask()
    if answer != review_label:
        return

    if new_count:
        _auto_pass(session)
    requests = read_review_requests()
    stopped = _review_request_files(session, requests, after_import) if requests else False
    if not stopped:
        _review_deleted_requests(session)
        review_held_trims(session)


def _review_request_files(session, requests: list, after_import=None) -> bool:
    """Every part of resolve_new_requests() about the files in review/;
    whether the owner stopped."""
    show(f"\n{len(requests)} request file(s) to review.")

    requests, rejected = set_aside_unreadable(requests)
    for request, target in rejected:
        show(f"[red]{escape(request.name)}[/red] isn't a readable request ({escape(request.error)}) - moved to {target.parent}")
    for request in requests:
        if not request.supported:
            show(f"[yellow]{escape(request.name)}[/yellow] is request format {request.format}; this version reads "
                  f"format 1 - left in the inbox for a newer version.")
        elif request.unknown_tables:
            show(f"[yellow]{escape(request.name)}[/yellow] also has {', '.join(request.unknown_tables)}, which this "
                  f"version can't handle yet - the file stays in the inbox.")

    lookups = RequestLookups(session)
    reviews = {
        "dead_link": _review_dead_links,
        "found_link": _review_found_links,
        "field_correction": lambda cases: _review_field_corrections(session, cases),
        "album_request": lambda cases: _review_album_requests(session, cases),
        "song_request": lambda cases: _review_song_requests(session, cases, lookups, after_import),
    }
    all_cases, stopped = [], False
    for kind, cases in request_cases(session, requests, lookups):
        all_cases += cases
        # Not asked after a stop, but they still keep their files in review/
        stopped = stopped or reviews[kind](cases)
    submit_global_database_session()  # the videos of requested songs found in the database

    moved, left = finish_request_files(requests, all_cases)
    if moved:
        show(f"\n{len(moved)} request file(s) done - moved to {INBOX_DIR / 'processed'}.")
    if left:
        show(f"{len(left)} request file(s) stay in the inbox for next time.")
    return stopped
