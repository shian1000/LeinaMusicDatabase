"""
Application-wide constants and configuration values.

This module centralizes all magic numbers, hardcoded strings, and configuration
values used throughout the application. This makes them easier to maintain and
modify in one place.
"""
import re
from pathlib import Path

# The repository folder. Every state file below is resolved against it, never
# against the current directory, so the app, the systemd timer and tools/
# started from anywhere read the same settings (and the same database folder
# override).
PROJECT_ROOT = Path(__file__).resolve().parents[2]

# ==================== UI Constants ====================

# File browser and menu constants
RECENT_DIRS_FILE = PROJECT_ROOT / "recent_dirs.json"
MAX_RECENT_DIRS = 5

# Discovery module settings (enabled state + fetch order), persisted as JSON.
# Order here is only the seed used the first time the file is created — after
# that, the JSON file is the source of truth and this is ignored.
DISCOVERY_MODULES_CONFIG_FILE = PROJECT_ROOT / "discovery_modules_config.json"

# Same idea as DISCOVERY_MODULES_CONFIG_FILE, but for "Fill missing data ->
# Years": a separate config because only some modules implement
# get_release_year(), so the set of available modules (and a sensible order)
# differs from the album fetchers.
DISCOVERY_MODULES_YEAR_CONFIG_FILE = PROJECT_ROOT / "discovery_modules_config_years.json"
# The same for "Fill missing data -> Lyrics" (modules with get_lyrics())
DISCOVERY_MODULES_LYRICS_CONFIG_FILE = PROJECT_ROOT / "discovery_modules_config_lyrics.json"
DISCOVERY_MODULES_LANGUAGE_CONFIG_FILE = PROJECT_ROOT / "discovery_modules_config_language.json"
DISCOVERY_MODULES_GENRE_CONFIG_FILE = PROJECT_ROOT / "discovery_modules_config_genre.json"
DISCOVERY_MODULES_TRACKLIST_CONFIG_FILE = PROJECT_ROOT / "discovery_modules_config_tracklist.json"

# Optional override for Settings.database_dir (the folder holding music.db /
# tag.db), persisted as JSON. Read once at startup, so a change made through
# the Settings menu only takes effect after the app is restarted.
DATABASE_LOCATION_CONFIG_FILE = PROJECT_ROOT / "database_location_config.json"

# Per-module invocation/success counters for the Statistics menu, persisted
# as JSON and keyed by module id (filename stem) for the same reason as
# DISCOVERY_MODULES_CONFIG_FILE: stable across MODULE_NAME renames.
DISCOVERY_STATS_FILE = PROJECT_ROOT / "discovery_fetcher_stats.json"

# Same as DISCOVERY_STATS_FILE, but counters for "Fill missing data -> Years"
# lookups, kept separate so they don't conflate with the album fetchers'
# invocation/success rates in the Statistics menu.
DISCOVERY_STATS_YEAR_FILE = PROJECT_ROOT / "discovery_fetcher_stats_years.json"
DISCOVERY_STATS_LYRICS_FILE = PROJECT_ROOT / "discovery_fetcher_stats_lyrics.json"
DISCOVERY_STATS_LANGUAGE_FILE = PROJECT_ROOT / "discovery_fetcher_stats_language.json"
DISCOVERY_STATS_GENRE_FILE = PROJECT_ROOT / "discovery_fetcher_stats_genre.json"
DISCOVERY_STATS_TRACKLIST_FILE = PROJECT_ROOT / "discovery_fetcher_stats_tracklist.json"

# Cap on how many songs a single "Fetch database data" run (e.g. Fill missing
# albums) processes at once, persisted as JSON. Keeps a single run from
# churning through the whole database when only a quick batch is wanted.
FETCH_DATA_CONFIG_FILE = PROJECT_ROOT / "fetch_data_config.json"
DEFAULT_MAX_SONGS_PER_FETCH = 50

# Manage database -> "Run all clean-ups and lookups in order": its steps by
# key, in the order they run, with their labels (the functions are in
# manage_database's RUN_ALL_STEPS, same keys). Settings -> "Run all: steps"
# turns them off and on; only the ones turned off are saved, by key.
RUN_ALL_CONFIG_FILE = PROJECT_ROOT / "run_all_config.json"
RUN_ALL_STEP_LABELS = {
    "requests": "Resolve new requests",
    "clean_names": "Clean names",
    "split_artists": "Split joined artist names",
    "duplicated_artists": "Resolve duplicated artists",
    "swapped_songs": "Find songs with artist and title swapped",
    "spell_check": "Spell check existing data",
    "duplicated_songs": "Resolve duplicated songs",
    "full_albums": "Find full albums",
    "projects": "Projects: find songs to mark",
    "covers": "Find covers",
    "versions": "Find versions",
    "songless_artists": "Remove artists without songs",
    "showcase_artists": "Find artists to keep off Leina Radio's showcase",
    "albums": "Fill missing albums",
    "soundtracks": "Resolve soundtrack album names",
    "shared_albums": "Resolve albums with several artists",
    "incomplete_albums": "Fill incomplete albums",
    "years": "Fill missing years",
    "genres": "Fill missing genres",
    "lyrics": "Fill missing lyrics",
    "languages": "Fill missing languages",
    "latin_forms": "Fill in Latin forms of names in other alphabets",
}

# checks.db (utils/database/done_checks.py, next to music.db, never shared):
# which step is done with which song / artist / album, so it never looks at
# it again - "Run all", the menus and the automation alike. Keyed by the Run
# all steps' keys, plus the parts of a step that mark on their own. Renaming
# a song (title or artist), an artist or an album forgets its marks.
CHECKS_DB_FILENAME = "checks.db"
DONE_CHECK_SONG = "song"
DONE_CHECK_ARTIST = "artist"
DONE_CHECK_ALBUM = "album"
DONE_CHECK_LABELS = {
    **{key: label for key, label in RUN_ALL_STEP_LABELS.items() if key != "requests"},
    # Resolve duplicated artists' silent merge of songs spelt the same
    "spelling_duplicates": "Merge songs whose titles differ only in spelling",
    # Fill missing years' second part
    "stored_years": "Check stored years against the first release",
    # Fill missing languages' unattended first part: read, no sure language in them
    "lyrics_language": "Read songs' languages from their stored lyrics",
}

# "Create playlist from folder": a file whose title matches a song exactly but
# whose tag artist is only spelt like the song's ("Liiquid tension experiment",
# 0.98) is matched without asking when the artist similarity reaches this;
# below it, it's only suggested. Settings -> "Auto-accept similar artist
# names" (persisted as JSON); 1.0 turns it off.
FILE_MATCHING_CONFIG_FILE = PROJECT_ROOT / "file_matching_config.json"
DEFAULT_AUTO_ACCEPT_ARTIST_SIMILARITY = 0.9
MIN_AUTO_ACCEPT_ARTIST_SIMILARITY = 0.8

# Database sharing for the MusicDatabaseApp mobile client (see
# docs/runbooks/database.md -> "Sharing with the mobile app"). The phone
# downloads <folder URL>/music.db and <folder URL>/tag.db from this port over
# Tailscale; 8001 is already taken by the APK share. Changing the port or the
# file names breaks the app's contract - agree it with the app side first.
# The default only: a machine picks its own with SHARING_PORT (.env).
SHARING_HTTP_PORT = 8002
# The sharing server's own HTTPS certificate and key (sharing_server.py
# --tls-dir, made on its first start; SHARING_TLS). Under .secrets/: never committed.
SHARING_TLS_DIR = PROJECT_ROOT / ".secrets" / "sharing-tls"
SHARING_SERVICE_NAME = "musicdatabase-share"
# Delay after the user's systemd manager starts (= after login, without linger)
# before the sharing server is started.
SHARING_STARTUP_DELAY = "1min"
# Requests the phone sends to the sharing server (PUT /inbox/<name>.db, see
# sharing_server.py): one file at most PHONE_REQUEST_MAX_BYTES, and none taken
# while the unprocessed ones (Settings.phone_inbox_dir / "new") reach
# PHONE_INBOX_LIMIT_BYTES. Part of the app's contract, like the port.
PHONE_REQUEST_MAX_BYTES = 1024 * 1024
PHONE_INBOX_LIMIT_BYTES = 100 * 1024 * 1024
# Request file format this version understands (request.format)
PHONE_REQUEST_FORMAT = 1
# A request package (utils/database/request_packages.py): a .zip of Leina
# Radio's outbox files, sent by hand by someone who can't reach the sharing
# server. Caps against zip bombs, on top of PHONE_REQUEST_MAX_BYTES per file.
REQUEST_PACKAGE_MAX_FILES = 1000
REQUEST_PACKAGE_MAX_BYTES = 50 * 1024 * 1024
# The rented server that takes requests from people without a way to this one
# (utils/database/leina_server.py, ADR-0006): its address, our ssh key and its
# accepted one. Under .secrets/: never committed.
LEINA_SERVER_DIR = PROJECT_ROOT / ".secrets" / "leina-server"
LEINA_SERVER_TIMEOUT = 120
# Failing for this long is worth telling the owner
LEINA_SERVER_SILENT_HOURS = 24
# The public copy of music.db / tag.db published as a GitHub Release
# (utils/database/public_database.py; app ADR 0014). Phones download
# https://github.com/<GITHUB_DB_REPO>/releases/download/<tag>/<file>, so the
# tag and the asset names are the app's contract, like the sharing port.
PUBLIC_DB_RELEASE_TAG = "database"
PUBLIC_DB_RELEASE_NAME = "Public database"
PUBLIC_DB_VERSION_FILE = "version.json"
PUBLIC_DB_FORMAT = 1
# How many row ids the public copy's check names per column holding a path
PUBLIC_CHECK_ROWS_NAMED = 10
# The automatic publish switch and the last publish's time and result
PUBLIC_DB_STATE_FILE = PROJECT_ROOT / "data/public_database.json"
# The day main.py last ran its once-a-day tasks (utils/common/startup_settings.py)
STARTUP_STATE_FILE = PROJECT_ROOT / "data/startup_state.json"
# Where a fresh install without databases downloads the public catalog from
# (utils/database/first_run.py) when GITHUB_DB_REPO isn't set: this project's
# own release
PUBLIC_CATALOG_DEFAULT_REPO = "shian1000/LeinaMusicDatabase"
PUBLIC_CATALOG_TIMEOUT = 30
# Refuse a version.json announcing a bigger file - a sanity cap, the catalog is ~1 MiB
PUBLIC_CATALOG_MAX_BYTES = 512 * 1024 * 1024
GITHUB_API_URL = "https://api.github.com"
GITHUB_API_TIMEOUT = 20
GITHUB_UPLOAD_TIMEOUT = 120
# The automatic pass over new requests (utils/database/inbox_auto.py) and the
# rest of the automation, run by a systemd user timer (auto_resolve_requests.py)
# every INBOX_AUTO_TICK while the app isn't open. Each run does only what
# Settings -> "Automation"'s intervals make due, so changing one needs no new
# timer unit
INBOX_AUTO_SERVICE_NAME = "musicdatabase-inbox"
INBOX_AUTO_TICK = "5min"
INBOX_AUTO_STARTUP_DELAY = "5min"
# Settings -> "Automation" (utils/common/automation_settings.py): the
# intervals and the rules turned off; when each task last ran
AUTOMATION_CONFIG_FILE = PROJECT_ROOT / "automation_config.json"
AUTOMATION_STATE_FILE = PROJECT_ROOT / "data/automation_state.json"
# How often each automatic task runs, and how long a lookup step may take:
# key -> (label, the minutes shown after it; default, minimum), in minutes.
# Nothing runs more often than INBOX_AUTO_TICK
AUTOMATION_INTERVALS = {
    "requests": ("Check new requests from Leina Radio every", 15, 5),
    "leina_server": ("Fetch requests from the Leina server (once switched on in Settings -> Server) every", 15, 5),
    "clean_ups": ("Run the clean-ups (Run all steps without lookups) every", 15, 5),
    "lookups": ("Look up missing data on the internet (spell check, albums, years, genres, lyrics) every", 15, 5),
    # A step stops there, keeping what it found: a run of 106 songs a step
    # took 13-15 min, every 15 min, and the app waited for it each time
    "lookup_step": ("Stop each of those lookups (and save what it found) after", 3, 1),
    "github": ("Publish the public database on GitHub every", 24 * 60, 60),
}
# utils/database/app_lock.py: how often a waiting writer looks at the lock, how
# long mdcli waits for the automation or another writer, and how long the
# automation waits for such a writer - until nobody wants the databases for
# the quiet seconds, at most the longest - before it ends its run instead
LOCK_POLL_SECONDS = 0.2
MDCLI_LOCK_WAIT_SECONDS = 300
MAKE_WAY_QUIET_SECONDS = 5
MAKE_WAY_MAX_SECONDS = 180
# A run is due this long before its interval is up: the timer's own start
# times wander by up to a minute (AccuracySec)
AUTOMATION_SLACK_SECONDS = 120
# The rules the automation settles a case or a proposal by on its own; what no
# rule that is on settles waits for the owner. Key -> label, in the order of
# Settings -> "Automation". A step's rule takes what its checkbox list ticks at
# first (prompts.tick_items(rule=...)), its label says which those are
AUTOMATION_RULE_LABELS = {
    "dead_link_same_video": "Requests - dead link: replace it when Leina Radio's suggestion and our search "
                            "found the same video and it plays here",
    "found_link_same_video": "Requests - song without a link: save the one Leina Radio found when our search "
                             "found the same video and it plays here",
    "field_correction_permitted": "Requests - field correction: save it when its sender may save corrections "
                                  "without review and nothing about it conflicts",
    "recording_trims": "Requests - start and end of a recording, songs inside it: save what Leina Radio sent for "
                       "a YouTube video or library file a song of the database has",
    "clean_names_lookalike_letters": "Clean names: fix names mixing Latin and Cyrillic look-alike letters",
    "clean_names_producer_credit": "Clean names: take producer credits out of titles and albums",
    "clean_names_feat": "Clean names: move featured artists from titles to the songs' artists (not a name "
                        "that looks like several)",
    "split_artists": "Split joined artist names: a name with a feat. / x credit, or whose every part is an "
                     "artist already",
    "swapped_songs": "Artist and title swapped: fix a song when the other artist already has a song titled "
                     "like this one's artist",
    "duplicated_songs": "Resolve duplicated songs: merge an artist's songs whose titles differ only in a "
                        "\"feat.\" credit, spelling or a junk bracket - not ones looking like versions",
    "duplicated_songs_feat": "Resolve duplicated songs: credit on the kept song the featured artists only a "
                             "merged title named",
    "full_albums": "Find full albums: mark a song whose title says it's a whole album, and take those words "
                   "out of its title",
    "projects": "Projects: mark a song whose names settle the project and who plays it",
    "covers": "Find covers: mark a cover whose title names exactly an artist of the database",
    "versions": "Find versions: mark a version whose title names a clear kind (live, remix, acoustic...)",
    "songless_artists": "Remove artists without songs: delete one nothing uses (never the merges into a "
                        "look-alike)",
    "soundtracks": "Resolve soundtrack album names: bring one soundtrack spelt several ways to \"Title OST\"",
    "spell_check_artist": "Spell check: rename an artist as MusicBrainz spells it (never onto another "
                          "artist's name)",
    "spell_check_title": "Spell check: retitle a song as MusicBrainz spells it",
    "years_unsure": "Fill missing years: save a year only an unsure source gave (a YouTube video's date, a "
                    "year in the title, a project's release)",
    "genres_album_songs": "Fill missing genres: give a song no sure source knew the genres the other songs of "
                          "its album share (only those nearly all of them have)",
    "genres_artist_songs": "Fill missing genres: give a song nothing else knew the genres of its artist's other "
                           "songs in the database (only those nearly all of them share)",
    "genres_artist": "Fill missing genres: give a song its artist's genres when MusicBrainz has none for the "
                     "song or its album",
    "lyrics_same_title": "Fill missing lyrics: save lyrics found for a song of the same title whose length "
                         "doesn't confirm it",
    "lyrics_instrumental": "Fill missing lyrics: mark a song instrumental when a source says it has no words",
    "latin_forms": "Fill in Latin forms: save a suggestion whose transcription the name's alphabet, the "
                   "song's language or letters only one language has settle (not one going by the artist's "
                   "origin or guessed)",
    "album_tracks": "Fetch albums / Fill incomplete albums: add an album's tracks the database lacks and put "
                    "its songs at their places on it",
    "languages_unsure": "Fill missing languages: save a language read from the lyrics without certainty, "
                        "YouTube's audio language of the song's video, or the one the artist's other songs "
                        "nearly all have",
}
# Settings -> "Automation" -> "My rules": the owner's own rules, "if these
# facts hold, take it", one question each: key -> (what is asked, {fact:
# (label, kind)}). A question with a built-in rule has that rule's key; its
# facts come from prompts' facts=... or, for Leina Radio's requests, from
# inbox_auto.py. A fact that is None for an item (unknown) never holds
FACT_NUMBER, FACT_YES_NO, FACT_TEXT = "number", "yes/no", "text"
_SIMILARITY = " (0-1, 1 = the same)"
_SENDER_FACTS = {
    "logged_in": ("sent by a logged-in user", FACT_YES_NO),
    "sender_may_correct": ("its sender may save corrections (Users -> Permissions)", FACT_YES_NO),
    "reports": ("how many reports ask for it", FACT_NUMBER),
}
_LINK_FACTS = {
    "same_video": ("Leina Radio's suggestion and our search found the same video", FACT_YES_NO),
    "suggested_by_leina_radio": ("Leina Radio suggested a video", FACT_YES_NO),
    "our_search_found": ("our search found a video", FACT_YES_NO),
    "plays": ("the video plays here", FACT_YES_NO),
    "video_title_similarity": ("the video's title and the song's alike" + _SIMILARITY, FACT_NUMBER),
    "channel_is_artist": ("the video's channel names the song's artist", FACT_YES_NO),
    **_SENDER_FACTS,
}
AUTOMATION_QUESTIONS = {
    "dead_link_same_video": ("Requests: a dead YouTube link to replace", _LINK_FACTS),
    "found_link_same_video": ("Requests: a link Leina Radio found for a song without one", _LINK_FACTS),
    "field_correction_permitted": ("Requests: a field correction", {
        "field": ("which field (title, year, artist, album, ...)", FACT_TEXT),
        "similarity": ("the old and new value alike" + _SIMILARITY, FACT_NUMBER),
        "changed_since": ("the database's value changed since Leina Radio's copy", FACT_YES_NO),
        "other_values_asked": ("other reports asked for other values", FACT_YES_NO),
        "title_changed": ("the song has another title now", FACT_YES_NO),
        "new_artist": ("a new artist would be made", FACT_YES_NO),
        "old_artist_left_empty": ("the old artist would be left without songs", FACT_YES_NO),
        "looks_like_spelling_fix": ("a new artist name looks like a spelling fix of the old", FACT_YES_NO),
        "whole_album_could_be_renamed": ("the song's whole album could be renamed instead", FACT_YES_NO),
        "latin_form_to_check": ("the name has a Latin form that may need changing too", FACT_YES_NO),
        "video_plays": ("a YouTube link set plays here", FACT_YES_NO),
        **_SENDER_FACTS}),
    "song_request": ("Requests: a song Leina Radio asked to add", {
        "musicbrainz_found": ("MusicBrainz knows a recording for it", FACT_YES_NO),
        "musicbrainz_title_similarity": ("its title and MusicBrainz's alike" + _SIMILARITY, FACT_NUMBER),
        "musicbrainz_artist_similarity": ("its artist and MusicBrainz's alike" + _SIMILARITY, FACT_NUMBER),
        "musicbrainz_score": ("MusicBrainz's own score of the match (0-100)", FACT_NUMBER),
        "artist_known": ("its artist is in the database (by that name)", FACT_YES_NO),
        "closest_song_score": ("how alike the closest song of the database is" + _SIMILARITY, FACT_NUMBER),
        "closest_song_of_artist_score": ("how alike the closest song of its own artist is" + _SIMILARITY,
                                         FACT_NUMBER),
        # The automatic pass leaves such a request for review unless the rule
        # taking it names this fact (inbox_auto._add_requested_songs())
        "same_title_other_artist": ("another artist of the database has a song of this very title (\"Кино - "
                                    "Группа крови\" for \"Виктор Цой - Группа Крови\")", FACT_YES_NO),
        # These three too: each held one of the requests of 2026-12-09
        "artist_is_channel": ("its artist is only its video's channel name (\"Bat Orkhon\"; not a \" - Topic\" / "
                              "VEVO channel nor an artist music.db or MusicBrainz knows)", FACT_YES_NO),
        "title_looks_raw": ("its title still reads as a video's (\"Lyrics\", \"Nina Simone-I Loves You Porgy\", "
                            "\"Top of the Pops 1965\")", FACT_YES_NO),
        "artist_looks_joined": ("its artist would be a new one the split review proposes splitting (\"Gloria "
                                "Estefan, Miami Sound Machine\"; not \"Hall & Oates\")", FACT_YES_NO),
        "has_youtube_video": ("Leina Radio named its YouTube video", FACT_YES_NO),
        "video_minutes": ("how long its video is, in minutes (a mix or a full album: 20 and more)", FACT_NUMBER),
        "names_from": ("where the names come from (the request, or read from a video's title...)", FACT_TEXT),
        "requests": ("how many reports ask for it", FACT_NUMBER),
        "users": ("how many logged-in users asked for it", FACT_NUMBER),
        "logged_in": ("asked by a logged-in user", FACT_YES_NO),
        "sender_may_add_songs": ("its sender may have songs added (Users -> Permissions)", FACT_YES_NO)}),
    "import_existing_song": ("Import: use the similar song the database has instead of adding one", {
        "title_similarity": ("the titles alike" + _SIMILARITY, FACT_NUMBER),
        "same_when_normalized": ("only case, accents or punctuation differ", FACT_YES_NO),
        "same_artist": ("the same artist", FACT_YES_NO),
        "maybe_another_recording": ("of the very title, but its length or video says another recording",
                                    FACT_YES_NO)}),
    "import_existing_artist": ("Import: use the similar artist the database has instead of a new one", {
        "name_similarity": ("the names alike" + _SIMILARITY, FACT_NUMBER),
        "same_when_normalized": ("only case, accents or punctuation differ", FACT_YES_NO)}),
    "clean_names_lookalike_letters": ("Clean names: a name mixing Latin and Cyrillic look-alike letters", {
        "field": ("which name (title / artist / album)", FACT_TEXT),
        "songs": ("how many songs have it", FACT_NUMBER),
        "similarity": ("old and new name alike" + _SIMILARITY, FACT_NUMBER)}),
    "clean_names_producer_credit": ("Clean names: a producer credit in a title or album", {
        "field": ("which name (title / album)", FACT_TEXT),
        "songs": ("how many songs have it", FACT_NUMBER),
        "similarity": ("old and new name alike" + _SIMILARITY, FACT_NUMBER)}),
    "clean_names_feat": ("Clean names: featured artists in a title", {
        "names": ("how many featured artists", FACT_NUMBER),
        "all_known": ("every one is an artist of the database already", FACT_YES_NO),
        "suspicious": ("a name looks like more than one", FACT_YES_NO)}),
    "split_artists": ("Split joined artist names: a name that looks like several artists", {
        "confident": ('joined by "feat." / " x "', FACT_YES_NO),
        "parts": ("how many artists it splits into", FACT_NUMBER),
        "all_parts_exist": ("every part is an artist already", FACT_YES_NO),
        "songs": ("how many songs the artist has", FACT_NUMBER)}),
    "swapped_songs": ("Artist and title swapped", {
        "both_ways": ("the other artist already has a song titled like this one's artist", FACT_YES_NO)}),
    "duplicated_songs": ("Resolve duplicated songs: songs that look like one song", {
        "songs": ("how many songs in the group", FACT_NUMBER),
        "title_similarity": ("the titles alike (the least alike pair)" + _SIMILARITY, FACT_NUMBER),
        "looks_like_versions": ("the titles name different versions (remix, live...)", FACT_YES_NO),
        "cross_artist": ("credited to different main artists", FACT_YES_NO)}),
    "duplicated_songs_feat": ("Resolve duplicated songs: a featured artist only a merged title named", {
        "name": ("the artist's name", FACT_TEXT)}),
    "full_albums": ("Find full albums: a song that may be a whole album", {
        "title_says_so": ("its title says it's a full album", FACT_YES_NO),
        "minutes": ("its length in minutes (file or video)", FACT_NUMBER)}),
    "projects": ("Projects: a song naming a project", {
        "guessed": ("who plays it is only a guess", FACT_YES_NO),
        "artist_unknown": ("the names don't say who plays it", FACT_YES_NO),
        "whole": ("a whole set, not one song", FACT_YES_NO)}),
    "covers": ("Find covers: a song whose title says it's a cover", {
        "certain": ("the title names exactly an artist of the database", FACT_YES_NO),
        "covered_artist_exists": ("the covered artist is in the database", FACT_YES_NO),
        "performer_differs": ('the title names who plays it ("cover by X")', FACT_YES_NO)}),
    "versions": ("Find versions: a song whose title says it's a version", {
        "certain": ("the marker names a clear kind", FACT_YES_NO),
        "kind": ("the kind (live, remix, acoustic, ...)", FACT_TEXT),
        "has_original": ("the original is in the database", FACT_YES_NO)}),
    "songless_artists": ("Remove artists without songs", {
        "merge": ("merged into a look-alike artist (not deleted)", FACT_YES_NO),
        "look_alike": ("it looks like an artist with songs (deleted: as a misspelling)", FACT_YES_NO),
        "name_similarity": ("its name and the look-alike's alike" + _SIMILARITY, FACT_NUMBER),
        "empty_albums": ("how many empty albums it has", FACT_NUMBER)}),
    "soundtracks": ("Resolve soundtrack album names", {
        "spellings": ("how many spellings of the album", FACT_NUMBER),
        "songs": ("how many songs", FACT_NUMBER)}),
    "spell_check_artist": ("Spell check: an artist name MusicBrainz spells otherwise", {
        "similarity": ("old and new name alike" + _SIMILARITY, FACT_NUMBER),
        "same_when_normalized": ("only case, accents or punctuation differ", FACT_YES_NO),
        "numbers_differ": ("the numbers in them differ (\"Part 1\" / \"Part 2\", \"Phase I\" / \"Phase II\")",
                           FACT_YES_NO)}),
    "spell_check_title": ("Spell check: a title MusicBrainz spells otherwise", {
        "similarity": ("old and new title alike" + _SIMILARITY, FACT_NUMBER),
        "same_when_normalized": ("only case, accents or punctuation differ", FACT_YES_NO),
        "numbers_differ": ("the numbers in them differ (\"Part 1\" / \"Part 2\", \"Phase I\" / \"Phase II\")",
                           FACT_YES_NO)}),
    "album_tracks": ("Fetch albums / Fill incomplete albums: a track to add or a song to put on its album", {
        "new_song": ("the track is a new song (no = a song of the database)", FACT_YES_NO),
        "album_songs": ("how many songs of the album the database has on it", FACT_NUMBER),
        "total_tracks": ("how many tracks the album has", FACT_NUMBER),
        "may_be_compilation": ("the album's title reads like a compilation's and the database has one song of it "
                               "at most (waits for you unless a rule names this)", FACT_YES_NO)}),
    "years_unsure": ("Fill missing years: a year only an unsure source gave", {
        "year": ("the year", FACT_NUMBER),
        "from_title": ("read from the title", FACT_YES_NO),
        "from_youtube": ("a YouTube video's date", FACT_YES_NO),
        "songs": ("how many songs get it", FACT_NUMBER),
        "project": ("a project's recording (the year of a release of the project)", FACT_YES_NO)}),
    "stored_years": ("Fill missing years: a stored year later than MusicBrainz's first release of the song", {
        "stored_year": ("the stored year (an album's latest)", FACT_NUMBER),
        "first_year": ("MusicBrainz's first release", FACT_NUMBER),
        "years_later": ("how many years later the stored one is", FACT_NUMBER),
        "songs": ("how many songs get it", FACT_NUMBER),
        "album": ("an album's songs (not a single)", FACT_YES_NO)}),
    "genres_album_songs": ("Fill missing genres: the genres of the other songs of the song's album", {
        "genres": ("the genres", FACT_TEXT),
        "album_songs": ("how many of the album's other songs have a genre", FACT_NUMBER),
        "share": ("the share of them with the main one (0-1)", FACT_NUMBER)}),
    "genres_artist_songs": ("Fill missing genres: the genres of the artist's other songs in the database", {
        "genres": ("the genres", FACT_TEXT),
        "artist_songs": ("how many of the artist's songs have a genre", FACT_NUMBER),
        "share": ("the share of them with the main one (0-1)", FACT_NUMBER)}),
    "genres_artist": ("Fill missing genres: genres no sure source gave (the artist's, or Wikipedia's, "
                      "iTunes' or Google's)", {
        "genres": ("the genres", FACT_TEXT),
        "genre_count": ("how many genres", FACT_NUMBER),
        "module": ("the module that found them (music_brainz_fetcher, wikipedia_fetcher, itunes_fetcher, "
                   "google_search_fetcher)", FACT_TEXT),
        "level": ("what they're the genres of (song / album / artist)", FACT_TEXT),
        "artist_level": ("the artist's genres", FACT_YES_NO),
        "artist_songs": ("how many of the artist's other songs have a genre", FACT_NUMBER),
        "artist_share": ("the share of them with the found main genre (0-1)", FACT_NUMBER),
        "artist_has_genre": ("one of the genres is among the artist's other songs' genres", FACT_YES_NO)}),
    "lyrics_same_title": ("Fill missing lyrics: lyrics found for a song only resembling ours", {
        "title_similarity": ("the titles alike" + _SIMILARITY, FACT_NUMBER),
        "artist_similarity": ("the artists alike" + _SIMILARITY, FACT_NUMBER),
        "same_title": ("the same title", FACT_YES_NO),
        "same_title_but_version": ("the same title but for a version marker (\"Song (Live)\")", FACT_YES_NO),
        "other_script": ("the text is in a script the song's language isn't written in", FACT_YES_NO),
        "length_difference_s": ("the recordings' lengths differ by (seconds)", FACT_NUMBER)}),
    "lyrics_instrumental": ("Fill missing lyrics: a song nothing had words for", {
        "source_says_instrumental": ("a source says it has no words", FACT_YES_NO),
        "title_interlude": ("the title says intro / outro / interlude / skit / instrumental", FACT_YES_NO),
        "genres": ("the song's genres (jazz, ambient, downtempo...)", FACT_TEXT),
        "album_instrumental_share": ("the share of its album's songs with a known language that are "
                                     "instrumental (0-1)", FACT_NUMBER),
        "album_songs": ("how many of its album's songs have a known language", FACT_NUMBER)}),
    "latin_forms": ("Fill in Latin forms: a suggested Latin form of a name in another alphabet", {
        "kind": ("whose name (artist / album / song)", FACT_TEXT),
        "system": ("the transcription (Russian, Ukrainian, Belarusian Lacinka, Bulgarian, Japanese (Hepburn), "
                    "Chinese (pinyin), Greek, ...)", FACT_TEXT),
        "settled_by": ("what chose it (alphabet, language = the song's, letters, artist_letters = the "
                       "artist's other names', origin = the artist's, guess)",
                       FACT_TEXT)}),
    "languages_unsure": ("Fill missing languages: a language no source is sure of", {
        "language": ("the language", FACT_TEXT),
        "from_lyrics": ("read from the stored lyrics", FACT_YES_NO),
        "confidence": ("how sure the reading of the lyrics is (0-1)", FACT_NUMBER),
        "artist_share": ("the share of the artist's songs with a language that have this one (0-1)",
                         FACT_NUMBER),
        "artist_songs": ("how many of the artist's songs have a language", FACT_NUMBER),
        "module": ("the module that found it (stored_lyrics_fetcher, youtube_language_fetcher; "
                   "unknown = the artist's other songs)", FACT_TEXT)}),
}
# The comparisons a condition may make, by the fact's kind
FACT_OPERATORS = {
    FACT_NUMBER: (">=", "<=", "=", "!="),
    FACT_YES_NO: ("is",),
    FACT_TEXT: ("is", "is not", "contains", "doesn't contain"),
}
# On until the owner turns them off: what the request pass always did. Every
# other rule starts off - turning one on is the owner's trust in it
# Settings -> "Automation" -> "Steps": the Run all steps the timer may run
# that start turned off - Languages until the owner has reviewed its rules
# (2026-11-19), Fill incomplete albums because it adds songs (2026-12-02).
# Any other one starts as it is in Settings -> "Run all: steps".
AUTOMATION_STEPS_OFF_BY_DEFAULT = frozenset({"languages", "incomplete_albums"})
# Settings -> "Automation" -> "Show each run in a terminal window": how long
# the window stays open after the run (Enter closes it sooner)
AUTOMATION_TERMINAL_LINGER_S = 30
AUTOMATION_RULES_ON_BY_DEFAULT = frozenset({"dead_link_same_video", "found_link_same_video",
                                            "field_correction_permitted", "recording_trims",
                                            "latin_forms"})  # owner, 2026-11-22
# The automation's proposals nobody answered, once kept here for 14 days; now
# pending questions in checks.db (done_checks.ask_later()). Only read once,
# when a new checks.db takes the old lists in (done_checks.import_old_marks())
AUTOMATION_MISSES_FILE = PROJECT_ROOT / "data/automation_misses.json"
# Every answer the owner gives in a checkbox list, a yes/no question or the
# request review, one JSON line each (utils/common/decision_log.py) - the
# material for new rules
DECISION_LOG_FILE = PROJECT_ROOT / "data/decision_log.jsonl"
# The review reuses the automatic pass's YouTube check while it's this fresh
INBOX_CHECK_MAX_AGE_HOURS = 24
# Why a video is in music.db's bad_youtube_videos (migration 0010). The codes
# are read by the phone client (it only shows them), so keep them stable; a
# new one needs no app change. Labels are what this app shows.
BAD_VIDEO_REMOVED = "removed"  # gone per the YouTube Data API
BAD_VIDEO_UNPLAYABLE = "unplayable"  # yt-dlp says it doesn't play here
BAD_VIDEO_REPLACED_DEAD_LINK = "replaced_dead_link"  # reported dead, replaced or set to "N/A"
BAD_VIDEO_WRONG_FOR_SONG = "wrong_for_song"  # the owner turned it down for the song
BAD_VIDEO_NO_VIDEO_FOR_SONG = "no_video_for_song"  # the owner chose "N/A" while it was suggested
BAD_VIDEO_REASONS = {
    BAD_VIDEO_REMOVED: "removed from YouTube (Data API)",
    BAD_VIDEO_UNPLAYABLE: "doesn't play here (yt-dlp)",
    BAD_VIDEO_REPLACED_DEAD_LINK: "reported dead by Leina Radio, replaced",
    BAD_VIDEO_WRONG_FOR_SONG: "turned down for this song by the owner",
    BAD_VIDEO_NO_VIDEO_FOR_SONG: 'the owner chose "N/A" (no video) for this song',
}

# What put a video in music.db's additional_youtube_videos (migration 0018).
# Published with it; the phone client only needs the video and song.
ADDITIONAL_VIDEO_FOLDER_PLAYLIST = "folder_playlist"  # paired with a file of a song that had a link
ADDITIONAL_VIDEO_SONG_MERGE = "song_merge"  # the link of a song merged into this one
ADDITIONAL_VIDEO_INBOX_REVIEW = "inbox_review"  # found correct too when reviewing a request's link
ADDITIONAL_VIDEO_MANUAL = "manual"  # set by the owner (a wrongly named upload of the song)
ADDITIONAL_VIDEO_IMPORT = "import"  # an import's / a song request's video of a song that had another link
ADDITIONAL_VIDEO_SOURCES = {
    ADDITIONAL_VIDEO_FOLDER_PLAYLIST: "paired with a file in a playlist compared with YouTube",
    ADDITIONAL_VIDEO_SONG_MERGE: "the link of a duplicate merged into this song",
    ADDITIONAL_VIDEO_INBOX_REVIEW: "marked correct along with another link in Resolve new requests",
    ADDITIONAL_VIDEO_MANUAL: "set by hand",
    ADDITIONAL_VIDEO_IMPORT: "an import or a Leina Radio song request found it for this song",
}

# `Song.youtube_video_id` value meaning "confirmed: this song has no video on
# YouTube at all" — distinct from the field being empty/unset (never checked)
# and from a real video_id (found, possibly stale), as opposed to the
# "excluded from search results" escape hatch (see
# docs/agent-notes/youtube-search-matching.md), where a real video_id does
# exist and is stored instead. Set by hand (the song's YouTube link) and by
# the inbox's NO_VIDEO decision (inbox_requests / inbox_found_links). Respected by create_yt_playlist()
# (leaves the song out, never overwrites it), youtube_fetcher, the yt-dlp
# lookups in manage_youtube_playlists.py, and Leina Radio, which doesn't search for such a song.
NO_VIDEO_SENTINEL = "N/A"

# Daily "is yt-dlp current?" check (utils/youtube/ytdlp_update.py)
YTDLP_PYPI_URL = "https://pypi.org/pypi/yt-dlp/json"
YTDLP_UPDATE_CHECK_TIMEOUT = 10
# pip installing it, offered at startup: a stalled download mustn't keep the app from opening
YTDLP_INSTALL_TIMEOUT = 300
# One "ytsearch" with --dump-json reads every hit in full (YouTube's JS
# challenge, ~3.5 s each): 8 hits took 28.6 s on 2026-12-08, and the old 30 s
# cut "Amy Macdonald - This Is the Life" off as if it had found nothing
YTDLP_SEARCH_TIMEOUT = 90

# Requested songs' videos checked at once before an import (VideoCheck.ask_all()), and
# after how many unanswered ones (YouTube blocking) the rest are asked one by one
VIDEO_CHECK_WORKERS = 3
VIDEO_CHECK_MAX_UNKNOWN = 3
# Country (ISO 3166-1 alpha-2) the database's YouTube links have to play in -
# a video region-blocked here counts as not playing (videos_exist_via_api())
YOUTUBE_REGION = "PL"
# Language yt-dlp asks YouTube in when it reads a playlist page (--flat-playlist).
# yt-dlp's default, English, gets the uploader's English translation of a title
# ("Ivan NAVI - Такі Молоді" -> "So Young"); a language uploaders practically never
# translate into gives the original title, and Zulu still writes numbers the English
# way, so view counts keep parsing. Full video reads already return the original.
YTDLP_PLAYLIST_LANG = "zu"

DEFAULT_DISCOVERY_MODULE_ORDER = [
    "music_brainz_fetcher",
    "spotify_api_fetcher",
    "spotify_fetcher",
    "youtube_fetcher",
    "wikipedia_fetcher",
    "google_search_fetcher",
    "itunes_fetcher",
    "genius_api_fetcher",
    "genius_fetcher",
]

# Modules that need a key from .env: off until the user switches them on,
# both in a new config and when one is added to an existing config.
DISCOVERY_MODULES_NEEDING_API_KEY = frozenset({"spotify_api_fetcher", "genius_api_fetcher", "lastfm_fetcher"})

# Seed order for the subset of modules that implement get_release_year().
# Like DEFAULT_DISCOVERY_MODULE_ORDER, only used the first time the config
# file is created; reconcile_discovery_config(..., YEARS) auto-adds any other
# module that later gains a get_release_year() of its own.
DEFAULT_DISCOVERY_MODULE_YEAR_ORDER = [
    "music_brainz_fetcher",
    "google_search_fetcher",
    "spotify_api_fetcher",
    "spotify_fetcher",
    # Last on purpose: its upload-date years need the user's review.
    "youtube_fetcher",
]

# The same for the modules with get_lyrics(): the library's own files first
# (no network)
DEFAULT_DISCOVERY_MODULE_LYRICS_ORDER = [
    "library_tags_fetcher",
    "lrclib_fetcher",
    "genius_lyrics_fetcher",
    "musixmatch_fetcher",
    "lyricstranslate_fetcher",
    "tekstowo_fetcher",
    "fajnanuta_fetcher",
    "cuspajz_fetcher",
    "tekstovi_pjesama_fetcher",
]

# The same for the modules with get_language(): the stored lyrics first (no network),
# then the sites saying it outright
DEFAULT_DISCOVERY_MODULE_LANGUAGE_ORDER = [
    "stored_lyrics_fetcher",
    "musixmatch_fetcher",
    "music_brainz_fetcher",
    # Last on purpose: YouTube's audio language is never sure (the owner reviews it)
    "youtube_language_fetcher",
]

# The same for the modules with get_genre(): MusicBrainz first (its song and
# album genres are saved unasked), then the sources only reviewed (never_sure)
DEFAULT_DISCOVERY_MODULE_GENRE_ORDER = [
    "music_brainz_fetcher",
    "wikipedia_fetcher",
    "itunes_fetcher",
    # Listeners' tags; needs LASTFM_API_KEY, so off by default
    "lastfm_fetcher",
    # Last on purpose: a browser, slow, and Google's CAPTCHA
    "google_search_fetcher",
]

# The same for the modules with get_album_tracks() (an album's whole
# tracklist: Manage database -> "Fetch albums" / "Fill incomplete albums")
DEFAULT_DISCOVERY_MODULE_TRACKLIST_ORDER = [
    "music_brainz_fetcher",
    "itunes_fetcher",
]
# The tracklist module whose titles are spell check's own source: a song
# added from its tracklist is marked spell checked
SPELL_CHECKED_TRACKLIST_MODULE = "music_brainz_fetcher"

# A fetched release year outside this range is treated as implausible (e.g. a
# scraper accidentally reading a copyright notice or an unrelated date) and
# discarded rather than written to the database.
MIN_PLAUSIBLE_RELEASE_YEAR = 1900

# How many (random) song titles "Fill missing data -> Years" shows next to an
# album it asks the user to fill in manually, as a hint which album it is.
MANUAL_YEAR_SAMPLE_SONGS = 3

# Whole-word, case-insensitive markers that flag an artist name as really being
# a soundtrack ("Tekken 5 OST"). When every album fetcher comes up empty for
# such an artist, discover_album_name() falls back to using the artist name
# itself as the album.
SOUNDTRACK_ARTIST_MARKERS = [
    "ost",
    "o.s.t.",
    "o.s.t",
    "soundtrack",
    "soundtracks",
]
# A soundtrack's album is stored as "<film or game> OST"
SOUNDTRACK_ALBUM_SUFFIX = "OST"
# Endings of an artist name that may mean a soundtrack ("Chrono Cross Music")
# but also end real names, so such an album is only offered; longest first
SOUNDTRACK_WEAK_ARTIST_ENDINGS = ("video game music", "game music", "bgm", "music")

# Whole-word, case-insensitive markers that flag a song as a standalone release
# (a cover, an unplugged version) when found in its title or artist name
# ("serial heartbreaker - fletcher loop cover"). When every album fetcher comes
# up empty for such a song, discover_album_name() files it under SINGLES_ALBUM.
SINGLES_MARKER = [
    "cover",
    "covers",
    "covered",
    "unplugged",
]

# Sentinel album value meaning "no real parent album". Fetchers return it for
# single-only releases, and "Fill missing data -> Years" looks these songs up
# one by one by title instead of grouping them like an album.
SINGLES_ALBUM = "Singles"

# Between a song's other titles in songs.other_titles (utils/database/other_titles.py):
# not a comma, which a title or a line of lyrics may hold
OTHER_TITLES_SEPARATOR = ";"

# Artist names of a compilation's songs, after normalize(): their real artist
# may stand in the title ("Lao Che / Życie jest jak tramwaj")
COMPILATION_ARTIST_NAMES = ("various", "various artists", "va")
# Between the artists and the title in "Yugopolis & Malenczuk / Gdzie sa przyjaciele moi?"
TITLE_ARTISTS_SEPARATOR = " / "

# File browser menu options
FILE_BROWSER_SELECT_OPTION = "[SELECT THIS DIRECTORY]"
FILE_BROWSER_BACK_OPTION = "<= [Go Back]"

# Menu labels and defaults
DEFAULT_MENU_PICK_QUESTION = "Pick one"
DEFAULT_MENU_BACK_LABEL = "Back"
DEFAULT_FILE_BROWSER_QUESTION = "Pick a destination."
FILE_BROWSER_EXIT_OPTION = "Exit file manager"

# Similarity thresholds
FILE_SIMILARITY_THRESHOLD = 90  # Percentage (0-100): rapidfuzz, file_management.fuzzy_match()
SPELLING_CHECK_THRESHOLD = 0.7  # Decimal (0-1)
# Spell check of the stored data (Manage database -> "Spell check"): a
# correction changing the letters of a name (not only adding accents or
# punctuation) is proposed only when the names, normalized, are at least this
# alike and have as many words - "Voras" -> "Horas" (0.8) was proposed, as
# were 40 other wrong ones of one run (2026-12-02; text_utils.spelling_change_worth_asking())
SPELL_CHECK_PROPOSAL_MIN_SIMILARITY = 0.85
# ... and never one turning a word of these lists (one word a line; a missing
# file is skipped) into a word that isn't in them: "Starvation" -> "Starvartion"
# (2026-12-03). The system's English list (Ubuntu's wamerican package)
SPELL_CHECK_WORD_LISTS = ("/usr/share/dict/words",)
# Two artist rows offered for merging as one spelt differently ("Man I Trust" /
# "Men I Trust" 0.91) - stricter than the lookup threshold, since a merge
# moves every song: "Persona 5 OST" / "Persona 5 Strikers OST" is 0.74
SAME_ARTIST_SIMILARITY_THRESHOLD = 0.85

# ==================== Database Constants ====================

# additional_song_artists.role - the song's own songs.artist_id is always the
# primary artist; extra rows are either co-headliners ("A x B") or guests
# ("A feat. B").
ADDITIONAL_ARTIST_ROLE_MAIN = "main"
ADDITIONAL_ARTIST_ROLE_FEAT = "feat"
ADDITIONAL_ARTIST_ROLES = (ADDITIONAL_ARTIST_ROLE_MAIN, ADDITIONAL_ARTIST_ROLE_FEAT)
# How song_artist_label() joins a multi-artist song back into one string
MULTI_ARTIST_MAIN_SEPARATOR = " x "
MULTI_ARTIST_FEAT_SEPARATOR = " feat. "

# albums.type (migration 0005). NULL = not known. ALBUM_TYPE_SINGLE is only
# ever given to the one-song album of a song filed under SINGLES_ALBUM.
ALBUM_TYPE_ALBUM = "album"
ALBUM_TYPE_EP = "ep"
ALBUM_TYPE_SINGLE = "single"
ALBUM_TYPE_COMPILATION = "compilation"
ALBUM_TYPE_SOUNDTRACK = "soundtrack"
ALBUM_TYPES = (ALBUM_TYPE_ALBUM, ALBUM_TYPE_EP, ALBUM_TYPE_SINGLE, ALBUM_TYPE_COMPILATION, ALBUM_TYPE_SOUNDTRACK)
# The types an album lookup may set on an album row that has none
# (DiscoveryResult.album_type). Not single: a lookup's single is a release
# titled after the song, stored as an ordinary album, while ALBUM_TYPE_SINGLE
# rows are the one-song albums of "Singles" songs, which title matching skips.
# Not compilation: the fetchers turn those down.
DISCOVERY_ALBUM_TYPES = (ALBUM_TYPE_ALBUM, ALBUM_TYPE_EP, ALBUM_TYPE_SOUNDTRACK)
# A tracklist lookup may also say the album is a compilation: Fill incomplete
# albums then leaves it (album_tracks.update_album_row())
TRACKLIST_ALBUM_TYPES = DISCOVERY_ALBUM_TYPES + (ALBUM_TYPE_COMPILATION,)
# MusicBrainz's special-purpose track titles: a CD's data track, a silent
# track, one with no known name - never a song to add ("[data track]", track 1
# of Closterkeller's "Cyan", was added by Fill incomplete albums, 2026-12-18)
TRACKLIST_SPECIAL_TITLES = frozenset({"[data track]", "[silence]", "[untitled]", "[unknown]"})
# albums' ids of a release on another site (migration 0005), filled by the
# album lookups (DiscoveryResult.album_ids) and kept by merges
ALBUM_EXTERNAL_ID_COLUMNS = ("musicbrainz_release_group_id", "itunes_collection_id", "deezer_album_id",
                             "spotify_album_id")

# songs.kind (migration 0014). NULL = an ordinary song. SONG_KIND_FULL_ALBUM =
# the row is a whole album played through (one video / one mp3 of the album);
# Leina Radio labels it and leaves it out of its song radio.
SONG_KIND_FULL_ALBUM = "full_album"
SONG_KINDS = (SONG_KIND_FULL_ALBUM,)
SONG_KIND_LABELS = {None: "song", SONG_KIND_FULL_ALBUM: "full album"}
# songs.version_kind (migration 0022, utils/database/versions.py): what kind of version a
# song row is, NULL = not a version. The values are part of the phone contract
# (docs/handoffs/song-versions-for-musicdatabaseapp.md); the label is shown when the
# song has no version_label of its own: "Dziwny jest ten świat (Live)".
VERSION_LIVE = "live"
VERSION_REMIX = "remix"
VERSION_ACOUSTIC = "acoustic"
VERSION_EDIT = "edit"
VERSION_EXTENDED = "extended"
VERSION_DEMO = "demo"
VERSION_INSTRUMENTAL = "instrumental"
# The backing track to sing along to: its lyrics are the original's, as for a live take
# (owner's choice 2026-11-18), unlike an instrumental version's
VERSION_KARAOKE = "karaoke"
VERSION_OTHER = "other"
VERSION_KIND_LABELS = {
    VERSION_LIVE: "Live",
    VERSION_REMIX: "Remix",
    VERSION_ACOUSTIC: "Acoustic",
    VERSION_EDIT: "Edit",
    VERSION_EXTENDED: "Extended",
    VERSION_DEMO: "Demo",
    VERSION_INSTRUMENTAL: "Instrumental",
    VERSION_KARAOKE: "Karaoke",
    VERSION_OTHER: "Version",
}
VERSION_KINDS = tuple(VERSION_KIND_LABELS)
# Versions an album / year lookup can't tell from their original: it searches by artist and the
# title, stored without the marker, and takes the original's release ("The Rolling Stones - The
# Last Time", live, got the 1965 studio single's album and year, 2026-11-22). A value found for
# one is saved without asking only when the release itself is that kind of version - its title
# reads so ("... (Live at ...)", "Live in ...") or the source says (MusicBrainz's "Live" release
# group) -, else a year is reviewed by the owner, never saved unattended (owner, 2026-11-24), and
# an album is passed over unasked (owner, 2026-12-23; version_names.lookup_fits_version()). Remixes and edits too: "Another Love (Zwette Edit)" got
# Tom Odell's studio album, "Jesteś lekiem na całe zło (Old Spice Edit)" the 1983 original's year.
# Acoustic ones since 2026-12-29 (owner).
VERSIONS_NEEDING_OWN_RELEASE = frozenset({VERSION_LIVE, VERSION_REMIX, VERSION_EDIT, VERSION_ACOUSTIC})
# A recording at least this long (a library file, a YouTube video) may be a
# whole album: a candidate in the review, and a full album's YouTube search
# takes only videos this long. A file or video this long may match a song too
# (mixes, live sets); a shorter one never matches a full album.
FULL_ALBUM_MIN_DURATION_S = 20 * 60
# A song request titled a mix / megamix / mixtape / "składanka" / "MIX DO
# ..." (a word of its own, not "remix" nor a "Club Mix" / "Radio Mix" kind of
# version) is offered as a full album / mix from this length on ("MIX DO
# ROBIENIA WSTYDU NA WSI", 14 min, 2026-12-02)
MIX_MIN_DURATION_S = 10 * 60
# Words in a title saying the recording is a whole album ("Migration (Full
# Album)", "Legenda - cały album"). Compared after normalize(), as whole
# words. Such a title makes a new song a full album at import, and is how
# the review spots candidates; marking one offers the title without them.
FULL_ALBUM_TITLE_MARKERS = [
    "full album",
    "full album stream",
    "full lp",
    "full ep",
    "full length album",
    "full interslavic album",
    "cały album",
    "pełny album",
    "весь альбом",
    "полный альбом",
    "увесь альбом",
    "album completo",
    "álbum completo",
    "album complet",
    "ganzes album",
]
# The lists of items steps were told to leave alone, before checks.db
# (utils/database/done_checks.py): no longer read or written, moved in once
# when checks.db is created (done_checks.import_old_marks())
FULL_ALBUM_IGNORE_FILE = PROJECT_ROOT / "data/full_album_ignore.json"
SONG_DUPLICATE_IGNORE_FILE = PROJECT_ROOT / "data/song_duplicate_ignore.json"
ALBUM_TRACKS_CHECKED_FILE = PROJECT_ROOT / "data/album_tracks_checked.json"
SWAPPED_SONG_IGNORE_FILE = PROJECT_ROOT / "data/swapped_song_ignore.json"
SONGLESS_ARTIST_IGNORE_FILE = PROJECT_ROOT / "data/songless_artist_ignore.json"
SHOWCASE_IGNORE_FILE = PROJECT_ROOT / "data/showcase_ignore.json"
# ... and its swear words, the owner's list (src/config/), sections inside
SHOWCASE_WORDS_FILE = "showcase_words.txt"

# album_covers (migration 0008)
ALBUM_COVER_SOURCE_FILE = "file"  # embedded in the user's mp3s (APIC)
ALBUM_COVER_SOURCES = (ALBUM_COVER_SOURCE_FILE, "itunes", "deezer", "musicbrainz", "youtube", "manual")
ALBUM_COVER_STATUS_FOUND = "found"
ALBUM_COVER_STATUS_MISSING = "missing"  # checked, the source has none
# Covers are stored as <database_dir>/<ALBUM_COVERS_DIRNAME>/<album_id>.jpg,
# never inside music.db
ALBUM_COVERS_DIRNAME = "covers"
# Re-encode size/quality - the phone never shows a cover bigger than this
ALBUM_COVER_MAX_SIZE = 600
ALBUM_COVER_JPEG_QUALITY = 85
# A cover outside this width/height ratio is a video frame (16:9, 4:3 YouTube
# thumbnails written in by downloaders), not album art - skipped
ALBUM_COVER_MIN_ASPECT = 0.9
ALBUM_COVER_MAX_ASPECT = 1.1
# ID3 APIC picture type 3 = "Cover (front)"
ID3_PICTURE_TYPE_FRONT_COVER = 3
# Two embedded images whose 64-bit difference hashes are at most this many
# bits apart count as the same picture (the same cover re-encoded at another
# size), so they vote together rather than as a disagreement
ALBUM_COVER_SAME_IMAGE_MAX_DISTANCE = 6

# ==================== Users (utils/database/users.py) ====================

# Lowercase only: the users folder is on exFAT (the data drive), which ignores case, so
# "Ania" and "ania" would be the same folder anyway
USERNAME_PATTERN = r"^[a-z0-9][a-z0-9_-]{1,31}$"
USER_PASSWORD_MIN_LENGTH = 6
USER_DB_FILENAME = "user.db"
USER_ACCOUNT_FILENAME = "account.json"
# hashlib.scrypt cost parameters, stored with each hash so they can be raised
# later without invalidating existing passwords
PASSWORD_SCRYPT_N = 2 ** 14
PASSWORD_SCRYPT_R = 8
PASSWORD_SCRYPT_P = 1
PASSWORD_SALT_BYTES = 16

# playlists.source in a user's user.db: where the playlist came from
# (source_id says which one: the folder, or the YouTube playlist / Spotify
# playlist / Spotify album id). The phone's values, part of the playlist sync
# contract (utils/database/playlist_sync.SOURCES must match).
USER_PLAYLIST_SOURCE_FOLDER = "folder"
USER_PLAYLIST_SOURCE_YOUTUBE = "youtube"
USER_PLAYLIST_SOURCE_SPOTIFY = "spotify"
USER_PLAYLIST_SOURCE_SPOTIFY_ALBUM = "spotifyAlbum"

# tags.kind in tag.db and user.db: a mood ("Nastrój" on the phone - global in
# tag.db, a user's own in user.db) or anything else, e.g. a tag added by hand.
# The phone reads only moods (utils/database/mood_sync.MOOD_KIND must match).
TAG_KIND_MOOD = "mood"
TAG_KIND_MARKER = "marker"

# What the owner can allow a user (main menu -> Users -> Permissions), kept
# in that user's account.json. Names are part of the phone contract
# (utils/database/account_auth.PERMISSIONS must match); the label is the menu's.
PERMISSION_EDIT_GLOBAL_MOODS = "edit_global_moods"
PERMISSION_APPLY_CORRECTIONS = "apply_corrections"
PERMISSION_ADD_SONGS = "add_songs"
PERMISSION_VIEW_AUTOMATION = "view_automation"
PERMISSION_EDIT_RECORDING_TRIMS = "edit_recording_trims"
PERMISSION_ANSWER_REQUESTS = "answer_requests"
PERMISSION_LABELS = {
    PERMISSION_EDIT_GLOBAL_MOODS: "Edit global moods from Leina Radio (add and remove songs)",
    PERMISSION_APPLY_CORRECTIONS: "Field corrections from Leina Radio are saved without review (when nothing conflicts)",
    PERMISSION_ADD_SONGS: "Songs asked for from Leina Radio may be added without review (by your rules in "
                          "Settings -> Automation)",
    PERMISSION_VIEW_AUTOMATION: "See what the automation did (MDB Portable)",
    PERMISSION_EDIT_RECORDING_TRIMS: "Set where a recording's music starts and ends, and which songs are in it, "
                                     "from Leina Radio (they reach every Leina Radio)",
    PERMISSION_ANSWER_REQUESTS: "Settle Leina Radio's requests from MDB Portable (songs are added, links changed)",
}

# ==================== Languages (utils/common/language_names.py, songs.language) ====================

# songs.language: ISO 639-3 codes (owner, 2026-11-25: one code per language), several joined by
# LANGUAGE_SEPARATOR ("eng / jpn"); LANGUAGE_UNKNOWN is the imports' placeholder (Leina Radio ignores
# it), NULL = not set. A name is only shown (language_names.language_name()) or read from what is
# typed, tagged or sent (language_names.language_code()).
LANGUAGE_UNKNOWN = "und"  # ISO: undetermined
LANGUAGE_INSTRUMENTAL = "zxx"  # a song without words (ISO: no linguistic content)
LANGUAGE_SEPARATOR = " / "
# A code's English name where pycountry's isn't the one shown, or ISO has none: its local-use range
# (qaa-qtz) holds the languages it has no code for (owner, 2026-11-25)
LANGUAGE_NAMES = {
    "und": "Unknown", "zxx": "Instrumental",
    "qiv": "Invented", "qpl": "Pseudo-Latin", "qpd": "Podlachian",
    "kjv": "Croatian (Kajkavian)", "ckm": "Croatian (Čakavian)",
    "ell": "Greek", "grc": "Ancient Greek", "msa": "Malay", "nep": "Nepali", "swa": "Swahili", "pan": "Punjabi",
    "rom": "Romani", "kir": "Kyrgyz", "tyv": "Tuvan", "sot": "Sotho", "pus": "Pashto", "hat": "Haitian Creole",
    "jam": "Jamaican Patois", "kea": "Cape Verdean Creole", "gcf": "Guadeloupean Creole", "chu": "Church Slavonic",
    "alt": "Altai", "yue": "Cantonese", "fro": "Old French",
}
# Other ISO 639 codes of a language stored under another (macrolanguages' members, the old
# "no known language" ones) - one code per language
LANGUAGE_CODE_ALIASES = {
    "nob": "nor", "nno": "nor", "cmn": "zho", "khk": "mon", "ekk": "est", "lvs": "lav", "pes": "fas", "arb": "ara",
    "ydd": "yid", "kmr": "kur", "ckb": "kur", "zsm": "msa", "npi": "nep", "swh": "swa",
    "mul": LANGUAGE_UNKNOWN, "mis": LANGUAGE_UNKNOWN, "xxx": LANGUAGE_UNKNOWN,
}
# Other names and spellings -> the code, keyed by language_names.language_key() (lowercase, no
# diacritics, spaces or punctuation). pycountry's English names and LANGUAGE_NAMES' need no entry.
LANGUAGE_SYNONYMS = {
    "finish": "fin",
    "portugeese": "por",
    "lithianian": "lit",
    "islandic": "isl",
    "slovakian": "slk",
    "slovene": "slv",
    "arabian": "ara",
    "farsi": "fas",
    "nigerianpigdin": "pcm",
    "kajkavian": "kjv",
    "cakavian": "ckm",
    "madeuplatin": "qpl",
    "mandarin": "zho",
    "nolanguage": LANGUAGE_INSTRUMENTAL,
    "atticgreek": "grc",
    "englishjamaican": "jam",
    "ruthenian": "rue",  # Hrdza's Rusyn, not pycountry's Pannonian Ruthenian "rsk" (owner, 2026-11-25)
    "berber": "shi",  # the one song stored so, Hindi Zahra's, is in Tachelhit (owner, 2026-11-25)
}
# Fill missing data -> Languages (utils/ui/language_review.py). A language read from the lyrics
# (stored_lyrics_fetcher, langdetect) is saved at once from this probability on - measured on the
# catalog's 2,551 songs with a language and lyrics: 96.8% right from 0.95, 94.5% over all; below it
# the owner is asked. A song nothing knows is offered the language of its artist's other songs when
# at least LANGUAGE_ARTIST_MIN_SONGS have one and LANGUAGE_ARTIST_MIN_SHARE of them this one.
LANGUAGE_DETECT_SURE = 0.95
LANGUAGE_DETECT_MIN_LETTERS = 80  # fewer letters of lyrics than that tell nothing ("Lake", "Oh my god")
# The owner's rules for reading lyrics (2026-11-19, language_names.language_of_text() /
# song_language()): the alphabet and the letters narrow which languages a text may be in.
# A second script with at least this share of the letters adds its language ("Korean / English")
LANGUAGE_SECOND_SCRIPT_SHARE = 0.4  # 0.2 added a second language to songs the owner had marked with one
# A line starting with one of these credits the authors, it isn't lyrics ("Lời: Dennis Lyxzén"
# read as Vietnamese)
LANGUAGE_CREDIT_WORDS = ("lời", "nhạc", "writer", "writers", "written by", "lyrics", "lyrics by", "music",
                         "music by", "composer", "produced by", "tekst", "słowa", "muzyka", "text", "texte",
                         "musique", "слова", "музыка", "автор", "текст")
# Lyrics that are a translation, or hold one line by line, tell nothing about the song's language
# (LRCLIB's "Бумбокс - Eva": "Ева [Навсегда] (перевод)", every English line followed by its Russian):
# one of these words in brackets or before ":" in the first lines, or lines alternating between two
# scripts - or, in Latin, plain ASCII and accented letters (Vietnamese under English) - this often
LANGUAGE_TRANSLATION_WORDS = ("перевод", "переклад", "превод", "tłumaczenie", "translation", "traducción",
                              "traduction", "traduzione", "übersetzung", "lời dịch", "dịch")
LANGUAGE_TRANSLATION_HEAD_LINES = 6
LANGUAGE_TRANSLATION_ALTERNATION = 0.9
LANGUAGE_TRANSLATION_MIN_LINES = 12
# A text is also read stanza by stanza (blank lines; LANGUAGE_STANZA_LINES lines when it has none):
# a language most of the letters are in wins over a short intro in another ("Sassja - Sad Tune"),
# and a second one with LANGUAGE_SECOND_SCRIPT_SHARE of them is added. A stanza read less sure than
# LANGUAGE_STANZA_SURE, or with fewer letters than LANGUAGE_STANZA_MIN_LETTERS, has no vote.
LANGUAGE_STANZA_LINES = 4
LANGUAGE_STANZA_MIN_LETTERS = 60
LANGUAGE_STANZA_SURE = 0.9
# Languages a stanza is easily misread as when the song is in another of the same group: such a
# vote counts as the main language's (Bajaga's Serbo-Croatian stanzas read as Slovenian)
LANGUAGE_NEIGHBOURS = (
    frozenset({"hrv", "srp", "bos", "cnr", "hbs", "slv", "mkd",
               "kjv"}),
    frozenset({"nor", "dan", "swe", "isl", "fao"}),
    frozenset({"spa", "cat", "por", "glg", "ita"}),
    frozenset({"nld", "afr", "deu"}),
    frozenset({"ind", "msa", "tgl", "fil"}),
    frozenset({"ces", "slk"}),
)
# Languages langdetect doesn't know, told by their letters or words in a text it reads as a
# neighbour (language_names._marked_language()): (the neighbour it's read as - None: any -, letters,
# words or a pattern, how many must come, how sure). Kashubian's ò ù ë beside Polish; Crimean
# Tatar's q in a Turkish reading (Turkish has none); Cape Verdean Creole's words in a Portuguese
# one; Icelandic's þ, read as anything (Norwegian, Hungarian: Björk, Sigur Rós, Daði Freyr);
# Breton's c'h (Denez Prigent as Indonesian); Guadeloupean Creole's words in a French one (Delgres).
LANGUAGE_MARKS = {
    "csb": ("pol", "òùë", 3, 1.0),
    "crh": ("tur", "q", 2, 0.5),
    "kea": ("por", ("nha", "nhos", "dja", "sodade", "kuma", "tita", "tchora", "tchorá",
                                           "nôs", "bô"), 3, 0.5),
    "isl": (None, "þ", 2, 1.0),
    "bre": (None, re.compile(r"c['’]h"), 2, 1.0),
    "gcf": ("fra", ("mwen", "nou", "kay", "ké", "sé", "fo", "pé", "lè"), 3, 0.5),
}
# The words a reading in one of these needs (at least the number given) to be sure: langdetect puts
# languages it doesn't know there by their letters - Altai as Hungarian (Ummet Ozcan - Altay), Serbian
# as Slovenian (Milan Stanković - Ovo je Balkan), Breton as Indonesian, pseudo-Latin as Romanian (Nox
# Arcana). Slovenian without its own words is read as Serbo-Croatian (then the country-and-year rule),
# unless the artist is Croatian (Kajkavian, KAJKAVIAN).
LANGUAGE_PROOF_WORDS = {
    "hun": (("és", "hogy", "nem", "egy", "az", "van", "meg", "csak", "már", "mint", "vagy", "ez", "én"), 3),
    "slv": (("in", "kaj", "tudi", "ker", "lahko", "zelo", "sem", "ki", "bom", "še", "vem", "ko", "res",
                   "vedno", "zdaj", "kje", "kdo", "jaz"), 2),
    "ind": (("yang", "dan", "aku", "kau", "tidak", "ini", "itu", "dengan", "untuk", "akan", "kita", "di"), 3),
    "tgl": (("ang", "ng", "sa", "ko", "mo", "ako", "ikaw", "hindi", "mga", "ka"), 3),
    "ron": (("și", "şi", "nu", "să", "că", "în", "pe", "cu", "mai", "este", "ce", "mă"), 3),
}
# A line holding its own translation after this mark ("Si te quieres divertir^If you want to have
# fun", LRCLIB's Bad Bunny - NUEVAYoL, read as English): when this share of the lines has one, only
# the part before it is read
LANGUAGE_INLINE_TRANSLATION_MARK = "^"
LANGUAGE_INLINE_TRANSLATION_SHARE = 0.5
# Readings a Japanese text in romaji gets with no kana / kanji around it (Disgaea's "Etna Boogie"
# as Swahili): Japanese when this share of its words are romaji syllables, never sure. Not Finnish,
# Italian or Tagalog - real ones whose words look alike
LANGUAGE_ROMAJI_ONLY_MISREADINGS = frozenset({"swa", "som", "yor", "sna", "sot", "tsn", "tso",
                                              "zul", "xho"})
LANGUAGE_ROMAJI_SHARE = 0.75
# Slovenian lyrics by a Croatian artist are Kajkavian (Cinkuši, Dunja Knebl), never sure
KAJKAVIAN = "kjv"
# Ekavian forms: a Croatian reading with one of these is Serbian ("Koju pesmu hoćete?")
# Not "vremena" nor "sveta": Croatian too (vrijeme's genitive, "holy")
SERBIAN_EKAVIAN_WORDS = ("pesma", "pesmu", "pesme", "lepo", "lepa", "vreme", "dete", "deca", "reka", "mleko",
                         "hteo", "htela", "belo", "beli", "mesto", "leto", "devojka", "devojko", "nedelja", "cvet",
                         "telo", "uvek", "videti", "osećam", "osećaj")
# Serbian, Croatian, Bosnian, Montenegrin: mostly a matter of politics, rarely of form (the owner,
# 2026-11-19). A song made in Yugoslavia is Serbo-Croatian wherever it's from; after its country
# left (the year here), that country's language - Montenegro's is Serbian. The country comes from
# the artist's origin, else the language of its other songs, else ekavian words (Serbia); a song
# with no known country is Serbo-Croatian up to YUGOSLAVIA_LAST_YEAR. Montenegrin only by its
# letters (ś, ź, Cyrillic с́ з́) or as the owner marks it.
YUGOSLAV_COUNTRIES = {"Croatia": ("hrv", 1991), "Bosnia": ("bos", 1992), "Serbia": ("srp", 2006),
                      "Montenegro": ("srp", 2006)}
YUGOSLAVIA_LAST_YEAR = 1990
SERBO_CROATIAN = "hbs"
# Hebrew letters with these are Yiddish: the vowel signs Yiddish writes under alef, its words
YIDDISH_MARKS = ("אַ", "אָ", "דער", "דאָס", "און", "איך", "ניט", "נישט")
# Readings of Japanese in romaji (title or artist in kana / kanji, or the artist's other songs
# mostly Japanese): it's Japanese
LANGUAGE_ROMAJI_MISREADINGS = frozenset({"swa", "som", "yor", "sna", "tgl", "ind", "msa",
                                         "sot", "tsn", "tso", "zul", "xho", "mri", "fin",
                                         "est", "ita"})
# Readings that are rarely right - never saved without the owner
LANGUAGE_RARELY_RIGHT = frozenset({"som", "swa", "yor", "sna", "sot", "tsn", "tso", "zul",
                                   "xho", "afr", "cym"})
LANGUAGE_ARTIST_MIN_SONGS = 3
LANGUAGE_ARTIST_MIN_SHARE = 0.9
# Questions a song's lookup asks a site at most (each module, its names first - see
# discoveries_manager.discover_language())
LANGUAGE_MAX_QUERIES = 3

# ==================== Countries (utils/common/origin_names.py, artists.origin) ====================

# artists.origin: "Country - Region - City", the country in one English form (the owner,
# 2026-11-19: translated for display later, one form stored). Leina Radio takes the part before
# the first " - " as the country. Several countries joined by " / ".
ORIGIN_SEPARATOR = " - "
ORIGIN_COUNTRY_SEPARATOR = " / "
# A country's name by its ISO code where pycountry's isn't the common English one
ORIGIN_COUNTRY_NAMES = {
    "US": "United States", "GB": "United Kingdom", "RU": "Russia", "KR": "South Korea", "KP": "North Korea",
    "TR": "Turkey", "MD": "Moldova", "IR": "Iran", "SY": "Syria", "VN": "Vietnam", "TZ": "Tanzania",
    "VE": "Venezuela", "BO": "Bolivia", "TW": "Taiwan", "LA": "Laos", "MK": "North Macedonia",
    "PS": "Palestine", "CD": "DR Congo", "CZ": "Czechia", "NL": "Netherlands", "BN": "Brunei",
    "CV": "Cape Verde", "FM": "Micronesia", "VA": "Vatican City",
}
# Other spellings -> the stored country, keyed by origin_names.place_key() (lowercase, no
# diacritics, spaces or punctuation): typos found in the catalog, abbreviations, local names
ORIGIN_COUNTRY_SYNONYMS = {
    "usa": "United States", "us": "United States", "unitedstatesofamerica": "United States", "america": "United States",
    "uk": "United Kingdom", "greatbritain": "United Kingdom", "britain": "United Kingdom",
    "russia": "Russia", "turkey": "Turkey", "korea": "South Korea", "southkorea": "South Korea",
    "rsa": "South Africa", "thenetherlands": "Netherlands", "holland": "Netherlands",
    "austalia": "Australia", "denamrk": "Denmark", "englad": "England", "finish": "Finland", "irland": "Ireland",
    "newzeland": "New Zealand", "chechia": "Czechia", "czechrepublic": "Czechia", "ukrainian": "Ukraine",
    "macedonia": "North Macedonia", "bosna": "Bosnia and Herzegovina", "bosnia": "Bosnia and Herzegovina",
    "bosnaandherzegovina": "Bosnia and Herzegovina", "bosnaandhercegovina": "Bosnia and Herzegovina",
    "bosniaandhercegovina": "Bosnia and Herzegovina", "bih": "Bosnia and Herzegovina",
    "hrvatska": "Croatia", "srbija": "Serbia", "crnagora": "Montenegro", "polska": "Poland",
    "ussr": "Soviet Union", "sssr": "Soviet Union",
}
# Countries an origin may name that the ISO list hasn't (any more)
ORIGIN_OTHER_COUNTRIES = ("Yugoslavia", "Soviet Union", "Czechoslovakia", "East Germany", "Kosovo")
# The United Kingdom's countries: stored as "United Kingdom - England" (the owner, 2026-11-19)
UK_COUNTRIES = ("England", "Scotland", "Wales", "Northern Ireland")
# What isn't a place and is cleared: what download sites and rippers wrote into mp3 tags, and
# names nobody comes from ("World")
ORIGIN_JUNK_WORDS = ("download", "converted", "convert", "ripper", "ripped", "tagged", "renamed", "zapraszam",
                     "chomik", "network", "enjoy", "excellent", "soundtrack", "made by", "by memento", "www",
                     "http", "spotydl", "pmedia", "kludge sound")
ORIGIN_JUNK_NAMES = ("world", "unknown", "various", "aryan_l33t", "guajiropunk", "jb", "sevmakc")

# ==================== Genres (utils/database/genres.py, songs.genre) ====================

# MusicBrainz's genre list (CC0, ws/2/genre/all?fmt=txt), one per line - the
# common spelling every genre is mapped onto. Relative to src/config/.
GENRE_VOCABULARY_FILE = "musicbrainz_genres.txt"
# Other spellings -> the stored one, keyed by genres.genre_key() (lowercase,
# no diacritics, "&" = "and", no spaces or punctuation). Spellings that differ
# only in case / hyphens / spaces ("Synthpop", "hip-hop") need no entry: the
# key already finds them in the vocabulary.
GENRE_SYNONYMS = {
    "rnb": "r&b",
    "randb": "r&b",
    "rhythmandblues": "r&b",
    "dnb": "drum and bass",
    "dandb": "drum and bass",
    "drumnbass": "drum and bass",
    "rocknroll": "rock and roll",
    "altrock": "alternative rock",
    "kpop": "k-pop",
    "jpop": "j-pop",
    "jrock": "j-rock",
    "lofi": "lo-fi",
}
# Fill missing data -> Genres: at most this many genres per song, the most
# voted first, and only genres with at least this share of the top one's votes
GENRE_MAX_PER_SONG = 3
GENRE_MIN_VOTE_SHARE = 0.3
# A get_genre() module failing (no network, Google's CAPTCHA) this many songs in
# a row isn't asked again in that run of Fill missing data -> Genres
GENRE_MODULE_MAX_FAILURES = 3
# A song every genre module had nothing for is offered its artist's genres
# from music.db: those at least GENRE_ARTIST_MIN_SHARE of the artist's songs
# with a genre have, ticked when the artist has GENRE_ARTIST_MIN_SONGS such
# songs and GENRE_ARTIST_TICK_SHARE of them have its main one
GENRE_ARTIST_MIN_SHARE = 0.5
GENRE_ARTIST_MIN_SONGS = 3
# ...and offered at all only from this many: one other song is no artist's genre
GENRE_ARTIST_MIN_OFFER_SONGS = 2
GENRE_ARTIST_TICK_SHARE = 0.8
# genre_lookup_misses.json's key for the songs whose artist's genres the owner
# turned down (not offered again)
GENRE_ARTIST_SONGS_MISSES = "artist_songs"
# A song no sure source knew is first offered the genres the other songs of
# its album share (album_genres()), from this many such songs, ticked like an
# artist's (GENRE_ARTIST_TICK_SHARE); turned-down ones kept under this key
GENRE_ALBUM_MIN_SONGS = 3
GENRE_ALBUM_SONGS_MISSES = "album_songs"
# MusicBrainz tags on its genre list that say nothing of a song's style
# ("non-music" on Cool Kids of Death's debut): never counted as a shared genre
GENRE_NOT_STYLES = frozenset({"non-music"})
# Each get_genre() module is asked up to this many of the song's (artist,
# title) queries (discoveries_manager._lyrics_queries()) until it answers
GENRE_MAX_QUERIES = 2
# iTunes' genres ("primaryGenreName") that aren't a MusicBrainz genre as
# written -> the genre(s) they mean; one missing here is split at "/" and
# kept only where MusicBrainz knows the part ("Soundtrack", "Worldwide" say
# nothing of the music and stay out)
ITUNES_GENRE_NAMES = {
    "Alternative": "alternative rock",
    "Hip-Hop/Rap": "hip hop",
    "R&B/Soul": "r&b, soul",
    "Singer/Songwriter": "singer-songwriter",
    "Rock & Roll": "rock and roll",
    "Christian & Gospel": "gospel",
}
# Songs each get_genre() module had nothing for ({module id: [song ids]}),
# not asked by that module again. Relative to the project root; delete it to
# look them all up again.
GENRE_LOOKUP_MISSES_FILE = PROJECT_ROOT / "data/genre_lookup_misses.json"
# What a looked-up genre is the genre of (GenreDiscoveryResult.level). A sure
# source's song and album genres are saved at once; an artist's genre, or any
# never_sure source's, is listed for the owner first.
GENRE_LEVEL_SONG = "song"
GENRE_LEVEL_ALBUM = "album"
GENRE_LEVEL_ARTIST = "artist"

# ==================== Music library index (utils/database/files_index.py) ====================

FILES_DB_FILENAME = "files.db"
# Compared lowercased - the library has ".MP3" and ".Mp3" files too
LIBRARY_AUDIO_EXTENSIONS = (".mp3",)
# files.match_source: "auto" rows are rematched by every scan while they have
# no song; "manual" rows are left alone
FILE_MATCH_AUTO = "auto"
FILE_MATCH_MANUAL = "manual"

# ==================== Song lyrics (utils/database/lyrics_store.py) ====================

# Next to music.db, never downloaded whole: the sharing server answers one
# song's lyrics at GET /lyrics/<song id>. Never part of the public copy - the
# lyrics' licence doesn't allow republishing them.
LYRICS_DB_FILENAME = "lyrics.db"
# lyrics_module_misses.reason, per song and module: "not_found" is asked again
# after LYRICS_RETRY_DAYS (the sources keep growing), "rejected" (the owner
# said that module's text was wrong) never. A module failing (LRCLIB's 429, no
# network) records nothing: the song is simply asked again next time.
LYRICS_MISS_NOT_FOUND = "not_found"
LYRICS_MISS_REJECTED = "rejected"
LYRICS_RETRY_DAYS = 180
# Fill missing lyrics: a song nothing found words for is asked about
# ("instrumental?", the pending questions) only when something hints it may
# be: a source saying so, a title like these, one of these genres, or an
# album with instrumental songs (lyrics_review._may_be_instrumental())
INTERLUDE_TITLE_RE = re.compile(r"(?i)(?<!\w)(?:intro|outro|interlude|intermezzo|prelude|preludium|skit|"
                                r"wstęp|instrumental|opening act|ending act)(?!\w)")
# Only genres most of whose songs in the catalog are instrumental (over 60% of
# those with a known language, 2026-12-23). Broad ones hint nothing alone:
# jazz 36%, electronic 24%, house 19% - 183 of 223 songs asked about for their
# genre only were such (owner, 2026-12-23)
INSTRUMENTAL_GENRE_HINTS = ("instrumental", "ambient", "post-rock", "classical", "soundtrack",
                            "video game music", "math rock")
# Leina Radio's lyrics timing per recording (utils/database/lyrics_offsets.py)
# waiting for its song (a song request the owner hasn't settled) or for
# LRCLIB is dropped after this many days
LYRICS_OFFSET_WAIT_DAYS = 90
# Leina Radio's start / end of a recording and the songs inside it (utils/database/recording_trims.py):
# kept in this inbox file until settled; one for a video no song has yet (its
# song request not settled) is dropped after this many days
RECORDING_TRIMS_FILE = "recording_trims.json"
RECORDING_TRIM_WAIT_DAYS = 90
# lyrics.source of text not from a discovery module (those store their module id)
LYRICS_SOURCE_ORIGINAL = "original"  # a version's lyrics, the plain text of its original
LYRICS_SOURCE_MANUAL = "manual"  # pasted by the owner (Song actions -> "Lyrics")
# lyrics_latin.method: the lyrics in Latin letters by MusicDatabase's usual
# rules (utils/common/romanize.py), and the alternatives a language may have -
# Ukrainian's Slavic alphabet (romanize.ukrainian_slavic()). The phone gets the
# default as plain_latin / synced_latin, the others under latin_alternatives.
LYRICS_LATIN_DEFAULT = "default"
LYRICS_LATIN_UK_SLAVIC = "uk-slavic"
# lyrics_latin.source: worked out by romanize (the only one so far; the phone
# is told it as latin_source, so an owner-written form could come later)
LYRICS_LATIN_ROMANIZE = "romanize"
# name_transliterations.method (migration 0027, utils/database/transliterations.py):
# the transliteration system of a name's Latin form, keyed by romanize.py's
# system code. Ukrainian has two: the national system (2010, what name_latin
# suggestions and the lyrics' default use) and the owner's Slavic alphabet,
# the same id as the lyrics' alternative. Leina Radio reads the ids - don't
# rename one.
TRANSLITERATION_UK_NATIONAL = "uk-national"
TRANSLITERATION_UK_SLAVIC = LYRICS_LATIN_UK_SLAVIC
TRANSLITERATION_METHODS = {
    "uk": TRANSLITERATION_UK_NATIONAL,
    "ru": "ru-english",  # English-style: "Alyona", "Zhuki"
    "be": "be-lacinka",
    "bg": "bg-streamlined",
    "mn": "mn-mns",  # also Tuvan
    "sr": "sr-latin",  # also Macedonian, Bosnian, Montenegrin Cyrillic
    "el": "el-latin",
    "ka": "ka-national",
    "ko": "ko-revised",
    "ja": "ja-hepburn",
    "zh": "zh-pinyin",
    "yue": "yue-jyutping",
}
# name_transliterations.source: worked out (refreshed before every copy for
# Leina Radio) or written by the owner (never overwritten nor dropped on a rename)
TRANSLITERATION_SOURCE_ROMANIZE = LYRICS_LATIN_ROMANIZE
TRANSLITERATION_SOURCE_OWNER = "owner"
# Part of every lyrics_latin.made_from: raise it when romanize's rules change,
# so the next refresh works every song's Latin text out again
LYRICS_LATIN_RULES_VERSION = 2
# songs.language LANGUAGE_INSTRUMENTAL (Languages, above): never looked up, offered after a lookup
# A found song whose length differs from ours by at most this is the same
# recording, so its synced lines fit; otherwise only its plain text is kept
# (a music video's intro, a radio edit: the words are the same, the times not)
LYRICS_DURATION_TOLERANCE_S = 3
# A found text with more of its letters than this in a script the song's stored language
# isn't written in is never sure (LRCLIB's "Fisz Emade - Serce" held Jandro's Russian
# "Из Детства"; 2 of 5,230 stored texts on 2026-11-20, one of them a right one)
LYRICS_OTHER_SCRIPT_SHARE = 0.5
LRCLIB_API_URL = "https://lrclib.net/api"
LRCLIB_TIMEOUT = 15
# LRCLIB publishes no limit, but answered 429 to one search every 0.3 s
# within a minute (2026-11-12); a 429 waits its Retry-After, this many times
LRCLIB_MIN_INTERVAL = 1.0
LRCLIB_RETRIES = 3
LRCLIB_RETRY_WAIT_S = 10
# Genius's own site search (JSON, no key - unlike genius_api_fetcher's API)
# and its lyrics pages; only the hits resembling the song are opened
GENIUS_SITE_SEARCH_URL = "https://genius.com/api/search/song"
GENIUS_SITE_MIN_INTERVAL = 1.0
GENIUS_LYRICS_PAGES_MAX = 2
# Musixmatch and LyricsTranslate: a song's page by its names (their searches
# can't be used: Musixmatch answers 403, LyricsTranslate's is a web form)
MUSIXMATCH_LYRICS_URL = "https://www.musixmatch.com/lyrics"
MUSIXMATCH_MIN_INTERVAL = 1.0
LYRICSTRANSLATE_LYRICS_URL = "https://lyricstranslate.com/en"
LYRICSTRANSLATE_MIN_INTERVAL = 1.0
TEKSTOWO_URL = "https://www.tekstowo.pl"
TEKSTOWO_MIN_INTERVAL = 1.0
FAJNANUTA_LYRICS_URL = "https://fajnanuta.pl/tekst-piosenki-tlumaczenie"
FAJNANUTA_MIN_INTERVAL = 1.0
CUSPAJZ_LYRICS_URL = "https://cuspajz.com/tekstovi-pjesama/pjesma"
CUSPAJZ_MIN_INTERVAL = 1.0
# Tekstovi pjesama: the artist's page, then at most this many of its songs' pages
TEKSTOVI_PJESAMA_URL = "https://tekstovi-pjesama.com"
TEKSTOVI_PJESAMA_MIN_INTERVAL = 1.0
TEKSTOVI_PJESAMA_PAGES_MAX = 2

# ==================== API Constants ====================

# MusicBrainz API
MUSICBRAINZ_API_BASE_URL = "https://musicbrainz.org/ws/2/recording/"
# Root of the web service, for the other entities (artist/, release-group/)
MUSICBRAINZ_WS_ROOT = "https://musicbrainz.org/ws/2/"
# MusicBrainz asks every client to identify itself with an application name,
# version, and a real contact (an email address or a URL). A generic User-Agent
# is throttled harder and can be blocked outright. This points at the project
# repo; swap in your own contact if you fork it.
MUSICBRAINZ_API_USER_AGENT = "MusicDatabase/1.0 ( https://github.com/shian1000/LeinaMusicDatabase )"
MUSICBRAINZ_API_LIMIT = 20
# Hits of the album search on official albums only (the most one request gives)
MUSICBRAINZ_ALBUM_SEARCH_LIMIT = 100
# MusicBrainz's special "Various Artists" artist - a compilation's or soundtrack's
# release artist, so a song on it is never "another artist's album"
MUSICBRAINZ_VARIOUS_ARTISTS_ID = "89ad4ac3-39f7-470e-963a-56509c546377"
# A release more years than this after the recording's first appearance on any
# release (a compilation counts) is a reissue or an untyped best-of, not where
# the song came out: Denis & Denis - "Soba 23" (1984) got "Program tvog
# kompjutera", 1995, typed a plain Album. A lead single a year or two before
# its album stays within it.
MUSICBRAINZ_REISSUE_AFTER_YEARS = 2
# A hit no more seconds longer or shorter than our recording is most likely it
MUSICBRAINZ_SAME_LENGTH_MAX_DIFF_S = 10
# A "Various Artists" soundtrack out more days than this after the artist's own
# release of the song only collected it; a film's lead single is out sooner before
# it ("Can't Stop the Feeling!" 161 days, "Your Love (9PM)" 224).
MUSICBRAINZ_LEAD_SINGLE_MAX_DAYS = 183
# (connect, read) timeout in seconds for a single MusicBrainz HTTP request, so a
# stalled connection can never hang an import forever.
MUSICBRAINZ_API_TIMEOUT = (5, 12)
# Minimum seconds between two outgoing MusicBrainz requests (process-wide). Their
# anonymous rate limit is ~1 req/s; staying just above 1s avoids the 503 storms
# and multi-second backoffs that otherwise dominate a slow import.
MUSICBRAINZ_API_MIN_INTERVAL = 1.1
# Tries of one request MusicBrainz answers 503 / 429: its "currently busy" is a
# coin toss per request, whoever asks (65% of a day's, 2026-12-23), with
# "Retry-After: 1" - so several quick tries, not two far apart
MUSICBRAINZ_BUSY_TRIES = 6
# Seconds times the try, for an answer naming no Retry-After; and the longest wait taken from one
MUSICBRAINZ_BUSY_BACKOFF = 1.0
MUSICBRAINZ_RETRY_AFTER_MAX = 15.0
# Run the broad unfielded fallback query when the precise query finds nothing.
# It roughly doubles the request count for every miss; set to False to trade a
# little recall for speed.
MUSICBRAINZ_SPELLCHECK_USE_FALLBACK = True
# (connect, read) timeout in seconds for the album lookups done without a browser
HTTP_LOOKUP_TIMEOUT = (5, 12)
# iTunes Search API. Apple's documented limit is about 20 requests a minute.
ITUNES_SEARCH_URL = "https://itunes.apple.com/search"
ITUNES_LOOKUP_URL = "https://itunes.apple.com/lookup"
ITUNES_SEARCH_COUNTRY = "us"
ITUNES_SEARCH_LIMIT = 25
ITUNES_SEARCH_MIN_INTERVAL = 3.1
# music.youtube.com's own JSON search (undocumented, used by its web player)
YOUTUBE_MUSIC_ORIGIN = "https://music.youtube.com"
YOUTUBE_MUSIC_SEARCH_URL = f"{YOUTUBE_MUSIC_ORIGIN}/youtubei/v1/search"
# The web player's "Songs" filter chip, as the search request's `params`
YOUTUBE_MUSIC_SONGS_FILTER = "EgWKAQIIAWoKEAkQBRAKEAMQBA=="
YOUTUBE_MUSIC_MIN_INTERVAL = 1.0
# Spotify Web API. Reported cap for Development Mode apps since February 2026: 10.
SPOTIFY_API_TOKEN_URL = "https://accounts.spotify.com/api/token"
SPOTIFY_API_SEARCH_URL = "https://api.spotify.com/v1/search"
SPOTIFY_API_SEARCH_LIMIT = 10
SPOTIFY_API_MIN_INTERVAL = 0.5
# Seconds before a token's expiry at which a new one is asked for
SPOTIFY_API_TOKEN_MARGIN = 60
# Genius API
GENIUS_API_SEARCH_URL = "https://api.genius.com/search"
GENIUS_API_SONG_URL = "https://api.genius.com/songs/{song_id}"
GENIUS_API_MIN_INTERVAL = 0.5
# Last.fm API (lastfm_fetcher.py, genres only): its terms ask for at most a few calls a second
LASTFM_API_URL = "https://ws.audioscrobbler.com/2.0/"
LASTFM_API_MIN_INTERVAL = 0.25
# A tag's weight (Last.fm's count, the song's most used tag = 100) a genre needs:
# below it are a few listeners' odd tags ("seen live", another genre once)
LASTFM_GENRE_MIN_COUNT = 20
# Settings -> "Debug log": what each verbosity adds to debug.log
# (utils.common.debug / utils.common.trace; the priorities passed to
# slog() / mlog() are 3 - the verbosity they first show at)
DEBUG_VERBOSITY_LABELS = {
    0: "0 - only failures and crashes (default)",
    1: "1 - + each step of an import, every yt-dlp / YouTube API / MusicBrainz call with its time, one line per imported song",
    2: "2 - + why: cache hits, matches found, deferred questions, slow database queries",
    3: "3 - everything, also every value the code looks at (large)",
}
# A SQL statement at least this slow (seconds) is logged from verbosity 2
DEBUG_SLOW_SQL_SECONDS = 0.05
# Disk-backed cache of check_spelling() results, path relative to the project
# root. Delete this file to force fresh lookups of everything.
SPELLCHECK_CACHE_FILE = PROJECT_ROOT / "data/spellcheck_cache.json"
# Whether MusicBrainz knows an artist of a name (musicbrainz_artists.py),
# normalized name -> true / false; only a cache, delete it to ask again
MUSICBRAINZ_ARTIST_CACHE_FILE = PROJECT_ROOT / "data/musicbrainz_artists.json"
# A MusicBrainz artist search hit counts as that name from this score (0-100)
MUSICBRAINZ_ARTIST_MIN_SCORE = 90
# Joined artist names ("Simon & Garfunkel") the user said are one artist,
# before checks.db: moved in once, no longer read (done_checks.import_old_marks())
ARTIST_SPLIT_IGNORE_FILE = PROJECT_ROOT / "data/artist_split_ignore.json"
# Words joining two artists ("Ірина Білик і Скрябін", "Hasiok i Maciej
# Maleńczuk"). So many band names use them ("Tymon i Trupy", "Of Monsters and
# Men") that a split on one is proposed only when a part is already an artist.
ARTIST_JOINING_WORDS = ("and", "und", "et", "i", "y", "і", "и", "та")

# ==================== Default Values ====================

# Default dialog choices
DIALOG_NO_RESULT = -1


# Trailing junk phrases that only describe how the video was uploaded, never
# part of the song's actual name (e.g. "Smallville - Save Me Music Video" ->
# "Smallville - Save Me"). Stripped from the end of the title automatically,
# without asking for confirmation, by both the YouTube playlist import
# (import_from_playlist.py) and Clean names
# (clean_names.py), via sanitize.text.strip_trailing_junk_suffix().
# Matched case-insensitively as whole words at the very end of the title,
# bracketed or not; add new phrases here as they come up. Longer phrases are listed before the shorter phrases they
# contain (e.g. "official music video" before "music video") so the whole
# annotation is stripped in one go.
# Words that stand for "&" in a title ("Angel of Small Death & the Codeine
# Scene" vs "... And The Codeine Scene"). normalize() drops "&" as punctuation,
# so the loose title match (import_engine._title_core()) drops these words too,
# on both sides. Never used for the strict "already exists?" check.
# Matching a library file to a song of its tag artist when no title matches
# exactly: a title at least this similar (whole titles, bracket text kept, e.g.
# "Losing TimeGrande Finale" ~ "Losing Time (Grand Finale)", 0.96) is only
# *suggested* (LocalSongMatcher.match_similar()); "Closing Time" scores 0.61.
FILE_TITLE_SIMILARITY_THRESHOLD = 0.85
# ... or whose title the file's starts with, whole words ("Tubthumping
# Officiel official Soundtrack World Cup 98" -> "Tubthumping"), when that
# title (its core) is at least this long - "Ja" mustn't claim every "Ja ...".
FILE_TITLE_PREFIX_MIN_LENGTH = 4
# Two titles of one artist that differ only in their spaces ("Igra rokenrol
# cela Jugoslavija" / "Igra rok en rol cela Jugoslavija", a Leina Radio
# request, 2026-12-02) are one song when the title, without spaces, is at
# least this long (import_engine.find_song_loosely(), the same artist only)
FILE_TITLE_SPACELESS_MIN_CHARS = 10
# ... and a title censored with "*" inside a word ("Bułgarskie centrum
# hu***y" for "... Hujozy") is a title of that artist matching it with each
# run of stars as letters, when at least this many letters aren't stars
FILE_TITLE_CENSORED_MIN_LETTERS = 8

# A file with no artist whose title several songs have ("Toccata and Fugue in
# D Minor": Bach, Vanessa-Mae) is offered them to pick from, up to this many;
# more and the user searches by title instead.
FILE_TITLE_CANDIDATES_MAX = 5
# Deleting a song offers merging into one of at most this many songs it may
# duplicate (song_duplicates.merge_candidates()); a title part shorter than
# MERGE_CANDIDATE_MIN_PART characters doesn't count ("Love" is in half the titles)
MERGE_CANDIDATES_MAX = 5
MERGE_CANDIDATE_MIN_PART = 4

# A song request whose video title is "<artist>: <title>" ("Travie McCoy:
# Billionaire ft. Bruno Mars" on the label's channel) is read that way only
# when the part before ": " has at most this many words - longer, it's more
# likely a title with a subtitle ("Star Wars: Episode IV ...").
SONG_REQUEST_COLON_ARTIST_MAX_WORDS = 4

# A song request whose video title has no separator at all ("Бумбокс і Тіна
# Кароль Безодня" on a fan channel) is read as artists + title only when it
# starts with artists the database knows by exactly that name (or the
# channel's name holds them, for all but one of them): each artist at most
# this many words, and one lone artist at least this many characters
# (name_key()), since a short name ("Yes", "Air") starts many titles.
SONG_REQUEST_TITLE_ARTIST_MAX_WORDS = 5
SONG_REQUEST_LONE_TITLE_ARTIST_MIN_CHARS = 4
# "Kayah" / "Bregovic -Byłam Różą": a title's head is a known artist by
# surname alone ("Goran Bregović") only when it is at least this long and
# one artist's name ends with it
SONG_REQUEST_SURNAME_MIN_CHARS = 5
# A request whose artist and title are the two halves of one title the
# database has ("В Питере" / "пить" = Ленинград's "В Питере — пить", Leina
# Radio having cut the video title at its dash): settled as that song when
# the joined title (normalized) is at least this long and 3 words or more,
# and only one song has it; shorter, it's only offered
SONG_REQUEST_JOINED_TITLE_MIN_CHARS = 12
# A request is offered the song of a library file this close to its length (a
# video's rip: 0-1 s off for 17 of 17, 2026-12-22) and named alike, in this many letters at least
SONG_REQUEST_LIBRARY_FILE_MAX_LENGTH_DIFF_S = 1
SONG_REQUEST_LIBRARY_FILE_MIN_CHARS = 7
# The last tries (song_request_songs.overlooked_song()): an artist's name this
# long inside a channel's ("KoolandthegangShow"), and a title this long (2
# words or more, spaces aside) of a song this close in length, whoever plays it
SONG_REQUEST_GLUED_ARTIST_MIN_CHARS = 6
SONG_REQUEST_SAME_LENGTH_DIFF_S = 3
SONG_REQUEST_SAME_LENGTH_TITLE_MIN_CHARS = 10
# A request found by names that aren't quite the song's own isn't settled by
# itself when its length differs from every known one of the song by this much of the longer
SONG_REQUEST_FAR_LENGTH_RATIO = 0.3
# The song a request may be is offered but not pre-selected when their lengths
# differ by more than this: 28 of the 380 past requests settled as a song whose
# length is known (2026-12-26), most of them clips, edits and live takes
SONG_REQUEST_DOUBTED_LENGTH_DIFF_S = 15
# A request whose title is about as alike as this to its own (known)
# artist's name, that artist having one song titled its own name ("Defekt
# Muzgó" / "Defekt mózgu", the stored song titled like the band): offered
# as "already in the database" first, never settled by itself
SONG_REQUEST_SELF_TITLED_MIN_SIMILARITY = 0.75
# rapidfuzz's ratio (0-100) a stored title must reach to be compared with a
# requested one by title_spelling_variant() (TitleIndex.resembling(); that
# test asks SequenceMatcher for more than SPELLING_CHECK_THRESHOLD, 0.7)
SONG_REQUEST_RESEMBLING_TITLE_MIN_RATIO = 65
# A YouTube request whose artist the database doesn't know is only a
# stylised spelling of its video's channel name ("Šventinão bankuchenão" on
# the channel "Šventinis bankuchenas", 2026-12-10): the review offers the
# channel's name as the artist when the two, letters only (normalize()d, no
# spaces), are at least this alike (0-1, text_utils.similarity()) but not
# equal, the shorter at least SONG_REQUEST_CHANNEL_SPELLING_MIN_LETTERS long
# ("Kina" / "Kino" is two bands). Never applied unattended.
SONG_REQUEST_CHANNEL_SPELLING_MIN_SIMILARITY = 0.8
SONG_REQUEST_CHANNEL_SPELLING_MIN_LETTERS = 6

# When the database knows neither the request's artist nor its title as an
# artist, the review asks MusicBrainz (check_spelling(), cached) whether the
# two are swapped ("Moya" / "Godspeed You! Black Emperor") or the title
# starts with the artist ("Behnam37" / "Sylvie Vartan L'amour c'est comme
# une cigarette"): a suggestion only when its recording is this alike (0-1)
# on both the artist and the title. Never applied unattended.
SONG_REQUEST_MUSICBRAINZ_MIN_SIMILARITY = 0.9
# ... asked for one case at a time, right before it's shown, with at most
# this many lookups MusicBrainz must answer (cached ones free): rate-limited
# and retried on 503s, 24 requests asked up front took ~12 minutes (2026-11-26)
SONG_REQUEST_MUSICBRAINZ_MAX_LOOKUPS = 4

# An artist a YouTube description credits that the database doesn't know is
# tried as several known artists side by side ("Fisz Emade Tworzywo" ->
# Fisz / Emade / Tworzywo Sztuczne) only up to this many words.
SONG_REQUEST_CREDIT_SPLIT_MAX_WORDS = 6

# A file nothing else found a song for is offered up to this many of the
# closest songs by score (LocalSongMatcher.match_score(): title, and the
# artist when the file has one), if they score at least the "Closest songs:
# minimum score" setting (Settings, persisted with the auto-accept one).
FILE_BEST_GUESSES_MAX = 3
# Pairing a file with a video of the YouTube playlist by hand: only this many
# of the most alike unpaired videos are listed (plus a search). A list taller
# than the terminal makes questionary draw its hidden part as blank lines.
FILE_PAIR_VIDEO_CHOICES_MAX = 10
DEFAULT_BEST_GUESS_MIN_SCORE = 0.6
BEST_GUESS_MIN_SCORE_RANGE = (0.3, 0.95)
# A suggestion (similar song, a song sharing the title, a closest song) whose
# score reaches this is taken without asking - when it's the only one that
# does - and listed after matching (a file with no artist: see
# NAMELESS_AUTO_ACCEPT_*). Settings -> "Closest songs: auto-accept score";
# 1 = always ask.
DEFAULT_CLOSEST_AUTO_ACCEPT_SCORE = 0.99
# A file with no artist is scored on its title alone, so it's auto-accepted
# only for the one song with its title, and only when the title (core) is
# distinctive enough: "Dragostea Din Tei (Numa Numa) (Medieval Cover)" yes,
# "Intro" or "Ocean Drive" never.
NAMELESS_AUTO_ACCEPT_MIN_WORDS = 3
NAMELESS_AUTO_ACCEPT_MIN_CHARS = 15
CLOSEST_AUTO_ACCEPT_SCORE_RANGE = (0.8, 1.0)
# Weight of the title in match_score() when the file has an artist (the
# artist's similarity gets the rest): a wrong artist spelling matters less
# than a different title.
FILE_MATCH_SCORE_TITLE_WEIGHT = 0.65

TITLE_AMPERSAND_WORDS = frozenset({"and", "und", "et", "i", "y", "n"})

# Finding duplicate songs (utils/database/song_duplicates.py): bracketed
# annotations that, besides TITLE_JUNK_SUFFIXES and featured-artist credits,
# don't make a song of their own ("Sorcererz (Visualiser)" is "Sorcererz").
# Only used to *propose* duplicates, never to rename anything.
DUPLICATE_TITLE_EXTRA_JUNK = frozenset({"visualiser", "visualizer", "official visualiser", "official visualizer",
                                        "teledysk", "oficjalny teledysk", "lyrics", "audio"})
# Upload words left in capitals at the end of a requested title written
# otherwise ("Czôrné pòdniebienié WIDEO", "Czarne i białe NOWOŚĆ", 2026-12-23):
# cut only to find the song (song_request_readings.title_without_request_junk()).
# Not in the lists above, which clean stored titles too
REQUEST_TITLE_UPPERCASE_JUNK = ("WIDEO", "NOWOŚĆ")
# Words naming a version: a proposed duplicate whose titles differ in them is
# left unticked in the review ("Spider and the Fly" / "... (acoustic)"). Normalized
# words; besides English and Polish those of version_names' languages that are no
# song's title on their own (not "концерт").
DUPLICATE_VERSION_WORDS = frozenset({"remix", "mix", "live", "acoustic", "akustycznie", "cover", "version",
                                     "edit", "dub", "rework", "instrumental", "karaoke", "remaster", "remastered",
                                     "demo", "unplugged", "extended", "radio", "orchestral", "piano",
                                     "wersja", "arrangement", "aranzacja",
                                     "akustine", "versija", "gyvai", "aranzuote",  # Lithuanian
                                     "наживо", "акустична", "версія",  # Ukrainian
                                     "акустическая", "версия",  # Russian
                                     "uzivo", "akusticna", "verzija",  # Serbian / Croatian
                                     "akusticka", "verze", "verzia",  # Czech / Slovak
                                     "akustik", "fassung"})  # German

# Download sites put their name into files and tags ("y2meta.com - ...",
# "(greenmp3.com)", "- dscom.it"): a word ending in one of these is dropped
# before a file name is split into artist and title, and from tags.
SITE_NAME_TLDS = ("com", "net", "org", "info", "biz", "io", "it", "pl", "ru")
# ... and the words listed in this file (src/config/), one per line
FILE_NAME_JUNK_FILE = "file_name_junk.txt"

TITLE_JUNK_SUFFIXES = [
    "official music video",
    "official lyric video",
    "official video",
    "official audio",
    "music video",
    "lyric video",
    "full lyrics video",  # a whole title: stays, not "Full"
    "lyrics video",
    "video clip",
    "videoclip",
    # Written as one word, e.g. Cody Lee's "...Green Onion(MusicVideo)"
    "musicvideo",
    # Real cases: "‘You & Me’ DANCE PERFORMANCE VIDEO", "‘뛰어(JUMP)’ M/V"
    "dance performance video",
    "performance video",
    "m/v",
    "full song",
    # An anime's or a game's theme named by its place in the show (real case:
    # "Cowboy Bebop - The Real Folk Blues ending theme")
    "opening theme",
    "ending theme",
    "opening song",
    "ending song",
    # Polish labels' audio-only upload (real case: "Granderinio - Buhurtowe
    # Love (Oficjalny Odsłuch)")
    "oficjalny odsłuch",
    # ... and their clip's (real case: "Zanim pójdę - oficjalne video", 2026-12-25)
    "oficjalne video",
    "oficjalne wideo",
    "oficjalny teledysk",
    "oficjalny klip",
    # A lyrics upload named outside a bracket (real case: a Leina Radio request
    # "Dream Theater - Disappear + Lyrics"). Never a bare "lyrics", which a
    # title may end with; no catalog title held "lyric" when these came in
    "+ lyrics",
    "with lyrics",
    "w lyrics",
    "w/ lyrics",
    # Upload quality tags, left at the end once everything else is cut
    # (real case: "MADUAR - Do It HD")
    "hd",
    "hq",
    "4k",
]

# Japanese uploads' word for a music video / a promotion video after an
# "<Artist>「<Title>」" title ("嘘とカメレオン「されど奇術師は賽を振る」MV",
# 2026-12-17) - only there (import_from_playlist.split_corner_bracket_credit()),
# not in TITLE_JUNK_SUFFIXES: a title of the catalog may end with the word
CORNER_BRACKET_TAIL_JUNK = ("mv", "pv")
# ... while a standalone upper-case "MV" ends a request's or an upload's title
# anywhere ("John Park(존박) _ Falling MV", 1theK's upload, 2026-12-18): matched
# case-sensitively (sanitize.text.strip_trailing_junk_suffix()); no catalog
# title ended in "mv" / "pv" in any case then
TITLE_JUNK_UPPERCASE_SUFFIXES = ("MV",)

# A subtitled / sing-along lyrics upload's annotation ("English Sub & Singable
# Lyrics", "Eng Subs", "with English subtitles"): a song request's reading whose
# title is only these words, with at least one marker word among them, has no
# title (real case 2026-12-09: "[ Fatal Frame 2 ] Chou - Amano Tsukiko - English
# Sub & Singable Lyrics" read as Amano Tsukiko / "English Sub & Singable
# Lyrics"). A bare "Lyrics" has no marker word and stays a title (see above).
# Normalized words; only for that check, never to rename anything.
SUBTITLE_UPLOAD_MARKER_WORDS = frozenset({
    "sub", "subs", "subbed", "subtitle", "subtitles", "subtitled", "singable", "romaji", "romanized",
    "romanised", "translation", "translated", "napisy", "napisami", "traducao", "traduccion", "legendado",
    "subtitulado", "subtitulada",
})
# ... the language words among them, which may also stand alone before such an
# annotation ("The Hammer Has Fallen PL (polskie napisy)") or in a bracket
# Leina Radio cut ("The Hammer Has Fallen PL (polskie", 2026-12-19)
SUBTITLE_LANGUAGE_WORDS = frozenset({
    "eng", "english", "polish", "pl", "esp", "spanish", "jp", "jpn", "japanese", "polskimi", "polskie", "pol",
    "pt", "br", "espanol", "portugues",
})
# Words saying that what follows a title's " - " is about the upload, not another
# title (import_engine.dashed_title()): "Hora Din Moldova - Official Video". Normalized
UPLOAD_TAIL_WORDS = SUBTITLE_UPLOAD_MARKER_WORDS | frozenset({
    "official", "officiel", "oficial", "oficjalny", "oficjalne", "video", "videoclip", "videoklip", "clip", "klip",
    "teledysk", "lyric", "lyrics", "audio", "hd", "hq", "4k", "visualizer", "visualiser", "soundtrack", "ost",
    "promo",
})
SUBTITLE_UPLOAD_WORDS = SUBTITLE_UPLOAD_MARKER_WORDS | SUBTITLE_LANGUAGE_WORDS | frozenset({
    "kanji", "cc", "full", "lyrics", "lyric", "video", "official", "with", "and", "in", "plus", "z",
    "e", "y", "clip",
})


# ==================== Name cleanup (utils/common/sanitize/) ====================

# Settings -> "Name cleanup": which cleanup steps are on, each for every
# source at once, as {"steps": {step name: true/false}} - only what differs
# from the steps' defaults is stored (utils/common/sanitize/settings.py)
SANITIZE_CONFIG_FILE = PROJECT_ROOT / "sanitize_config.json"

# "<Name> - Topic" channels whose name is NOT an artist: YouTube files an
# auto-generated upload under one of these when it couldn't attach the
# track to a real artist channel (real case: "Release - Topic" carrying
# "Mind Me" by Oordaya and "Slide" by Frankie Cosmos). Matched
# case-insensitively against the channel name minus " - Topic".
GENERIC_TOPIC_CHANNELS = {"release", "various artists"}

# Record labels' YouTube channels (normalize()d names), never a song's artist:
# a song request carrying one as its artist is read from the video's title
# instead (song_request_readings.is_label_channel(), which also takes any
# "... Records" / "... Entertainment" channel; 2026-12-11: earMUSIC)
RECORD_LABEL_CHANNELS = {
    "earmusic", "nuclear blast", "century media", "napalm", "spinefarm", "metal blade", "roadrunner",
    "epitaph", "sumerian", "fueled by ramen", "rhino", "sony music", "universal music", "warner music",
    "monstercat", "ncs", "nocopyrightsounds", "armada music", "ultra music", "mystic production", "kayax",
}

# Channels titling their uploads "<Title> - <Artist>" (real case: favelamarek's
# game soundtracks, "Lights Go Down - Zeds Dead & Jauz (FIFA 20 Volta
# Soundtrack)"). Only a spaced " - " is read that way: the same channel's older
# uploads are "<Artist>- <Title>" ("Tom Misch- Good To Be Home"). A rare
# upload in the usual order is still caught by the artist/title swap check.
# Matched case-insensitively against the exact channel name.
TITLE_FIRST_CHANNELS = {"favelamarek"}

# What a CD ripper writes into an mp3's tags for a disc it didn't recognise
# (real case: "Ørganek - Wiosna.mp3" tagged "Nieznany wykonawca" - "Ścieżka 15",
# album "Nieznany album (2018-09-10 12:31:53)"). Such a tag counts as missing,
# so the file name is read. Only for tags: elsewhere "Track 5" may be a title.
# Matched whole and case-insensitively; a title is the word plus a number, an
# album may end in a bracket (the rip's date)
PLACEHOLDER_TAG_ARTISTS = {"nieznany wykonawca", "unknown artist"}
PLACEHOLDER_TAG_ALBUMS = ("nieznany album", "unknown album")
PLACEHOLDER_TAG_TITLE_WORDS = ("ścieżka", "sciezka", "utwór", "utwor", "track")

# "Zespół <Name>" is a channel's way of saying the band <Name> ("Zespół Hurt"),
# but the first word after it can make "Zespół" part of the name: "Zespół
# Pieśni i Tańca Śląsk". Matched case-insensitively.
BAND_WORD_NAME_CONTINUATIONS = {
    "pieśni", "piesni", "tańca", "tanca", "muzyki", "wokalny", "instrumentalny", "kameralny",
    "ludowy", "regionalny", "folklorystyczny", "reprezentacyjny",
}

# Settings -> "Name cleanup": switch -> (group, menu label, what it does), in
# the order the steps run and are shown (sanitize.SWITCHES)
SANITIZE_SWITCH_LABELS = {
    "html_entities": ("Characters", "HTML entities",
                      "'&amp;' -> '&', '&#39;' -> \"'\" (web pages and some tags write characters so)."),
    "encoding": ("Characters", "Incorrectly encoded characters",
                 "'Ma³pa' -> 'Małpa' (Polish read with the wrong code page), 'a' + a separate accent -> 'á' "
                 "(looks the same, but searches miss it)."),
    "file_names_in_titles": ("Characters", "File names in titles",
                             "'pejzaz_bez_ciebie.mpg' -> 'Pejzaz Bez Ciebie', 'safri_duo' -> 'Safri Duo', "
                             "'do you remember me.mp3' -> 'do you remember me'."),
    "lookalike_letters": ("Characters", "Look-alike letters",
                          "'Вjörk' -> 'Björk': a Cyrillic letter in a Latin word, or the other way round. "
                          "In Clean names offered in a list to tick."),
    "projects": ("What the title says (kept with the song before it's cut)", "Projects",
                 "'Boys (Like a Version)' -> 'Boys', marked as that project's recording, by the dictionary in "
                 "Manage database -> Projects. There also offered for stored songs in a list to tick."),
    "covers": ("What the title says (kept with the song before it's cut)", "Covers",
               "'Creep (Radiohead cover)' -> 'Creep', marked as a cover of Radiohead. "
               "In Manage database -> Find covers offered for stored songs in a list to tick."),
    "featured_artists": ("What the title says (kept with the song before it's cut)", "Featured artists",
                         "'Song ft. X' -> 'Song', X credited as a featured artist. "
                         "In Clean names offered in a list to tick."),
    "year_in_title": ("What the title says (kept with the song before it's cut)", "Year in the title",
                      "'Legenda (1991)', 'Lumea Viseaza - 2002' -> the year taken off the title; it's offered "
                      "when looking up years, never saved without you."),
    "artist_in_title": ("What the title says (kept with the song before it's cut)", "The artist repeated in the title",
                        "'Lynyrd Skynyrd - Free Bird' -> 'Free Bird', 'Hard Times (Paramore)' -> 'Hard Times', "
                        "'A & B - Song' by 'A' -> 'Song' by 'A & B'; "
                        "only at the start or in a bracket, never 'White Queen'."),
    "site_names": ("Removing", "Download-site names",
                   "'y2meta.com - ', '(greenmp3.com)', 'Y2Mate.is', Y2Mate's '-<id>-160k-<time>'."),
    "topic_channels": ("Removing", "YouTube's ' - Topic' after an artist",
                       "'Igo - Topic' -> 'Igo' (a channel's name in a downloaded file's tags); "
                       "'Release - Topic' stays, 'Release' being no artist."),
    "band_word": ("Removing", "'Zespół' before an artist",
                  "'Zespół Hurt' -> 'Hurt' (a YouTube channel's name); 'Zespół Pieśni i Tańca Śląsk' stays."),
    "junk_in_titles": ("Removing", "Junk in titles",
                       "'(Official Video)', '(Visualiser)', '(Remastered)', '(prod. Rumak)', 'Lyric Video', 'HD', "
                       "'| Label', '#hashtags', ' -2021 Remastered-'. A bracket naming a version ('(Live at ...)', '(Remix)') "
                       "always stays."),
    "quote_marks": ("Removing", "Quote marks around a title",
                    "'“Golden”' -> 'Golden', \"'Hydrogen'\" -> 'Hydrogen'; quotes inside a title stay "
                    "('Take The \"A\" Train', \"Rock 'n' Roll\")."),
    "spaces": ("Tidying", "Invisible characters and extra spaces",
               "zero-width spaces, spaces at the ends or doubled, a separator left at the end "
               "('Da li želiš_', '... - Piano Solo -')."),
}
