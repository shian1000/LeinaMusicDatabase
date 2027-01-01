# Leina Radio's requests (the inbox)

Scope: `src/utils/database/inbox_*.py`: reading, checking, reviewing and automatically settling them.
The short index of every module is `AGENTS.md` → Module map.

## `inbox_requests.py` - the inbox and dead links

`inbox_requests.py` reads that inbox and settles dead YouTube link reports (an answer reaches
`decisions.json` only when the music session holding its change commits: `save_decision(...,
session)`, so a failed commit leaves the case open; ids in a phone file are checked to be numbers;
`check_link_cases()` keeps every checked video's YouTube title and channel - the snippet of its one
`videos_exist_via_api(details=)` call - in the case's `videos` and `auto_checks.json`, shown next
to every link in the review, and read by `link_facts()` for our search's video too, which Leina
Radio sent nothing about; a search yt-dlp didn't answer is the case's `search_failed`, never
"found nothing", and isn't saved, so the next pass searches again; it doesn't commit - the review's
`_check()` and the pass do right after it, `mdcli requests list` rolls back, and `mark_checked_videos()`
saves the bad videos of its checks when `answer` reuses them);

## Where the code is

One flow for the menu, mdcli and the automatic pass, whatever the kind of request:

- Reading: each `inbox_*.py` describes its table(s) as `_RequestTable`s and `inbox_requests._read_tables()`
  reads them. Kinds asked about by names share `NamedRequestCase` (`pending`, `latest`, `sources`, `decide()`).
- Asking: `inbox_request_review.request_cases()` yields every case in the one order (dead links, found
  links, field corrections, albums, songs); the menu and `agent_cli/request_review.py` both walk it.
- Song requests: `RequestLookups(session, matcher)` holds the catalog's indexes (matcher, titles,
  artist names, MusicBrainz), built once per run and handed on - building them is the slow part.

Song requests are split by what the code decides:

| Module (`src/utils/database/`) | Decides |
| --- | --- |
| `inbox_song_requests.py` | collecting, settling, `RequestLookups`, `VideoCheck`, marking as added |
| `song_request_case.py` | `SongRequestCase` and the small text rules every other one needs |
| `song_request_readings.py` | which artist and title a request means; `video_readings()` lists the steps |
| `song_request_songs.py` | which song of music.db it may be |
| `song_request_musicbrainz.py` | what MusicBrainz suggests |
| `song_request_facts.py` | the facts the owner's automatic rules look at |
| `song_request_rejections.py` | rejecting and reopening |

The later ones import the earlier ones, never the other way. A test that replaces a function patches
it in the module that *calls* it.

## `inbox_field_corrections.py`, `inbox_found_links.py`, `inbox_song_requests.py`

`inbox_field_corrections.py` does the same for the phone's field corrections (title, year, an
artist's origin, an album's title, a YouTube link or music video set by hand, ...; the song's
artist, `songs.artist_id`, comes as a name and credits only that song to the artist of that name
via `set_primary_artist()`, never renaming the shared row; a cover's `covered_artist_id` comes the
same way, by name, and `covered_title` as text, both through `covers.py`; `version_kind` before `version_label`, through
`versions.correct_version_kind()`; an `artists.name` rename to a name not
resembling the old one is offered as crediting only its song first, and never saved by the
automatic pass), `inbox_found_links.py` for links the phone found for
songs without one (grouped and decided with the dead links' `group_link_reports()` /
`set_link_decision()` / `record_link_decision()` - a new kind of link report reuses them), and `inbox_song_requests.py` for songs the phone played that music.db doesn't
have (`song_requests`): added automatically only by a rule of the owner's for
`song_request` (owner's choice 2026-11-13, ending "never automatically";
`song_request_facts()`, the import run unattended; MusicBrainz unreachable = its facts None) - else the owner adds them (the review
may suggest a swap or split MusicBrainz knows, `musicbrainz_suggestion()` - before it the video's channel name for an artist only stylised from it (not the channel of one artist of a joint credit), `suggest_from_channel_spelling()` -, asked per case right
before it's shown, never the pass; a rejection is undone by its menu's "Reopen rejected
requests", `reopen_rejected_requests()`; through
`run_import_batch()`; a "ft. X" / "(feat. X)" in the title becomes the metadata's `feat_artists`, which
`create_song_entry()` credits as feat - as for the mp3 / YouTube imports, see `sanitize`'s
`feat_to_credits`, "ft. A and B" as two guests when they're known artists, `split_joined_feat_names()`;
a request that may be a song nothing settled is offered as it first, `possible_song()` / `settle_as_song()`
(also read loosely as the import's similar-song question reads it, `_loosely_named_song()`: a similar title,
upload junk after it, a known artist named in the title, a bracket as a Latin title, a live performance's
studio song - never an edit / remix / acoustic one's -, an uploader's distinctive title only one song has;
last, `named_artist_song()`: a known artist and one of their titles named anywhere in the request,
each title a whole piece between separators, `_title_chunk_keys()` - "Mafia 2: Held for Questioning -
Farrell ''Rusty'' Draper", "Paulina by No Doubt", "Renegade Styx with lyrics", a soundtrack / radio artist's
unique title; the video's title and an artist's "- Topic" / own-name channel only right before the case is
shown, `offer_named_song()`, as a real title needs no video data. A song the video names another
performer beside isn't pre-selected, `another_artist_named()` → `case.possible_doubt` (`possible_doubt()`:
also the studio song of a request naming a live version, and an uploader reading's song when the unknown
artist looks real - its Topic / VEVO channel, a video title "<artist> - ", MusicBrainz, `_performer_named()`;
Rick Astley got The Black Keys' song, 2026-12-18; never a known artist's name that is a whole " / " piece
of a title another piece of which is the song's - "Štefan / Stephen / Штефан", `_slash_title_pieces()` -,
nor one opening what the request's artist field adds after the song's artist with words naming nobody -
"Held Gothic Hip Hop", a series, `_artist_descriptor()`; 2026-12-19;
nor the original's artist a cover credit names, when that artist has a song of the title too -
"Goodbye Horses (Q Lazzarus Cover)", `_covered_artists_of_title()` -, nor for the first name of the artist of the one
song so titled, an artist the database doesn't know by it alone - "Ania" / Ania Dąbrowska, `_artists_first_name()`; 2026-12-23); of songs it names equally well, the
requested artist's cover of every other one's artist wins ("Daft Punk | Something About Us | Pomplamoose",
`_requested_performers_cover()`), a cover credit's joined artists ("Daft Punk & Pharrell Williams Cover") each
count as the original's; a cover request by a known artist is also offered that artist's one cover whose
distinctive title stands in it ("If Pumped Up Kicks was an 80s song... (Synthwave Cover)",
`performers_cover_inside()`; also with the video's channel as the performer, before the original is
offered: ABBA's "… Cover in Attic Greek" on "the_miracle_aligner"); a title saying only what the upload is
("videoklip", "Polish song about the war…") offers the one song titled as the artist part
(`_song_titled_as_artist()`), and a game's or compilation's upload `… | Artist - "Title"` suggests what it
credits after the pipe (`pipe_title_suggestion()`; 2026-12-22); `title_without_request_junk()` also cuts "WIDEO" / "NOWOŚĆ" in capitals after a title that isn't
(`REQUEST_TITLE_UPPERCASE_JUNK`, apart from the junk lists that clean stored titles) and a subtitled upload's tail ("PL
(polskie napisy)", a bracket Leina Radio cut: "PL (polskie", `_without_subtitle_tail()`)), and readings with a
number or a lone title word for an artist are dropped, `drop_implausible_readings()`; 2026-12-11's
100-song playlist: 39 → 82 settled or offered; a request saying "cover" also names the artist's one cover
of another artist named there. Also `_resembling_artist_song()`: the one song of the title whose artist
the requested name starts / is started by ("Elijah N" / "Elijah"; never pre-selected, owner 2026-12-17: "Queen" / Queen Latifah), is one of its joined
artists ("Vanic x K.Flay" / Zella Day's with K.Flay) or is a typo apart ("Meja" / "Maja", the title too,
`TitleIndex.resembling()`), none of them pre-selected but the very title by "<artist> (Oficial)" or by a request
naming every artist of a song of several, `_surely_its_artist()` (still a doubt when the video's title names a version); and, right before the case is shown, a request
with no artist (" - Topic") is the one song of its title crediting every artist of its video's
"Provided to YouTube" line, by surname too, `described_song()` - 2026-12-16; `named_artist_song()`
also reads the YouTube Music credit, `artists` / `track` - "Группа крови" on the band's own channel
"Группа КИНО" -, artist names in Latin letters (`matching_key()`, "N.R.M." / "Н.Р.М."), without a leading
"The" (6+ letters) and a joined name's parts in any order (`ArtistNames`), and a stored title by each part
of "<title> - <translation>", bracketed when nothing else is left ("? (Fragezeichen)") or in the other
alphabet ("Minsk-Mensk" / "Мінск-Менск") or without its brackets' signs ("특 S-Class" / "특 (S-Class)"), `_title_phrases()` - 2026-12-18);
a reading that cut a known artist out of a title MusicBrainz has as asked ("Mountain" / "Mississippi Queen")
isn't pre-selected, `doubt_title_split()` → `case.reading_doubt`, and a record label's channel
(`RECORD_LABEL_CHANNELS`, "... Records") is never read as the artist, `is_label_channel()`;
the pass never adds an unknown artist's title another artist has unless the taking rule names
`same_title_other_artist`; runbook → "Checked on a 59-song request of 2026-12-02" and "... of 2026-12-03";
a request as long as a mix (or titled a mix and 10 min+) is offered "as a full album / mix", `full_album_offer()` → the entry's
`full_album` → `songs.kind`; an artist "A feat. B" is looked up as A's song crediting B before any artist
is made, `import_engine.find_song_of_main_artist()` - sanitize never splits an artist field,
the split review does), skips or rejects them; a rejected one goes to music.db's
`rejected_song_requests` (migration 0015), which the phone reads so it doesn't ask again; one
found in the database or added goes to `settled_song_requests` (migration 0024, with the song's
id, `record_settled_request()`; a trigger keeps `song_id` current), so the phone recognises its
track as that song when nothing else connects them, and a later request matching a row (names,
video or Spotify track as sent) is that song without matching ([handoff](../handoffs/settled-song-requests-for-musicdatabaseapp.md);
backfilled once from `Inbox/processed/` at the start the migration lands). The trigger drops a
deleted song's rows, and Leina Radio asks for a song only once, so a requested song deleted
plainly is outside the database on the phone for good: the delete dialog offers rejecting its
requests with it (`reject_settled_requests()`, through `reject_song_request()`). All cases' videos are asked of the Data API
at once before anything reads them (`ask_api_about_videos()`: title, channel, description and the
"Provided to YouTube" credit; yt-dlp, ~3 s a video, only for one it doesn't list or without the API).
A reading that only guesses an artist inside the title is dropped when the video's own title starts
"<asked artist> - " (`guessed_against_video()`: "Gladys Knight & The Pips" / "Midnight Train to Georgia"
was offered as "The Midnight" - 2026-12-23), except for a game or soundtrack as the artist. The API can't
say that a video plays, so that stays yt-dlp's: the pass saves a request's
video on the song it already is only if yt-dlp doesn't find it unplayable (`collect_song_request_cases(...,
video_check=VideoCheck())`, `_playable_links()`; one that doesn't play goes to `bad_youtube_videos`, the
request still settled - PocketMonstersMusic's "UNPLAYABLE" uploads became six songs' links, 2026-12-11;
tests answer "unknown", conftest's `no_request_video_playability`; the review's "It is #id already"
and every import of a request - review or pass - check it too, `unplayable_videos()`: `metadata()` then
carries no such link - bFeBa0ly4EA, "Video unavailable", became a song's link through the review,
2026-12-18). Before an import the videos are asked `VIDEO_CHECK_WORKERS` at once (`VideoCheck.ask_all()`;
after `VIDEO_CHECK_MAX_UNKNOWN` without an answer the rest go one by one). And "Resolve new
requests" ends with the requests `decisions.json` has as added whose song is gone since
(`deleted_song_requests()`, only reject / skip, never the automatic pass; runbook → "Deleting a
requested song"). Videos found bad (gone, unplayable, or wrong for a song) are remembered in
music.db's `bad_youtube_videos` (migration 0010, `inbox_requests.mark_bad_videos()`), so a later
request naming one is turned down without asking YouTube again, and the phone, which reads the
table, stops using them. A trigger on `song_id_changes` keeps its `song_id` current.

**A match by names that isn't sure goes to the owner** - `song_in_database()` settles a request by a
known video or its names; `_unsure_match()` holds one the names reach only loosely (the matcher drops
every bracket and looks a joined artist up by its first name, right for files): only the stored title has
a bracket saying something (not junk, a guest, a year, the release), the request credits a main or guest
artist the song doesn't (named only by the video's description, which lists co-writers: offered with no doubt,
"Resist and Disorder"), or - only when artist and title aren't the very same - the length is
`SONG_REQUEST_FAR_LENGTH_RATIO` off every known one of the song (videos, library files). It becomes
`case.possible`, not pre-selected, and nothing is added or settled by itself. Why: "When we split up"
was settled as the street take "... (Vilnius Temperature (-9 °C)", "MIUOSH, SMOLIK, NOSPR - Wizje" as
Miuosh's with others (2026-12-24). Of ~910 past requests found by names it holds 13, 10 of them for an
artist our song merely lacks as a credit. The length never counts alone (clips, radio edits):
with their own videos left out, loosely named right requests were up to 0.25 off, the one wrong 0.33, and
right ones of the very same names up to 0.36. A request
settled wrongly already is moved with `mdcli requests repoint`; a settled row wins over the video's song.

**Library files** - `library_file_song()` (`song_request_songs.py`), after every other way of finding
the song: the request is offered the song of a library file as long as it (1 s either way) whose name,
tags or song are named in it word for word, or, for an uploader's request, whose title is the same.
Many library mp3s are rips of the videos asked for: 17 of the 18 requests of 2026-12-22 were, 10 of
them offered nothing ("Dante2Sparda" / "X/1999 eX dream (opening theme song)"). Over 666 past requests:
228 right, 24 others - mostly a live / remix file stored as the plain song, which `possible_doubt()`
keeps from being pre-selected. Only offered, never settled; it holds the automatic adding back
(`case.possible`). `RequestLookups.files` reads files.db once per run.
A request naming a version isn't offered the plain song, unless its file's name or tag names that kind
("Stressed Out (Tomsize Remix)" was offered the original, as long; 2026-12-25). The other way round,
`_credited_title_song()` offers a plain title no remix or edit ("Sing Me to Sleep") - only a live or an
extended recording, doubted. A request whose title says it is a cover is only a song that is one, marked or
titled so (Stantough's "[Medieval Style Cover]" had Shakira's own song pre-selected, 2026-12-29).
Since 2026-12-23 also a file whose song is titled as the request's unknown *artist* ("World Of Sloth" /
"SMT if... (PSX OST)"), and a number counts apart from its letters ("72go" = "72 - go"). `recording_as_long()`
then swaps an offered plain song for the one of the same artist and title whose file is as long as the
request - a version only when the request says a word of its marker, and never a version for the plain song:
without those two rules it spoiled 10 right offers of 1067 past requests, with them none (4 better).
A song's own longer mix ("Chillin' (Original Extended Mix)", `_is_own_long_mix()`, nobody's name in the
marker) is offered as the plain song, never pre-selected.

A title ending "ft. <known artist>" isn't read as "<title> <artist>" (`_artist_at_end()`): "Luis Fonsi" /
"Despacito ft. Daddy Yankee" had "Daddy Yankee" / "Despacito ft." pre-selected (2026-12-22). Nor one whose rest
is part of the request's artist: "Crash Twinsanity Soundtrack" / "Twinsanity Island" isn't ISLAND's (2026-12-25).
Nor a name but for its "The" unless after "by" ("The Blarney Pilgrim" / The Pilgrim), nor "<word> by <word>"
unless the artist has that song ("Nordisch by Nature" / Nature, 2026-12-29).
`guessed_against_video()` covers that reading too ("Tom Grennan" / "Don't Break the Heart" was offered as Heart's), but
not a credit in a bracket or after "by" ("... Mashup by Creador"), right in settled requests whose video starts with
the asked artist. A title split at its dash whose second part names a film's music, or whose artist field is in quotes,
has its title in the artist field, when the first part is a known artist: "03 I Never Woke Up In Handcuffs Before" /
"Hans Zimmer - Sherlock Holmes Score". Not for every unknown artist field before a known artist: "Fifa 2000
Soundtrack" / "Gay Dad - Joy!" and "KARAOKE" / "Łzy - Narcyz się nazywam" are read right. No split at a colon before
upload words ("Narwhals : animated music video", 2026-12-27).

More rules of 2026-12-25: a stored version ("Extended 12'' Version") the request doesn't name isn't pre-selected
(`possible_doubt()`, the other way round of `_names_another_version()`); a channel's glued name ("DaveStewart") is no
spelling of a spaced one; "Oxygene, Pt. 4" is offered "Oxygène (Part 4)" (`_part_key()`), never settled as it.
"Thriller - Wanna Be Startin' Somethin'": the part after the last dash is the title first, the part before only when
the rest is about the upload (`import_engine.dashed_title()`).

Readings and offers of the same day, after five requests were offered nothing (`song_request_readings.py`,
`song_request_songs.py`):
- "<title> - oficjalne video" and its like are junk suffixes (`TITLE_JUNK_SUFFIXES`), so Clean names cuts them too;
- a channel "<artist> TV" is that artist only when the video's title starts "<artist> - " (`tv_channel_suggestion()`):
  "TV" also ends labels' and real names, so `channel_base_name()` keeps it;
- "Behind Blue Eyes - Limp Bizkit" in the *artist*, with a title only describing the upload ("Tradução PT-BR e
  Clip."): split when exactly one side is a known artist (`artist_field_reading()`);
- "na żywo" before a live bracket is the marker said twice: "Wizje na Żywo (Live)" is offered "Wizje", with
  the doubt about a live version. "Live" itself may be a title's word and stays;
- the video's whole title being that of exactly one song, 3 words and 12 characters or more, whoever is asked for
  (`video_titled_song()`: "SNK" / "KOF XIV"). Only from data the run has already, only offered.

Rules of 2026-12-26: a song that may be (`case.possible`) isn't pre-selected when it is a project's recording the
request doesn't name, or its nearest known length is over `SONG_REQUEST_DOUBTED_LENGTH_DIFF_S` off
(`_another_recording()`; "Jak dobrze" was offered Męskie Granie's). "Studio Version" is no doubt: it names the
original. `named_artist_song()` also tries the songs the named artists are only credited on, when their own give
nothing ("Kojey" / "Water with Mahalia & Swindle"); `video_titled_song()` forgives a leading "A" / "The". Left out on
purpose: a title that is only a part of the song's ("ПЕРЕМЕН!!!" - an other title does it) and a short title with
no artist ("Bad Apple!!", under `NAMELESS_AUTO_ACCEPT_MIN_WORDS`).

Also of 2026-12-26: a title that is a known artist's name isn't swapped with an unknown artist when it names a remix
or a guest in brackets ("Lucas & Steve" / "Perfect (feat. Haris) [LUM!X Remix]") or only a leading "The" tells it from
the name ("The Passenger (LaLaLa)" / Passenger) - `_swapped_artist_title()`. Any other bracket still allows the swap: of
~2000 settled requests "Lykke Li (La Vie d'Adèle)" and two more were right so, and the rule turned none of the right
swaps away. A title running on 3+ words past the song's is pre-selected only when one is an upload's word
(`UPLOAD_TAIL_WORDS`) or the song's version label, else doubted (`_title_tail()`): "Звезда" for "Звезда по имени
Солнце". Most such tails are harmless ("- Pokémon HeartGold/SoulSilver", "by Scott Joplin"), so the song is still offered.

Rules of 2026-12-31 (515 requests of the playlist import read again on a copy without the songs they added: 6 better, none worse):
- a video on the "- Topic" / VEVO channel of the request's artist (`on_own_channel()`) makes that artist a performer: a
  known artist's name guessed inside the title is no reading ("Dream Genie" by Lightning Bolt), and another artist's song
  found by its title alone is only offered (Eric Brown's "Hurt So Good" was pre-selected as Carly Rae Jepsen's);
- a channel named with letters more than the artist ("telecaparezza" / CAPAREZZA) is no spelling of the name;
- a remix is offered by its title and the names in its label, whoever is asked for (`_version_of_title()`);
- a title one or two upload words longer ("Albert Promo") is the song's; "ĄĘ" is the same artist's "Ą, ę", undoubted;
- ", Live Session" is a version marker as " - Live Session" is.
A plain title still isn't offered the artist's only remix of it (owner's rule).

Rules of 2027-01-01 (`overlooked_song()`, the last try of all, and `joined_title_song()`): the owner's batch of 644
requests had 17 songs already in the database, 6 of them offered nothing. Read again on the database from before it: 8 more
offers, 6 right (two of them duplicates nobody had noticed), 2 wrong and doubted, none of the old ones lost, 2 s in all.
- an artist's name run together inside the channel's ("KoolandthegangShow"), with exactly the title;
- a title with something else in brackets on both sides ("[Donkey Kong 2 OST] Stickerbrush Symphony");
- artist and title as the halves of one title also when the artist is known or only accents differ ("ROSÉ" / "Colored
  Boy"): offered, never settled;
- the song's whole title inside the request's and its length (file or video) within `SONG_REQUEST_SAME_LENGTH_DIFF_S`,
  whoever is asked for: always doubted. Two words or more: "Borderline" is two bands' of one length.
Left out on purpose: the title alone, whoever is asked for - 24 of its 29 offers were wrong (covers, common titles).

**A title naming no song** ("Official Soundtrack", "OST": `song_request_case.is_generic_title()`) with a video: the
video decides, never the names - in the case's key (`case_key()`, "song:<names>|<video>"), in the rows of
`rejected_song_requests` / `settled_song_requests` (`request_keys()`) and in the search for the song. Leina Radio has
the same rule (`isGenericTitle()`, `requestNameKey()`): change both. Decisions saved under the names alone are still
found (`_decision_keys()`).

## `inbox_auto.py` - the automatic pass

`inbox_auto.py` is the automatic pass: a
systemd user timer (`musicdatabase-inbox`, `auto_resolve_requests.py` at the repo root, installed
with the sharing service, waking every `INBOX_AUTO_TICK` and doing only what Settings →
"Automation"'s intervals make due - `utils/common/automation_settings.py`, so an interval never
needs a new unit) moves each readable file from `Inbox/new/` to `Inbox/valid/` (`read_new_requests()`, the only way on) and works from there. It replaces a dead link, or fills a missing one the phone
found, only when the phone's and our search agree and the video plays. It saves a correction only from a user with the
`apply_corrections` permission and when nothing conflicts. Each of those three is a built-in
rule of Settings → "Automation" (`constants.AUTOMATION_RULE_LABELS`, all on; a new one gets a
key there and a `_rule_off()` check at its place in the pass). The owner's own rules ("My
rules", `constants.AUTOMATION_QUESTIONS`: the three plus `song_request`) take a case by its
facts (`link_facts()`, `field_correction_facts()`, `song_request_facts()`, kept in
`auto_checks.json` and logged with the owner's answer) - except what a blocker stops
(`link_blocker()`, `field_correction_blocker()`: a value that can't be stored, a song or row
gone, an artist that can't be told apart, a merge, a bad or unchecked video; for a song to add,
an artist name several database artists go by, `import_engine.same_name_artists()` - which the
import itself always asks about, never picking one unattended), which no rule
overrides. A user's `add_songs` permission is only such a fact. The rest goes to `Inbox/review/` with
a note why. Lyrics timing (`lyrics_offsets`) is never reviewed: taken into lyrics.db
(`lyrics_offsets.py`, lyrics.db: [catalog-names-languages.md](catalog-names-languages.md)); recording trims and tracklists are taken by the built-in rule
`recording_trims` (`recording_trims.py`, `recording_tracklists.py`, [catalog-songs.md](catalog-songs.md)). Manage database → "Resolve new requests" (`utils/ui/inbox_request_review.py`) runs the
same pass, then asks about `review/`. Otherwise a phone's value never lands without review or a
rule the owner made. The
pass never runs while the app is open (`app_lock.py`: `main.py` holds an flock shared, the pass
needs it exclusive); an app starting during a run holds a second flock while it waits
(`.musicdatabase.waiting`), and the run's steps stop at their next song (`prompts.stop_requested()`,
`app_lock.app_waiting()`), as they do after Settings → "Automation"'s minutes per lookup step
(`prompts.time_limit()`; a run of 106 songs a step took 13-15 min every 15 min and the app
waited each time, 2026-11-13). mdcli waiting to write stops them too, but only inside
`prompts.making_way()` (the timer's steps, not mdcli's own run): `run_unattended_steps(make_way=)`
hands the lock over between two steps, everything saved, and reads the rows anew afterwards. The
lock isn't freed during each lookup on purpose: its late answer could overwrite what the other
writer saved (2027-01-01). A new long loop in a step asks `stop_requested()` per item. What it changed is printed at the next start (`Inbox/auto_report.json`), and
each timer run with its changes goes into `Inbox/automation_log.db` for the owner's MDB Portable
(`utils/database/automation_log.py` -> `musicdatabase_core/automation_log.py`, served by the
sharing server only, permission `view_automation`): a list item a rule took is a `prompts.Taken`
(step, text + rule, owner's rule, facts, item), its songs / album / artist read by
`automation_log.subject_of()` once its step is done (`settle()`, so added songs have ids) - an
item holding no Song / Album / Artist (directly, or as song / songs / album / artist / row) is
logged with its text only; a yes/no question names it with `ask_yes_no(subject=)`. A request
change's structured part rides in its `"log"` key, which `add_auto_report()` drops
([handoff](../handoffs/automation-log-for-musicdatabaseportable.md)).

**Answers from MDB Portable** (2026-12-31, permission `answer_requests`,
[handoff](../handoffs/requests-review-for-musicdatabaseportable.md)): the sharing server keeps the
prepared list and the queue in `Inbox/request_review.db` (`musicdatabase_core/request_review.py`),
`agent_cli/phone_review.py` applies the answers through mdcli's `apply_answers()`, before the timer's own pass (its rules
mustn't get to an answered case first) and after it; a pass going on stops for an answer or a list asked for as for the
app (`prompts.stopping_for()`: runs of 13-29 min followed each other after 46 added songs, 2026-12-31). `apply_answers()` and `list_cases()` take the lock themselves:
never call `process()` holding it. Answers that can ask the import something run one at a time - only
`followup()` records a `case_id`, so in a batch a question couldn't be tied to its case, and one
case's followups would answer another's. Until a phone has asked once the file doesn't exist and
nothing runs. `requests list` carries what the owner decides by: video lengths and descriptions,
a request's videos (`_add_facts()`).
Details: `docs/runbooks/database.md` → "Requests from the phone". The app also depends on the `songs` / `artists` /
`additional_song_artists` schema and on `songs.youtube_video_id`'s values (video id = linked,
`"N/A"` = confirmed no video, NULL/`""` = unknown, which the phone may search for itself) —
coordinate schema or sentinel changes with the app
([ADR-0003](../decisions/0003-phone-client-fills-gaps.md)). The service also lives outside
the repo, so record changes to it in `~/system-docs/README.md` too. Details: `docs/runbooks/database.md`.
