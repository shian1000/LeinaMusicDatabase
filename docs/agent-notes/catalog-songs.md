# Songs in the catalog: covers, versions, projects, videos, duplicates

Scope: `src/utils/database/` modules about what a song row is and what refers to it.
The short index of every module is `AGENTS.md` → Module map.

## `files_index.py` - the music library index

`src/utils/database/files_index.py` — `files.db`, the music library index: one row per audio
file under `local_library_dir` (path relative to it), its `songs.id` matched with
`read_file_metadata()` + `LocalSongMatcher`, artist/title from tags as a fallback. Settings →
Server → "Index music library", and once a day at startup after the backup, right before the
databases are copied for the phone (which downloads `files.db` too). Only new/changed files are
re-read, and old unmatched ones are rematched only when the catalog fingerprint changes — the
artists are looked up in memory (`database_getter.ArtistPool`). A file matched to the
wrong song is pinned by hand to another, or to none (`link_file_to_song()`, `mdcli file set`). "Import data from
YouTube playlist" ends by offering that scan for its songs without a file
(`utils/ui/library_link_prompt.py`). Schema only from `migrations/files/`;
merges/deletions reach it through `song_references.apply_song_id_changes()`. Details:
`docs/data-model.md`, `docs/runbooks/database.md`.

## `additional_videos.py`

`additional_videos.py` — `additional_youtube_videos` (migration 0018): a song's YouTube videos
other than its own link, keyed by video, only so Leina Radio (after `songs.youtube_video_id`,
which wins) and the inbox's song requests (`song_for_video()`) recognise another upload as the
song; never played or searched for. Filled from the compared folder playlist ([folder-playlists.md](folder-playlists.md)), by
`merge_songs()` (the dropped song's link), by "Resolve new requests" (several links marked
correct, the owner picks the main one) and by an import or a song request that finds the song
under another link (`import_engine._backfill_youtube_link()`, `inbox_song_requests._settle()`;
a song without a link gets the video as its own; owner's choice 2026-11-17, a phone playlist
showed such songs as not in the database); a trigger follows merges / deletions,
`mark_bad_videos()` for a song drops its row. Look a video's song up with `song_for_video()`,
all of them at once with `songs_by_video()` (settled requests counted, a video marked wrong for the song not).

## `video_durations.py`

`video_durations.py` — `youtube_video_durations` (migration 0017), YouTube videos' lengths by id,
asked once (`video_durations_via_api()`, each batch stored as it comes); "Find full albums" reads
them, Leina Radio sums them for playlists. A live stream's 0 is never stored. Song requests
Leina Radio sent without a length get their video's (`inbox_song_requests.fill_video_lengths()`,
in `collect_song_request_cases()`, one batched API call for all, stored uncommitted in the
caller's session), so `SongRequestCase.duration_s` - the `video_minutes` fact, the full-album
offer - is known for them too; no API = unknown, never 0. `nearest_length()` / `lengths_far_apart()`: a song's
known length nearest to another one, and whether two are too far apart for one recording
(`SONG_REQUEST_FAR_LENGTH_RATIO`; a video and its library file are so for 2.7% of 1,639 songs).

## `recording_trims.py`

`recording_trims.py` — where a recording's music starts and ends (the intro / outro around the
song), per recording, never per song: music.db's public `youtube_video_trims` (migration 0030,
by video like the durations) and files.db's private `file_trims` (files/0002 - never music.db,
which would publish library file ids); NULL start / end = the very start / end. `set_by_owner`
1 = the owner's (Song actions / mdcli): never replaced from Leina Radio, a cleared one kept as a
row with neither time; Leina Radio's cleared trim deletes the row, the latest of its `set_at`s
wins. Taken only from a logged-in user with the `edit_recording_trims` permission (owner,
2026-12-18; `take_trims(requests, may)`), anyone else's rows dropped. Leina Radio sends `recording_trims`
request rows (one check, `musicdatabase_core/recording_trims.trim_problem()`, in the inbox reader
and MDW's vetting: a bad row rejects the file); the automatic pass takes them into
`Inbox/recording_trims.json` and stores those of a recording a song has (link, music video,
additional video, a settled request's video, any files.db file) while the built-in rule
`recording_trims` is on - off, they wait for the owner at the end of "Resolve new requests"
(`utils/ui/trim_review.py`); a requested song's video waits for its request (90 days). The owner
sets them in Song actions → "Start and end of recordings" and `mdcli song trim`. Names and
columns are the app's contract ([handoff](../handoffs/recording-trims-for-musicdatabaseapp.md)).

## `recording_tracklists.py`

`recording_tracklists.py` — the songs inside one recording (a compilation, `songs.kind`
'full_album'): music.db's public `youtube_video_tracks` (migration 0031) and files.db's private
`file_tracks` (files/0003). A second table of each, `..._tracklists`, holds `set_at` /
`set_by_owner` per list and keeps the row of a cleared one, so an older list can't bring it back.
Requests share `recording_trims.py`'s steps, rule, permission and waiting file: an entry with
"tracks" is a list. One check for the inbox and MDW: `musicdatabase_core/recording_tracklists.py`;
a start past the recording's length is let through on purpose (a list pasted from another upload).
A track's song: the phone's id when it still exists, else `LocalSongMatcher.match_exact()` - never
the looser match, nobody reviews it - and never a full album. `link_missing_tracks()` tries the
rest again at the end of `run_import_batch()` when it added songs (~10 ms a track). Merges and
deletions: a trigger on `song_id_changes` in music.db, `song_id_replay.replay()` for files.db.
`parse_tracklist()` reads a pasted list as the app's `parseTracklist()` does; keep them alike
([handoff](../handoffs/recording-tracklists-for-musicdatabaseapp.md)).

## `projects.py`

`projects.py` — the `projects` dictionary and `songs.project_id` (migration 0019): the series a
recording was made for (Tiny Desk, Like a Version). The artist stays the real one, shown "Project:
Artist - Title". A project's recording and the studio song of that title are two rows:
`songs_for_entry(..., project)` is what keeps them apart in every matcher, so an entry's
`project` must reach it; duplicate search keys on the project too. A song with no project may
also be that recording not marked yet (a project read from a file name, "Męskie Granie Orkiestra
2019 - Sobie i Wam.mp3", made a duplicate on 2026-11-09), and nothing in its data tells which:
folder playlists ask (`LocalSongMatcher.without_project()`, a yes marks the song), never decide. Names are read from the
dictionary only, by whole spellings (`utils/common/project_names.py`): sanitize's `project_name`
step for what comes in, Manage database → "Projects" (`utils/ui/project_review.py`) ticks stored
songs not looked at yet (`project_checked` marker; changing the dictionary clears it, or a new
project would find nothing in checked songs). Details: `docs/data-model.md`.

## `covers.py`

`covers.py` — `songs.covered_artist_id` (migration 0020): the artist a song is a cover of, artists only;
`songs.covered_title` (migration 0021) is the original's title when it differs or there's no artist
("Bella Ciao", shown in the credit only without an artist; such a name read from a file isn't made an artist,
`mark_cover_of()`). The title loses the credit, shown "Artist - Title (Original cover)" (`cover_names.title_with_cover()`, also what
goes into files). A title's credit is read by `utils/common/cover_names.py`: sanitize's `cover_credit`
step for what comes in, Manage database → "Find covers" (`utils/ui/cover_review.py`, `find_covers()`,
`cover_checked` marker) for stored songs - a title saying only "cover" is asked about right there
(`name_cover()`, "-" = not a cover, marked checked; an unbracketed "cover" with more title words
after it, not "of" / "by", is a verb: "Cover My Face") - and Song actions → "Set covered artist" by hand.
`songs.cover_translated` (migration 0026, 1 = words of its own in another language: Mistmorn's
Ukrainian "Дарма" of "Never Meant"): ticked in one list after every way of marking a cover, and
Song actions → "Set translated cover" (`cover_review.tick_translated()`, which offers to forget the
newly marked songs' stored lyrics and remembered answers - often the original's text). Such a
cover is never asked nor matched as the original for lyrics; one that isn't takes its original's
stored language in Languages before any module, unattended too (`languages.original_language()`,
`covers.original_song()`; a version - `songs.version_of` - too, and its original's genres in Genres,
`genres.original_genres()`; 2026-12-16), and the language rules go by the original's year and the covered
artist (`words_basis()`; `words_artist()` names that artist, so the Serbian / Croatian / Bosnian
"origin isn't known" list says a cover waits for its covered artist's origin). Not in `MUSIC_SPEC` until the owner decides
([handoff](../handoffs/translated-covers-for-musicdatabaseapp.md)). No `ForeignKey`
in the model (the migration has one): a second one onto `artists` makes every `join(Artist)`
ambiguous. An artist only covered is kept (`is_unused()`); merges follow through
`reassign_additional_artist_links()`. Every matcher keeps covers apart (`song_kinds.songs_for_entry(...,
cover)`, `SongEntry.is_cover`, `song_kinds.is_cover()`): a cover entry - credit moved out or still in the
title - matches only covers, the rest try covers last ("Oktobar 1864 - Nadji me (Band Cover)", a song request,
was settled as the original until 2026-11-17). One exception, only in the request review's offers
(`named_artist_song()`): a credit naming the original's artist ("(Lady Gaga Cover)") also lets the performer's
song of that title through when it isn't marked as a cover yet - a credit naming nobody ("(Band Cover)") never.

## `versions.py`

`versions.py` — `songs.version_kind` / `version_label` / `version_of` (migration 0022,
[ADR-0007](../decisions/0007-song-versions.md)): a live / remix / acoustic... version stays a row of
its own, titled without the marker, shown "Title (Marker)" (`version_names.title_with_version()`, also
inside `title_with_cover()`, so in files too); `version_of` is the original when music.db has it, never
another version. A marker is read by `utils/common/version_names.py` (`read_version()`; "Radio Edit",
"Remastered", "Bonus track", "Studio Version", "(Squeaky) Clean" / "Censored" / "Explicit Version", "Director's Edit Version", "Album / Radio / Original (Club) Mix", a country's "UK Radio Edit" / "US Album Version" name a release, not a version - "Studio Mix" is a remix (another mix, 2026-12-20), "Studio Version" also leaves the title (sanitize) - a dash-set one, "-2021 Remastered-", leaves
every title, sanitize's `remaster_suffix` step, shared with `track_key()`; "slowed + reverb", "sped up",
"nightcore" are remixes, and a halfwidth "ﾉ" sets a marker off like a dash; unbracketed only a trailing
"remix by X" - "Nice Day remix by Chris Cox" - never "<title> <name> remix", which reads like a title): a new song gets it in `create_song_entry()`,
stored ones through Manage database → "Find versions" (`utils/ui/version_review.py`, `version_checked`
marker; checks.db's "versions" marks), Song actions → "Set version" by hand; its
pending questions carry the proposal and save it (`pending_review` saves `version`). `set_version()` takes a
given label out of the title (`without_version_label()`), whichever way it was set. The marker words
(`_KIND_WORDS`, normalize()d: "akustinė versija" is "akustine versija") cover the catalog's
languages, "outtake" / "rough mix" ("other", `OUTTAKE_WORDS`, before "sessions"; a lone "rough" only in a bracket),
not only Polish and English (Lithuanian #9250 stayed a plain song until 2026-12-03);
a new word is measured on the catalog first, and changing them makes Find versions ask again
about the songs passed over that read as a version now (`READING_RULES`). A contest's or a radio's take ("Eurovision Song
Contest 2011", "BBC Session") is live; of several dashed suffixes the shortest naming a version is
the marker, and one naming only the release ("- Radio Version") stops the reading. `song_kinds.songs_for_entry()` keeps versions and
originals apart for every matcher (a title still holding a marker counts as that version; an entry
with the marker run on, no bracket or dash - "Dancing Shoes KAMP! REMIX" - which `read_version()`
can't cut, still names the version whose `title_with_version()` normalizes to it, a year between them
left out, and then never the plain song it starts with: "... Like Mine 1976 Extended Meow Mix" got the
plain song pre-selected, 2026-12-18; the request review doubts a plain song such a tail names a version
of, `_names_another_version()`). The import's
`resolve_song()` then asks `import_existing_song` about an artist's only version(s) of a plain entry's
very title, or takes it unasked when the entry's own text names that kind (`version_twin()`,
`version_names.names_version_kind()`): a request answered with "The Musical Ghost" / "Die House" added a
duplicate of the remix #864 unasked (2026-12-11); the question's facts compare `title_with_version()`, so a
"same when normalized" rule never takes a remix for a plain title. An entry with `full_album` (a request
answered as one) matches full albums whatever its length (`songs_for_entry(..., full_album=)`). A plain
"version" marker (kind `other`) never narrows a match nor marks a new song: it is often part of the
title ("Toccata (Best Version Ever)" lost its candidates that way in a folder-playlist test),
unless the rest names a genre ("Disco Version", "wersja rock": `song_kinds.sure_version()`; a
song request "Heart Of Glass (Disco Version)" was settled as the plain song, 2026-11-13) or an
arrangement ("Harp Arrangement", "T. Stirnos aranžuotė": an album tracklist's track was taken for
the plain song, 2026-12-03);
`song_titles()` and `find_existing_song()` compare the marked title too; duplicates are keyed by it.
Albums and Years look a song up by artist and title, so a version gets its original's release:
for a kind in `constants.VERSIONS_NEEDING_OWN_RELEASE` (live, remix, edit; owner 2026-11-24;
acoustic, 2026-12-29) a
found album / year is saved unasked only when `version_names.lookup_fits_version()` holds (the
release's or matched recording's title reads as live, or the source's `release_kind` says so -
MusicBrainz's "Live" / "Remix" release group); else the album is passed over unasked (owner 2026-12-23), the year goes to
Years' review unticked and the timer never saves it. Every lookup writing `songs.album` /
`songs.year` for a song (`fill_missing_albums()`
incl. `_save_album_details()`, `fill_missing_years._collect()`) goes through that one check -
a new one must too; it holds a cover's found release too unless the source names the performer
as its artist (`matched_artist`; LiSA's EP for Sati Akura's "Gurenge" cover, 2026-12-18) ([discovery-modules note](discovery-modules.md) → "A live
version takes only a live release's album and year").
A version's YouTube search names its marker (`project_names.search_title()` = `title_with_version()`
plus a project) and `score_result()` takes only an upload naming that kind in its title or tags
(`version_names.video_names_version()`; "version" alone narrows nothing): Alabama Shakes' live
"Gimme All Your Love" got the studio "(Official Audio)", 2026-12-15. A video's title reads a
concert's full date after the song's name ("... Forty Kleparz 04.07.2021") as live -
`video_version()`, for video titles only, never `read_version()` - and the request review's link
cases warn both ways (`inbox_request_review._version_warning()`: a version the song isn't, or the
song's version the title doesn't name), offering such a video after the other.
`version_of` is looked up when a song is created and again at the import's end (`link_new_versions()`), for
the import's own songs: a remix may come before its original, or under a joined artist split only then. A
version stored earlier isn't linked when its original comes later (74 such in the catalog, 2026-12-25).
Merges move the versions (`move_versions()`), a deleted original is dropped from its versions
(`song_references`' flush listener).

A song whose title names no version although every library file of it does ("KALEO - Backbone (LIVE
at Breiðarmerkurjökull).mp3", filed as the studio song; 28 such songs on 2026-12-22, the ID3 tags having
lost the marker) is offered by Find versions in a second list, `find_file_versions()`: never ticked and
with no rule, so nothing unattended takes it - the row may be right and the file another recording. The
album and year of a row marked so may be the original's: check them. checks.db's "version_files" says
whose file names were read; a song is read again once "versions" isn't done with it ("again" in the
pending questions). A marker that is the title itself ("Linkin Park - Session") doesn't count.
Before marking one, compare the file with the row's own video (length, then sound). Of those 28, 22
were marked, five of them then merged with a version row requests had added ("Big in Japan" extended:
the row with the file is kept, marked first). When the row's video is another recording (Chromeo "Fancy
Footwork": the studio clip, the file a remix), the row stays as it is: the version gets a row of its own
and the file is pinned to it with `files_index.link_file_to_song()` (no menu or mdcli command does it),
or a playlist's song plays one recording from the file and another from YouTube. The file's name may
also be another song ("Heartless" held "Operator (DJ Koze Radio Edit)": wrong tags) or a "Live" that is
the released recording itself (Granula Grace "Хмари").

## `song_kinds.py`

`song_kinds.py` — `songs.kind` (migration 0014, `'full_album'` = a whole album in one recording),
written only by `set_song_kind()`; `songs_for_entry()` is the rule every song matcher applies so
a track never matches the full album of its name, and an entry said to be a full album
(`full_album=True`) only full albums (King Diamond's "Voodoo" was joined to its title track). Details: `docs/data-model.md`,
`docs/agent-notes/normalization-and-matching.md`. Filled by Fill missing data
→ "Genres" (`utils/ui/genre_review.py`: a version takes its original's genres first, unasked; then the `get_genre()` discovery kind through
`discoveries_manager.discover_genre()` - MusicBrainz first, song tags → album → artist, its song
and album genres saved; the artist level, and Wikipedia's infobox / iTunes' store genre /
Last.fm's tags (`LASTFM_API_KEY`) / Google's panel - `GENRE_NEVER_SURE`, asked only while nothing has answered - in one list, only
the artist level ticked; only names on MusicBrainz's genre list kept; misses per module in
`data/genre_lookup_misses.json`, so a new module asks every song once, an unticked answer counts
as that module's miss; a song every module missed is then offered the genres half its artist's
other songs share, `genres.artist_genre_proposal()` - from 2 such songs, never of a stand-in
artist like "Unknown Artist" (`PLACEHOLDER_TAG_ARTISTS`, `COMPILATION_ARTIST_NAMES`) -, own rule `genres_artist_songs`, off; before the never_sure list, the genres its album's other songs by the same artist share, `genres.album_genres()` keyed (album, artist) - a soundtrack's other artists don't count -, rule `genres_album_songs`, off), the editor, Song actions →
"Set genre", or a reviewed correction. Details: `docs/data-model.md`.

## `song_duplicates.py`

`song_duplicates.py` — duplicate songs of one artist (titles differing only in spelling, a
"feat." credit or a junk bracket like "(Visualiser)"; remix / cover / live brackets are songs of
their own) and `merge_songs()`, the one way to fold a duplicate: the kept row (most data) gets
the other's missing fields and extra artists, references follow via `record_song_merge()`.
"Resolve duplicated artists" folds spelling-only ones silently (`remove_duplicate_songs()`,
with `remove_duplicate_artists()`, the pair repeated only while a round still merged something;
artists whose names differ only in case, apostrophe, a look-alike letter or a word for "and" -
"&" / "+" / "and" / "i" / "y" / "et" / "und" / "oraz", `normalizer.SAME_AS_AND`, a whole word
only - are one: "The Ball & Chain" / "The Ball And Chain", 2026-11-25);
Manage database → Resolve duplicates → "Resolve duplicated songs"
(`utils/ui/song_duplicate_review.py`) asks in one checkbox list, version-looking pairs unticked,
then in a second one whether to credit the featured artists only a folded title named
(`missing_feat_artists()` → `credit_feat_artists()`, role `feat`, an existing artist reused).
The same list ends with `find_cross_artist_groups()`, unticked: one title under different
main artists who share another artist (feat. credits in the title count) or a YouTube /
Spotify link ("Hasiok x Maleńczuk" / "Yugopolis x Maleńczuk"); kept is the song naming every
artist, else the one on a real album over "Singles", else the most data; the dropped song's main
artist is not carried over, and is removed when left without songs. Never silently merged.
Deleting a song that is used in playlists, moods, the library index or Leina Radio's settled
requests (`song_references.song_uses()`, a playlist's track without an id counted by its video) first offers merging it into a song it may duplicate
(`merge_candidates()`; `utils/ui/song_delete_review.py`, every song-deleting menu path): a deletion
leaves the playlists' tracks without a song, which is how five wrongly read folder-playlist songs
got lost on 2026-10-17/18, and two duplicates a request added left Leina Radio's tracks of their
videos unrecognised on 2026-11-18. A song with settled requests is also offered "Delete it and
reject the request(s)": `merge_instead_of_deleting()` returns a `SongsToDelete` list, and every
caller runs `reject_requests_before_deleting()` after its yes and before `delete_db_entry()` (a
new song-deleting path must too).
The groups left unticked can be remembered on a yes (checks.db, [clean-up-steps.md](clean-up-steps.md)); a group is left out
while all its songs are marked.

## `song_references.py` - references to `songs.id`

`song_references.py` keeps every reference to
`songs.id` from another file valid: tag.db's tags, files.db's library files, lyrics.db's lyrics, and users' playlist
tracks, private tags and saved songs (a mood whose songs change gets a new revision too).
music.db logs each id that stops existing in `song_id_changes`. Deletions are logged by a
flush listener; merges must call `record_song_merge()` and bulk `query().delete()` must call
`record_song_deletions()`. Each referencing file replays the log past its own cursor in
`apply_song_id_changes()`. A deleted id is never handed to a new song (the same listener numbers
new songs). Rules and why: the module docstring and `docs/data-model.md`. Session-factory
listeners (this one, `albums.register_album_sync()`) are guarded by a `WeakSet` of registered
factories, not `event.contains()`: SQLAlchemy keys that by `id()`, so a new factory reusing a
collected one's address looked registered and never logged (flaky in tests, one factory each).
