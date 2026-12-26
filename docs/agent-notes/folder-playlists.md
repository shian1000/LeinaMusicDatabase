# Files matched to songs: folder playlists, file fixes, covers from mp3s

Scope: `src/utils/discoveries/` outside the fetchers (those: discovery-modules.md).
The short index of every module is `AGENTS.md` → Module map.

## `src/utils/discoveries/` and `LocalSongMatcher`

`src/utils/discoveries/` — external-metadata fetchers (one kind of lookup per function a
module defines - albums, years, lyrics, album tracklists: `discovery_settings.KINDS`, each with its own config and
stats file; a new kind is a row there, never a copy of the functions), the MP3-tag import (metadata-building only
now — the actual resolve/create/conflict-review engine moved to `import_engine.py`, shared with
`utils/youtube/import_from_playlist.py`). `import_engine.LocalSongMatcher` is the read-only
"which existing song is this file?" lookup, shared by the cover import and playlists from a
folder. It's deliberately looser than the import's own `find_existing_song()` check: it matches
the main artist of "A ft. B", a tag title that starts with the artists ("A & B — Title",
`import_engine.title_after_artists()`), and titles with brackets, trailing junk, a trailing
unbracketed "feat. X" (tried after the title with it, so an original beats its "ft." version), a
trailing year of the asked title ("... [Full Length] 2006"; a stored title keeps its own, and is tried with it first, so
"Party Like It's 1999" meets itself and "Blue Monday" isn't "Blue Monday 1988": `_title_cores()` / `_stored_core()`), a leading track number
("T03: ", `text_utils.strip_track_number_prefix()`), a leading "The" (tried after the title with it, so
"The Man" beats "Man") and words standing for "&"
(`TITLE_AMPERSAND_WORDS`: "and", "i", "und", ...; `normalize()` drops the "&" itself) stripped. Don't swap one
for the other: a loose "already exists" in the import would skip genuinely new songs. The import's
`find_existing_song()` takes a stored title only with a bracket or trailing junk more ("Engel" is
"Engel (Remastered)"), never one merely containing it: "Drzewa" was "Dlaczego drzewa nic nie
mówią" until 2026-11-12, and a folder playlist gave that song another one's video. A word's
"-in'" counts as "-ing" there ("Singin' That Rock'n'roll" is "Singing that rock'n'roll", which the
owner was asked about, answered no and got twice, 2026-12-08).

## `folder_playlist.py`

`folder_playlist.py` is Users → Enter user database → "Create playlist from folder". It puts
every mp3 in alphabetical path order. Files with no song are walked through one by one (name,
folder, what was read). For each, the user can search by title across all artists
(`import_engine.find_songs_by_title()`, for files with no usable artist). Picking a candidate
isn't final: the user confirms it or switches to the manual search. They can also search the
database (`search_and_pick_db_object()`; one file per cleared screen, the previous file's
decision on top, a key press first when auto-accepted files were listed), add it as a new song (`folder_playlist.add_song_for_file()`,
the existing artist/song reused, a title that is a known artist offered swapping, `possible_swap_artist()`), keep it in the playlist without a song (a track with
`song_id` NULL), or leave it out of the playlist (the file itself is never touched). Only "Stop"
leaves the playlist unsaved. A file whose tag artist the artist search can't find (a typo: "Liiquid tension
experiment" — the search is substring-based, so it gets no candidates at all) gets
`LocalSongMatcher.match_similar()`'s suggestion first — unless it's the same title with an artist
spelt at least `load_auto_accept_artist_similarity()` alike (Settings → "Auto-accept similar
artist names", `utils/discoveries/file_matching_settings.py`, default 0.9, 1 = always ask;
`match_confident()`), which is matched without asking, listed after matching and offered the
name/tag fix — (the tags' artist and title swapped, else a
similar title of the tag artist — `FILE_TITLE_SIMILARITY_THRESHOLD`, "Losing TimeGrande Finale",
or a stored title's part after "〜" / "～" ("悲しみがとまらない 〜I CAN'T STOP THE LONELINESS"),
or one the file's title starts with, `FILE_TITLE_PREFIX_MIN_LENGTH`, "Tubthumping  Officiel …",
never taken by `match()` since nobody confirms there; for a file with no artist, the one song
with its title, also not in `match()`, and when 2–5 songs share it, a list to pick from
(`title_candidates()`, `FILE_TITLE_CANDIDATES_MAX`) — else
same title by a resembling artist — its name, a synonym, or one part of a joined name not split
yet, "College" of "College & Electric Youth" — only when exactly one song fits; else a tag artist
the database doesn't know (or one left without songs) read with the title as one, "Svefn" - "g-englar" → "Svefn-G-Englar"
(`joined_title()`, for a split name once written back into the file; never auto-accepted)), which the user confirms.
When none of those fits, up to 3 closest songs by `LocalSongMatcher.best_guesses()` /
`match_score()` are offered (title, and the artist when the file has one, the tags also read with
artist and title swapped, a surely joined artist as its main artists ("A feat. B" as A), and a
title "X By Y" as X by Y when the database knows an artist Y,
`by_artist()`; the title alone must
reach Settings → "Closest songs: minimum score", default 0.6, kept with the auto-accept setting in
`file_matching_settings.py`), the cursor on "None of these". Every suggestion shows its score; the
only one reaching Settings → "Closest songs: auto-accept score" (default 0.99) is taken without
asking and listed as auto-accepted — for a file with no artist (scored on its title alone) only the
one song with its title, and only a distinctive title (`import_engine.is_distinctive_title()`,
`NAMELESS_AUTO_ACCEPT_MIN_WORDS` / `_CHARS`: "Intro" always asks), unless its title "X By Y"
names a known artist Y, then like a file with an artist. `match()` (files.db, covers) takes
`match_similar()`'s safe guesses without asking, never the title-only ones nor these. After saving, files whose song was confirmed or picked are offered "Fix the names and
tags" (`mp3_utils.rename_to_song()` → "Artist - Title.mp3", never overwriting), the rest a plain
tag update (`mp3_utils.write_song_tags()`, which never writes the "Singles" sentinel as an album).

## `file_fixes.py`

`file_fixes.py` is Manage database → "Fix names and tags for mp3 files that are in the database"
(`utils/ui/file_fix_review.py`): a folder's files matched by `build_folder_playlist()` without
asking (no closest-song guesses), renamed / re-tagged after their song on one confirm; files in
the library folder get a warning (a renamed file is new to files.db).

## `folder_youtube_playlist.py`

`folder_youtube_playlist.py` is "Create playlist from folder and compare with YT playlist": the
same folder playlist, each file paired with a video of a YouTube playlist (same database song, the
song's own link, else resembling artist + title - from the tags or the file name, whichever fits
the video better (`_readings()`; wrong tags like "Track 05" are common), or for a file with no artist the same title when
only one video has it, the video's artist then taken for the file; the rest by hand from the unpaired ones — only the
`FILE_PAIR_VIDEO_CHOICES_MAX` most alike listed plus a search, since a `questionary` list taller
than the terminal draws its hidden part as blank lines; the cursor on "Keep it without a YouTube
link", since the most alike is often another song of the artist and an Enter took it), whose
link becomes the track's (`FolderTrack.youtube_link`, which `assign_song()` keeps). Once the
playlist is saved, the videos are offered to their songs in one checkbox list
(`utils/ui/video_link_review.py`; certain pairings ticked - the same song, picked by hand under a
resembling name - ones by resembling names or picked by hand under another title not, nor, however sure, a video whose
title names another version or artist than the song's, `names_another_recording()`: "The Dream (Live on KEXP)"): a song without a link gets the video as its own, one with a link (or
"N/A") as an additional video (`utils/database/additional_videos.py`, [catalog-songs.md](catalog-songs.md)). A saved playlist's
"Save its YouTube videos on the songs" offers the same, none ticked. A video
without a file can be a track with `file` None; one whose title is a known artist and whose artist
is not gets the import's swap check (`possible_swap_artist()`) and a choice to read it the other way
round, never unasked. That screen also offers the closest songs (`closest_songs()`), the cursor on
adding the video (a video with no closest song and no swap to offer, its song found or not, is added without asking, and so is one whose closest song the auto-accept settings take as for a file, `sure_song()`); turning them down sets `YouTubeEntry.closest_rejected` (their ids), or the review after it would ask about them twice, and so would adding the video as a new song (`_closest_to_typed()` skips them, and the search altogether for the names as read). Deleted / private videos and those giving neither
an artist nor a title are skipped (`youtube_entries()`), only counted. Saved in the YouTube playlist's order, unpaired
files last, with source `folder`, not `youtube`: Leina Radio re-imports `youtube` playlists from
their source.

## `mp3_covers.py`

`mp3_covers.py` is Fetch database data → "Import covers from mp3 tags": embedded APIC pictures → one ≤600 px JPEG per album in
`<database_dir>/covers/`, matched to songs like the tag import (`read_file_metadata()`,
`find_existing_song()`), non-square video frames skipped; see its docstring and
`docs/runbooks/database.md`. `docs/agent-notes/discovery-modules.md` (fetcher
loading, result validation, shared browser, scraping failure modes) and
`docs/agent-notes/import-pipeline.md` (why import is slow, the shared engine).
