# String normalization & fuzzy matching (`src/utils/common/`)

**In this note:** the one
canonical `normalizer`, the three ordered fallback stages of `split_artist_title()` (used for mp3
filename parsing via `extract_unknown_data()`, and directly for YouTube video titles), the three
distinct `text_utils` similarity functions (and the `TypeError` from
confusing them), why artist-name matching uses `scaled_similarity_threshold()` for short
strings, and why a typo inside an artist name defeats the local fuzzy lookup (substring-only
candidates) and how `LocalSongMatcher.match_similar()` works around it, and why the duplicate-song
key keeps non-junk brackets (remixes and covers are songs of their own).

Scope: `normalizer.py` (canonicalising messy strings), `split_artist_title()` /
`extract_unknown_data()` in the same file (splitting "Artist - Title" text -
from a filename stem, or any other string), and the similarity helpers in
`text_utils.py` (comparing the canonicalised strings).

## One normalizer, extended — never a second one

`normalizer.py` is the **single, centralized** string-normalization
implementation: `normalize()` and `compare()`, handling diacritics, Unicode
scripts, apostrophes, and punctuation. `text_utils.normalize_text()` and other
call sites delegate to it.

Do not write a new ad-hoc normalize/compare function anywhere else — extend this
one.

## Cleaning before storing: `sanitize`

The decision and what was rejected: [ADR-0005](../decisions/0005-one-name-cleanup.md).

`normalize()` makes a comparison key and is never stored. What *is* stored -
an artist name, title or album after junk is taken off - goes through
`utils/common/sanitize/` (owner's plan, 2026-11-01: one place for every
cleanup, used by the imports, Clean names and Leina Radio's requests, with
Settings choosing the steps). Each cleanup is a named `Step` (its name is
its settings key: never rename one), run in one fixed order
(`RAW_ORDER` for a whole text before the artist/title split, `FIELD_ORDER`
for one field after; a step may be listed twice - the YouTube trailing
bracket check runs again after the plain phrases and the year are gone).
A source (`mp3`, `file_name`, `youtube`, `request`, `manual`, `stored`)
runs the steps that are on and work on what it has (below). Their first
defaults reproduced what each source did before the module existed, which
`tests/test_name_cleanup_characterization.py` pins ("Changed:" marks every
change made on purpose since) and `tests/test_sanitize` checks step by
step - so a new default is a behaviour change to decide on, not a
refactoring. Since 2026-11-01 (owner: one switch per step, the same
everywhere) every step is on everywhere it can run, each made safe for every
name first - measured on the catalog (6,373 songs) and the library's tags
(4,281 files): `artist_in_title` only at the start before a separator or a
quoted title (several artists heading a title, one of them the entry's, become
the entry's artist on import, `artist_credits.title_heading_artists()`: "ROSÉ &
Bruno Mars - APT." by "ROSÉ"; never in Clean names, the artist row is shared),
or alone in a bracket ("Lynyrd Skynyrd - Free Bird", "Hard
Times (Paramore)"; never "White Queen" by Queen, "Feng Suave EP" - 48 such
cuts before); `junk_marker_brackets` without the marker word "From"
("ДОБРОГО ВЕЧОРА (WHERE ARE YOU FROM?)", "(from “Chess”)") and, like
`junk_brackets_anywhere`, never a bracket naming a version
(`VERSION_MARKER_RE`: "(live at Le Bataclan, ... 1998)", "(Official
Acoustic Live Video)"); `file_name_artifacts` turns "_" into spaces only
between words of letters ("2_00", "#ВІЛЬНА_КАСА" stay), and an artist's
media extension stays ("oldmemory.mp3" is a name), only a title loses it;
`edge_separators` is `sanitize.text.trim_dangling_separator()` - a "_" or a
spaced dash left at the end ("Da li želiš_", "... - Piano Solo -"), not a
styled "- I m p u l s i o n -", "暁月夜-アカツキヅクヨ-" or ":/" - and
`site_names` changes only a name holding a site (`has_site_name()`), taking the brackets only when the site
is all there is in them ("(VK.com acoustic sessions)" lost its opening one, 2026-12-25). Left alone on
purpose: a bare year at the end ("Lambada 1989" - 46 catalog titles end so, "Miami 1999"), a bare "Video"
("Rodox Video") and "(PL)", which may tell a language version apart. The
steps that take something out (`pipe_suffix`, `junk_brackets_anywhere`,
`hashtags`, `media_extension`) leave a name alone when there is nothing to
take out, since their functions collapse every whitespace - two spaces are
where a file name "Artist  Title" is split, an ideographic space belongs to
"ｚｂｉｇｎｉｅｗ\u3000ｓｔｏｎｏｇａ"; a video title's runs of spaces are made
one by `build_metadata_from_item()` itself, a rule of splitting a video
title, not a step. Bugs the measuring found, fixed: hashtags only at the end
and starting with a letter ("Funk #49"; "Artist - #ВІЛЬНА_КАСА #shorts"
keeps its title), no separator left by a junk phrase ("Secret Youth - Music
Video"), only a quoted title unwrapped ('Take The "A" Train'; Bowie's
'"Heroes"' would lose its quotes), an HTML entity only with its ";"
("Kushi&#3"). The junk steps run once, not until nothing changes: on the
catalog the two give the same result. A `review` step
(`lookalike_letters`, `producer_credit`) is only proposed for a stored name
(`sanitize_changes()`; Clean names' `review_step()` lists each one's fixes,
`REVIEW_STEPS`), never applied there by `sanitize_field()`; what comes in gets it
at once. `producer_credit` (2026-11-12, switch `junk_in_titles`, titles and
albums) drops a bracket starting with the whole word "prod"/"prod." or
"produced by" anywhere in the name - "Sam (prod. Gibbs)", "Одна (prod.by
LFox)", never "(Prodigy Remix)" or "(Producer's Cut)"; the owner's choice: the
name isn't kept anywhere. Measured first: 40 titles and 1 album of the
catalog, no false hit (the only other "prod" title is "Bruttosozialprodukt"),
one duplicate made ("Nostalgia (prod. Rumak)" beside "Nostalgia", left to
"Resolve duplicated songs"). `feat_to_credits` (a "ft. X" moved into
`metadata["feat_artists"]`, by `split_feat_credits()`) is a metadata step,
since 2026-11-01 for the mp3 and YouTube imports as well as requests (owner:
know what is what - how it is shown is our choice): `create_song_entry()`
credits the names, `resolve_song()` credits them to a song it found when that
song's title, without credits, is the entry's (not "Carry Me (Live)" for
"Carry Me"), and a song chosen in the similar-song review. Matching had to
follow: `find_existing_song()` also reads a stored title without its credits
("Song (feat. X) (Remix)" is the entry "Song (Remix)") - only that side, an
entry's own "ft." still tells a version apart - and, given the entry's
`feat_artists`, first tries the songs crediting them, in their links or
their own title (`_with_feats()`; `find_song_loosely()` and
`LocalSongMatcher.match_exact()` do the same), so "No Scrubs" + Joanna Jones
finds "No Scrubs ft. Joanna Jones (Cover)", not "No Scrubs". For the
database it is a checkbox list in Clean names (`move_feat_credits()` ->
`name_cleanup.feat_move_proposals()` / `apply_feat_moves()`): measured
2026-11-01, 191 titles, 211 names, 54 of them artists the database has, no
title meeting another song of its artist once bare; a name that looks like
more than one ("Andriy Khlyvnyuk of Boombox", "David Bowie Holding out for a
Hero" - an artist and title in one) unticked; the artists it creates go to
the split review. Splitting artist from title is not a step - it stays
with each source. Clean names' record-level repairs (Polish mojibake forced
across a song's fields, by known words) are not steps yet.

**Step order (owner, 2026-11-01), also the order of Settings → "Name
cleanup".** "Extract first, then remove": a step that keeps what a title
says runs before any step that cuts text, or the cut takes it along ("Song
(Official Video ft. X)" lost X while featured artists ran last).
`sanitize.SWITCHES` (13, `constants.SANITIZE_SWITCH_LABELS` with their
group, label and examples) each turns a few `STEPS` on or off; `FIELD_ORDER`
follows them:
1. Characters - HTML entities ("&amp;" -> "&", before anything reads an
   "&"; the former `amp_entity` step folded in), incorrectly encoded
   characters (Polish mojibake and NFC, one switch), file names in titles
   (an extension, "_" between words of letters - first, so the words are
   read: "Savana_feat_Darko_Rundek_Official_Video"), look-alike letters.
2. What the title says, kept on the entry - featured artists (a field step
   now, `_featured_artists()`, filling the caller's `feat_artists` list; with
   no list it changes nothing, so a credit is never cut unkept; a guest's
   name loses trailing junk, "Darko Rundek Official Video" -> "Darko
   Rundek"), the year (`title_year` = `strip_title_year()`: a last bracket
   with a year, not a version, and " - 1982" - out of the junk brackets;
   run again after the junk, "Song (2020) (Official Video)"; `hints.year`,
   offered in Years, never written unasked), the artist repeated in it.
3. Removing - download-site names, YouTube's " - Topic" after an artist
   (`strip_topic_channel()`: a downloaded file's tag "Igo - Topic" never
   matched "Igo" exactly; no artist of the catalog had one, 2026-11-04; a
   `GENERIC_TOPIC_CHANNELS` name stays, "Release" being no artist), "Zespół" before
   an artist (`strip_band_word()`: a channel "Zespół Hurt" read as the artist never
   met "Hurt"; no artist of the catalog started with it, 2026-11-04, while
   "Grupa Operacyjna" is why "Grupa" isn't cut; `BAND_WORD_NAME_CONTINUATIONS` keeps
   "Zespół Pieśni i Tańca Śląsk"), junk (one switch: the four bracket /
   phrase steps, "| Label", hashtags; a bracket naming a version stays),
   quote marks around a title (its own switch: Bowie's '"Heroes"').
4. Tidying - invisible characters and spaces (run at the start too) and a
   separator left at the end.
For a video title the raw steps (site names, "| Label", junk brackets,
hashtags, extensions, then the dangling separator) still run on the whole
title before the split ("Herr Mannelig (animation) - Żniwa - Polish
version" splits right only so); a bracket holding both "ft." and junk there
would still lose its guest - not seen on the catalog, not handled yet. The
"| Label" step leaves a whole title alone when its only " - " comes after the
first "|" (`lists_artists_with_pipes()`, "MIUOSH | SMOLIK | NOSPR - Wizje"):
cutting it left "MIUOSH", which the channel fallback read as a title by
"FDGREC". Of the 23 titles with a "|" in the logs (2026-11-05) only that form
changes. A title with no " - " at all ("Golan | Strong Faith") is still cut -
except one starting with its channel's own name (the YouTube import's
`split_channel_pipes()`) and an event's "<event 2018> | <artist> | <song>[ | <channel>]"
(`split_event_pipes()`, a year in the first of three or four parts; "FRYDERYKI
2018 | Daria Zawiałow & Krzysztof Zalewski | Malinowy chruśniak + Polsko | Gala
Fryderyk" was cut to the event, 2026-11-21), rewritten to "artist - song".
Leina Radio reads it the same way but takes a fourth part only when it is the
channel's name; with no channel here, any fourth part is dropped.
Measured before and after on 42,517 names (the catalog read as each source,
Clean names, the library's tags and file names): 6 differ, all better
("Gdzie jest M? - feat. Spinache, Ment XXL" -> "Gdzie jest M?" + both guests,
"Savana" + "Darko Rundek") but one file name ("Mistmorn - __ (Official
Audio)" -> "Mistmorn -", read only without tags).

Settings → "Name cleanup" turns each switch on or off for every source at
once (`set_switch_on()`; `sanitize_config.json` keeps only a switch turned
off - all are on by default; a file of an older version, which switched each
step and once per source, reads as off where one of a switch's steps, or a
former one in `_FORMER_STEPS`, was off; read once per process - the app at
its first cleanup, the request timer at each run). Where a step runs is no
choice but what it works on (`runs_for()`): a raw step where a whole text is
split (a video title, a file name), a field step for mp3 tags, YouTube,
requests and the database; never a name typed by hand. In the database a
review step (look-alike letters, featured artists) only offers its change in
a checkbox list; elsewhere it applies ("Вjörk" read from a tag is "Björk").
Clean names runs every step that is on (`name_cleanup.stored_step_passes()`,
split where "nfc" sits, since the Polish repair and composing letters come
there), with the song's artist (`artist_in_title`), never emptying a name;
the Polish repair itself always runs.

The regexes the title rules shared, each spelt again in its own file (a
featured-artist word in 9 of them, a round / square bracket in 3, the
YouTube bracket set in 3, a year in 2), are built from
`utils/common/title_patterns.py` since 2026-11-01 - checked to match
exactly as before (same spans and groups on 60,000 random strings). Left
on purpose: `text_utils.truncate_at_word()` ("ft." only with the dot, and
joining words), Wikipedia's credit separators, the search's multi-artist
separator, the inbox's `_BRACKETED` (an unclosed bracket counts) - other
shapes, not copies.

Status (2026-11-01): the YouTube import runs through it
(`build_metadata_from_item()`: `sanitize_raw()`, then `sanitize_field()` for
the title and the artist - not `sanitize_metadata()`, which would turn a
title cleaned down to nothing into None where the import has always passed
""). The mp3 import too: `read_file_metadata()`'s `_clean_fields()` is
`sanitize_metadata(..., "mp3")`, and file names (`extract_unknown_data()`,
the stem checks of `read_file_metadata()` and the folder vs YouTube
playlist) go through `sanitize_raw(..., "file_name")` -
`extract_unknown_data()` imports sanitize inside the function, since
sanitize imports normalizer. The `html.unescape()` of a whole file name
read as a title (`unsplit_title`, `folder_playlist`) is not a step yet.
Clean names too: `utils/database/name_cleanup.py` runs its value passes as
the "stored" steps (`apply_step()`: `amp_entity`, `invisible_chars`,
`whitespace` - the old "leading spaces" and "double spaces" passes are one
step now, a leading tab still left as it was - then `lookalike_letters` as
a checkbox review and `junk_phrases_any_bracket` on the unchecked songs'
titles); the `nfc` step stands for `compose_decomposed_letters()`, which
composes every column, and the Polish repair stays record-level. Each pass
is skipped when its step is off. Song requests too: `SongRequestCase.metadata()`
is `sanitize_metadata(..., "request")`.
`song_request_case.song_key()` is deliberately not cleaned: it groups the
requests, finds `rejected_song_requests` / `settled_song_requests` rows (stored as sent) and, as
"song:<key>", is the id a decision is saved under, so turning a step on
must not change it. Field corrections from Leina Radio are typed by a
person - the "manual" source, which has no steps - and keep their own
checks (`inbox_field_corrections.py`).

**Where the code is (2026-11-01).** `utils/common/sanitize/` holds it all:
`text.py` the functions a step applies (pure text - the download-site
names, the Polish mojibake and the dangling separator came from
`normalizer.py`, the junk phrases from `text_utils.py`), `pipeline.py` the
registry, switches, order and runners, `settings.py` the file; the package
re-exports both, so `from utils.common import sanitize` / `from
utils.common.sanitize import sanitize_field` stay the entry points.
`normalizer.py` keeps what comparison keys and the models need (`normalize()`,
`name_key()`, `composed()`, `strip_format_characters()`, splitting "Artist -
Title"); `script_utils.fix_mixed_script_words()` stays with the alphabet
code. The credit functions, text only, are `utils/common/artist_credits.py`
(joined names: `propose_artist_split()`; featured artists: `feat_credits()`,
`split_feat_credits()`, `strip_feat_credits()`) - no longer in the database
modules `artist_splitting.py` / `song_duplicates.py`, which import them.
Moved without a change: the same 42,517 names give the same results. Left
apart on purpose, as rules of comparing or querying rather than cleaning a
stored name: `song_duplicates.duplicate_key()` / `clean_title()` (the
duplicate review), Years' `_strip_guest_credit()` (is an album named after
its song? - the shared `strip_feat_credits()` would miss "No Scrubs ft.
Joanna Jones (Cover)" on "No Scrubs", 3 songs worse), `text_utils
.truncate_at_word()` (album queries), the remaster bracket of
`discoveries_manager` (album track keys), Wikipedia's `clean_album_title()`,
the request parser's `_BRACKETED`.

## Matching across alphabets (`script_utils.py`)

The DB sometimes holds a Latin transliteration of a title the sources only know
in its own script: "Tam, de ty ye" for Ani Lorak's "Там, де ти є", "Neformat"
for TNMK's "НєФормат". `title_resembles()` and the fetch manager's artist check
fall back to `resembles_across_scripts()` when either side has non-Latin
letters. It runs both sides through `script_utils.matching_key()`, a lossy,
language-agnostic romanization with y/j -> i, kh -> h and ts -> c folds, because
transliteration schemes disagree exactly there. Latin-only pairs never take
this looser path. Years and album lookups also get one extra search stage with
`cyrillic_search_variant()`, a rough Russian-style Latin -> Cyrillic spelling
("Neformat" -> "Неформат"). It's only used when the query is Latin-only but the
rest of the entry (artist, other titles) has Cyrillic, and search engines
tolerate the rest ("НєФормат"). Album lookups also go the other way: a title
in another alphabet gets one more search in Latin letters, since some sources
list it only that way (MusicBrainz has N.R.M.'s "Фабрыка" only as "Fabryka").
That query is `title_latin` if set, else `romanize.suggest_latin()`'s guess
(never stored), not `matching_key()`, whose folds would spoil a search. The scope was deliberately narrowed: Cyrillic,
Greek, Georgian, Hangul and kana are covered without new dependencies.
Kanji/hanzi (pykakasi/pypinyin) and Arabic wait for a first real case.
The owner's stored Latin forms (`title_latin` / `name_latin`, `latin_names.py`) are a separate,
exact layer on top: search and matching treat them as one more name, no key involved. Their
*suggestions* come from `romanize.suggest_latin()`, which is a different tool from
`matching_key()` on purpose: it aims at what a person would write (scheme per language, case
kept, "Alyona" not "alona"), so it can't serve as a comparison key, and `matching_key()`'s folds
make it unfit to show. Its Cyrillic language guess goes language field → letters only one
alphabet has (ў / жы-шэ pairs = Belarusian, ї є ґ = Ukrainian, і with ы/э/ё = Belarusian, і with
и/щ = Ukrainian, ъ before a consonant or а/о/у = Bulgarian) → the same letters in the artist's
other names (its name and songs' titles, `artist_letters`: Стары Ольса's titles without ы/і) →
artist origin → і alone Ukrainian, else Russian. Bare "і without и" was tried
as a Belarusian signal and misread Ukrainian titles ("Зелені очі"). `name_key()` is one such extension: an artist-name key for exact-equality
checks ("The S.O.S. Band" == "SOS Band"), see `discovery-modules.md`.

Invisible format characters (Unicode category `Cf`: zero-width space U+200B,
soft hyphen, joiners, direction marks) are *dropped*, not turned into a space
like other punctuation. Text copied from Bandcamp carries U+200B inside words
("Cz\u200bô\u200brny Ritm Z\u200bł\u200boté Serce"). As spaces, that
normalized to "cz o rny ritm z l ote serce", so two copies of one album never
compared equal and Years' "year already in the DB" step missed it. The same removal is
`strip_format_characters()`. "Clean names" uses it
(`remove_invisible_characters()`) to clean stored titles, albums and artist
names, with `keep_joiner=True` so the zero-width joiner inside emoji sequences
survives.

The marks ™ ® ℠ © ℗ are removed before NFKD, which would otherwise expand "™"
into the letters "TM" ("Cope™" -> "copetm"). Fetched album titles do carry them
(Freeland's "Cope™" on both MusicBrainz and Spotify). Relatedly,
`text_utils.title_resembles(query, candidate)` is the title check the fetch
manager and MusicBrainz's year lookup share. Equality after `normalize()`
always passes, and otherwise it's the usual `similarity()` against
`scaled_similarity_threshold()`. Without that first step, a short title with
one stray mark scored 0.89 and missed the 0.92 short-string threshold. With the
default `allow_subtitle=True` it also accepts a candidate that only adds a
bracketed subtitle ("Berjozkele (Kołysanki Jidysz – Yiddish Lullabies)" for the
stored "Berjozkele", similarity 0.34). A caller choosing among several candidates
should prefer `allow_subtitle=False` matches first, as MusicBrainz's album loop
does, so that "AM (Live)" can't date "AM". Titles each holding a number the other
doesn't never resemble (`numbers_conflict()`: "Hungarian Dance No.5" / "... No. 1 in
G Minor", 2026-12-24); years and a number on one side only don't count. On the catalog
it turned down 161 of 601,298 pairs of one artist's songs, all different pieces, and
none of 4,045 file tags, 1,347 requests and 3,148 other titles of the same song.

## `split_artist_title(name)` — three ordered fallback stages

The actual "Artist - Title" splitter — three stages, each tried only if the
previous one found no separator. **Keep them in this order and don't merge them
into one greedier regex** — each is a fallback for when the stricter,
less-error-prone stage before it fails. `extract_unknown_data(filepath)` is a
thin wrapper around this (`split_artist_title(filepath.stem)`) for deriving
artist/title from an mp3 filename when ID3 tags are missing or empty; it was
factored apart so `utils/youtube/import_from_playlist.py` could reuse the same
splitting logic directly on a YouTube video title (not backed by a file at all)
— see `docs/agent-notes/youtube-search-matching.md`'s "Importing FROM a YouTube
playlist" section.

1. **Spaced separator required** — ` - `, ` – ` (en dash, U+2013), ` — ` (em
   dash, U+2014), ` _ ` or ` -- ` ("Johannes Brahms -- Hungarian Dance No.5 - <orchestra>"). En dash and em dash are visually near-identical but
   distinct codepoints, and real-world filenames use both (e.g. `Zdob și Zdub —
   La mijloc...`).
2. **Bare `-` / `_` / `~`, no surrounding spaces required** — recovers
   `Emade-Pierwszy stopień wtajemniczenia.mp3`, `Die Ärzte _Unrockbar_.mp3`,
   `Haiku Garden ~ Avalanš.mp3`; strips stray `-` / `_` / `~` / spaces off both
   halves. Which separator (`_bare_separator()`): one touching a space first,
   then `-`, `~`, `_` in that order (`AC_DC-Thunderstruck` → `AC_DC`), each
   leftmost first; one tying a single letter to a word with no space beside it
   is part of the name and never splits — `Jay-Z Song` gave `Jay` / `Z Song`,
   `Svefn-g-englar.mp3` (Sigur Rós) gave `Svefn` / `g-englar` and the folder
   playlist added it as a new song; both now fall through (`X-Ray Spex-Oh
   Bondage` splits at the second hyphen). An untagged file whose name no stage
   splits is read with its whole stem as the title and no artist
   (`read_file_metadata()`), which `LocalSongMatcher` matches by title alone.
   Still permissive: a title with an incidental hyphen between longer words
   and no real artist (`Re-Animator.mp3`) misparses into artist `Re` / title
   `Animator`. So `read_file_metadata()`
   marks a name read through stage 2 or 3 with `unsplit_title` (the whole stem),
   and `LocalSongMatcher` also reads that as a title alone: `match_similar()` (a
   suggestion that is asked about, never taken in `match()`), `_readings()` for
   scores, and auto-accept only when `is_distinctive_title()`. The filename gets
   split in two places, `read_file_metadata()` (tags present but empty) and
   `mp3_utils.extract_metadata_with_fallback()` (no ID3 at all), so the marker
   is set afterwards, by comparing with `extract_unknown_data()`, not in either
   branch.
3. **Split on 2+ consecutive spaces** — recovers filenames with no punctuation
   separator at all, e.g. `Akiko Yano  Iroha Ni Konpeitou.mp3`, where the
   artist/title boundary is just a double space.

Every stage returns both parts stripped, and `(None, None)` when nothing
splits or a part is empty (`"Queen - "`). Tests: `tests/test_split_artist_title.py`.

## `text_utils` similarity helpers — three functions, not one with three signatures

- `similarity(a, b)` — the plain two-string comparator, 0–1 ratio backed by
  `difflib.SequenceMatcher`. Use this when comparing two raw strings.
- `are_song_entries_similar(db_object, title_query, artist_query, threshold)` and
  `are_artists_entries_similar(db_object, artist_query, threshold)` — these
  require an actual **DB object** as the first arg (they read `.title` /
  `.artist.name` / `.name`), not a second plain string. Passing two plain strings
  raises `TypeError` — this broke `discovery_modules/genius_fetcher.py`'s
  `title_matches_url()` until fixed.

Comparing two strings → `similarity()`. Only reach for `are_*_entries_similar`
when you actually have a DB row to compare a query against.

## `SequenceMatcher` ratio is unreliable on short strings

Two different names that share a first letter and a common suffix can still score
high just because most characters line up in a short string — e.g.
`similarity("A.Mia", "Armia")` is `0.8`.

When comparing a similarity score against a match threshold **for artist names**,
use `scaled_similarity_threshold(a, b, base_threshold)` rather than comparing
against `base_threshold` directly. It raises the required ratio for short strings
(≤5 chars → 0.92, ≤8 chars → 0.85) before falling back to `base_threshold` for
longer names.

`are_artists_entries_similar()` applies this internally.
`import_data_from_mp3_tags.resolve_artist()` and `check_artist_spelling()` call
it explicitly at their fuzzy-match checks.
`discoveries_manager._validate_result()` uses it for its title/artist cross-check
too.

## A shared bracketed suffix inflates `similarity()` on otherwise-different titles

Two genuinely different song titles that happen to share a `(prod. X)` /
`(feat. Y)`-style bracketed credit can score above the usual 0.7 threshold on
the bracket text alone — e.g. `similarity("Adieu (prod. Rumak)", "Nostalgia
(prod. Rumak)")` is `0.76`, because roughly 15 of the ~20-24 characters being
compared are the identical `(prod. Rumak)` suffix.

`import_engine.find_similar_song()`'s local-DB duplicate check strips bracketed
content with `remove_brackets()` from both titles before calling `similarity()`
for exactly this reason. Any other duplicate-song check comparing raw titles
should do the same rather than comparing `song.title` strings directly.

## The local artist lookup's fuzzy step only sees substring candidates

`import_engine._match_artist_locally()` (behind `find_matching_artist()`) runs
`similarity()` only over what `get_artists_from_db_session()` returned for the
name, and that search is substring-based. A typo inside the name ("Liiquid
Tension Experiment" vs "Liquid Tension Experiment") therefore yields no
candidates at all, and the fuzzy step never runs - however close the spelling.
The import then compares every artist's name (`_one_letter_apart()`, 7 letters or
more, not by a digit) and asks: "Obongjayar" was made next to "Obogjayar"
(2026-12-30); 6 of 1,240 requested names would have been asked about, 4 of them misspelt.
The import survives this by falling back to MusicBrainz; local-only lookups
don't. The same goes for a leading "The" ("The caesars" never finds "Caesars",
which silently broke the swapped-tags check below and let a folder playlist add
"The caesars" by "Jerk it out" as a new song), so a name starting with "the"
that finds nothing is searched again without it, taking only an artist equal
by `normalizer.name_key()`; that equality also wins before the fuzzy step
("Caesars" -> "The Caesars", which `similarity()` rates too low). The search does find artists by their synonyms, so the fuzzy step (and
its length pre-filter) compares the name *and* `artist_match_synonyms()` -
before that, a tag naming an artist by a synonym ("I nad kropką", Konkret's)
was found by the search and then thrown away, so nothing local matched it. `LocalSongMatcher.match_similar()` works around it from the other side:
songs with the same title core, filtered to artists whose name / Latin form /
synonym - or one part of a joined name not split yet, via
`propose_artist_split()` ("College" of "College & Electric Youth") - passes
`scaled_similarity_threshold()` - or that is the name with its first names cut
to initials (`_initials_of()`: "K. Pronko" for Krystyna Prońko, which
`similarity()` rates far too low; the surname whole, never the surname alone) -,
accepted only when exactly one song fits.
Before that it tries the tags with artist and title swapped ("N.I.B." /
"Black Sabbath"), and when the artist *is* found but no title matches, a
whole-title similarity (bracket text kept) of `FILE_TITLE_SIMILARITY_THRESHOLD`
among that artist's songs ("Losing TimeGrande Finale" ~ "Losing Time (Grand
Finale)") or else the title the file's starts with, whole words (junk no list
knows trailing it: "Tubthumping  Officiel official Soundtrack World Cup 98"
scores only ~0.26 as a whole title, far below any threshold); a file with no artist at all gets the one song with its title core
by anyone. `match()` (files.db, cover import) takes these guesses silently
*except* those two by title alone (`title_guesses=False`): within one artist
the similar title would happily pick "Pt. 2" for a "Pt. 1" file, and a
nameless "Intro" could be anyone's, so they run only where a user confirms (the folder
playlist offers every `match_similar()` result for confirmation, except
the misspelt-artist case at or above the user's "Auto-accept similar artist
names" setting, which `match_confident()` takes without asking; it compares
whole names only, never parts of joined ones, and short names need more as
usual via `scaled_similarity_threshold()`). Note that `files.db` rematches
old unmatched rows only when the catalog fingerprint changes, so a matching
improvement like this reaches those rows only after the next catalog change.

Song requests (`song_request_songs.song_in_database()`) try two readings of
their own after `match()` found nothing as asked. Leina Radio cuts the artist off
a video title at the *first* dash, so a second one may start a description ("K.
Pronko" / "Jestes Lekiem Na Cale Zlo - a great Polish song"): the title before it
is tried, except when the full title names a version ("- Live"), a project or a
cover. And an artist that is known artists side by side ("Fisz Emade",
`known_side_by_side()`) is tried as each of them, taken only when exactly one
has the title. Both settle the request as that song without asking, so keep
them that narrow; when added, each found only its own case (the dash on the 52
requests then in `review/`, the side by side on all 314 past ones).

Title cores also drop a trailing unbracketed "feat. X" ("Шкідлива звичка feat.
YanGo"), but `find_song_loosely()` tries the core *with* it first: one artist
can have both "No Scrubs" and "No Scrubs ft. Joanna Jones (Cover)" (seven such
pairs in the real database when added, several of them plain duplicates), and
without the first pass a file "No Scrubs (Official Video)" would take
whichever came first. A tag title holding the artists before a dash ("A & B —
Title") is retried as "Title" (`title_after_artists()`), only after the whole
title found nothing.

Title cores (`import_engine._title_core()`; `_stored_core()` for a song's own title, which keeps a year at its end, and
`_title_cores()` for the asked one, with its year, then without) also drop a leading track number
(`strip_track_number_prefix()`: "T03: ", "03. ", "03 - ", "Track 5) "). It
needs a separator *and* a space after the digits so titles that are numbers
("1979", "7 Rings", "2:00 AM", "99 Luftballons") stay whole. A number run into
the *artist* ("06.coma", a Leina Radio request) is read off only by
`LocalSongMatcher._artist()`, never by a cleanup step: when the whole name is no
artist, the rest (`strip_track_number_prefix(glued=True)`) must be an artist's
whole name or synonym. "5. element" is a band of the catalog (the only artist
name of that shape, 2026-11-20), so stripping it before storing would break it. They also drop
the words in `TITLE_AMPERSAND_WORDS` ("and", "i", "und", "et", "y", "n"):
`normalize()` removes "&" as punctuation but keeps "And", so "Angel of Small
Death & the Codeine Scene" never met "... And The Codeine Scene". This lives in
`_title_core()` only, not in `normalize()` - changing the canonical normalizer
would shift every search and cache key in the app. When added, no two songs of
one artist in the real database collapsed into the same core.

A leading "The" goes from title cores too (owner's choice, 2026-11-05: "The Time
Is Running Out" is Muse's "Time Is Running Out", found without asking). Only one
pair of one artist's titles in the catalog differed by it, itself a likely
duplicate ("The Salmon Dance" / "Salmon Dance"). `find_song_loosely()` tries the
core with "The" first, so "The Man (Official Video)" stays "The Man" when "Man"
is beside it. The spelling check in `find_similar_song()` keeps it
(`drop_the=False`): the import's own check must not get looser. A leading "A" / "An" goes the same way
("The Cruel Angel's Thesis" / "A Cruel Angel's Thesis", 2026-12-22; one pair of one artist's titles
in the catalog differs by it, "(A) Night Like This").

## Spaces and censored words - the matcher's last step

`find_song_loosely()` ends with `_spaceless_or_censored()` (2026-12-02, a Leina Radio
request): among *one artist's* songs only, the one song whose cored title equals the
entry's with every space removed ("Igra rokenrol cela Jugoslavija" / "Igra rok en rol
cela Jugoslavija"; at least `FILE_TITLE_SPACELESS_MIN_CHARS` letters, so "Rokenrol" never
meets "Rok en rol"), else - the entry's title having stars inside a word - the one song a
regex of it matches, each run of stars as `\w+` ("Bułgarskie centrum hu***y" / "...
Hujozy"; at least `FILE_TITLE_CENSORED_MIN_LETTERS` other letters). Two fitting songs = none.
Before both, and however short: the one song censored at the same letters, "_" counting as "*" - a
file name often can't hold a "*" (Windows), so an mp3 import stored "F__K PUTIN!" and "J_BIĘ TO WSZYSTKO" (beside
"Jebię to wszystko", which had made two fit; 2026-12-22).
A title with a dash left (`dashed_title()`, 2026-12-25): its last part is tried as the title too, and
`_title_prefix()` gives nothing when the first part is an album of the artist's holding another song and the last is
no upload text - "Thriller - Wanna Be Startin' Somethin'" matched "Thriller". Any other text after a title still
leaves the title ("Hora Din Moldova - Moldova - ..."). Leina Radio's `_afterAlbumName()` is the same rule.
Never across artists: two artists' titles differing in spaces are two songs as likely as one.

The artist side has the opposite guard: `extends_by_words()` - one name the other with whole
words more (a leading "the" aside). `_match_artist_locally()`'s similarity step never takes
such a name, and `resolve_artist()` asks about a found artist whose name only adds words of
another alphabet (`_junk_extension()`, "Zbigniew Stonoga" / "ｚｂｉｇｎｉｅｗ　ｓｔｏｎｏｇａ　ョ壱遺":
normalize() reads full-width letters as plain ones, similarity() doesn't) and about the
search's such candidates (`artists_to_ask_about()`) - the import's similar-artist question, after
the batch, never a silent pick.

## Closest songs by score - the last resort

When no rule above finds anything, the folder playlist offers the top 3 of
`LocalSongMatcher.best_guesses()`, scored by `match_score()`: the title's
similarity (whole and core, the better), weighted 0.65 against the artist's
when the file has one - and the better of the tags as written and swapped:
`match_similar()` already finds a swapped-tags song, and scoring only the
written order showed it at ~20% next to a 100% match. A title "X By Y"
(a nameless "BASEBALL FURIES CHASE By Barry de Vorzon.mp3", 69% as one title)
is also read as X by Y, split at the last " by " (`by_artist()`), but only
when the database knows an artist Y - otherwise "Stand By Me" would offer
every song titled "Stand" at 0.65+ - and such a file is auto-accepted like
one with an artist, the artist being real. A surely joined tag artist is also
read as each of its main artists (`propose_artist_split()`, only `confident`):
"2Cresky Feat. Łukasz Lach" against "2Cresky" scored 0.45 as a whole, showing
the right song at 76% instead of 96%. Two choices that aren't obvious:

- The **title alone** must reach the minimum score, not just the weighted
  sum. Otherwise a perfect artist (0.35) needs a title of only ~0.38 to pass
  0.6, and every file whose song isn't in the database gets a random song of
  that artist ("Hymn to Virgil" for Hozier's "Take Me to Church").
- A best song always exists, so these guesses are offered with the cursor on
  "None of these" and never taken by `match()`. The one exception is the
  user's "Closest songs: auto-accept score" (default 0.99), which applies to
  any suggestion's score. A file with no artist is scored on its title
  alone, so the one "Intro" in the database would be 100% for every nameless
  "Intro": such a file is auto-accepted only for the one song with its title
  and only when the title is distinctive (`is_distinctive_title()`: 3+ words,
  15+ characters without brackets). Songs sharing a bracket-less title core
  ("Dragostea Din Tei (Numa Numa) (Medieval Cover)" vs O-Zone's "Dragostea din
  tei") are told apart by the whole title before giving up. A misspelt artist with an exact
  title ("Liiquid tension experiment") scores ~0.993, so at 0.99 this also
  takes what the artist auto-accept setting would have asked about.
- Readings that are only guesses can score 100% and must still ask:
  `match_track()` auto-accepts only when `match_score(..., credits=False)`
  gives the same score. That covers "Title with Guests" (`_credited_score()`)
  and several of the song's artists written as one name
  (`_run_together_score()`: "Fisz Emade Tworzywo" against Fisz, Emade and
  Tworzywo Sztuczne was 86%, each compared alone; `propose_artist_split()`
  sees no separator there, and "Pearl Jam" reads the same way). A new reading
  of that kind goes behind the same flag. One exception (owner, 2026-11-10,
  after "Fisz Emade Tworzywo - Nie za miłe wiadomości" was asked about at
  100%): `names_main_artists()` - the tag artist is every main artist of the
  song (two or more) by whole name / synonym / Latin form, one after another
  ("Tworzywo" being Tworzywo Sztuczne's synonym). "Pearl Jam" would need
  artists "Pearl" and "Jam" on one song; a word that is only part of a name
  still asks.
- A video of a compared YouTube playlist with no file goes through the same
  rule before it is asked about (`folder_youtube_playlist.sure_song()`, a
  scratch `youtube_only_track()`): the "no file" screen had never read the
  auto-accept settings, so even a 100% that a file would take was asked.

It compares against every song (~5.7k), so it uses
`text_utils.similarity_at_least()` (SequenceMatcher's cheap upper bounds
first, no `slog()` per call) and caches each song's normalized titles and
artist names per matcher: ~0.1-0.5 s per unmatched file on the real database.

## A title of punctuation only normalizes to ""

`normalize(":/")` is `""`, and `"" in anything` is True: `find_existing_song()`'s
last "contained in" step used to call ":/" the artist's first song, so the
import skipped such songs as already there and "Add it as a new song" offered
the wrong one. A title that normalizes to nothing is now compared by its own
characters only (case and spaces aside). Any new "key in other_key" check
needs the same empty-key guard. That last step itself is no longer "contained
in" (2026-11-12): only the stored title with a bracket or trailing junk more
counts (`_title_core()` of it equals the entry's) - "Drzewa" had been "Dlaczego
drzewa nic nie mówią" and a folder playlist gave that song another song's
video. It cost 7 library files whose names are cut short ("Konik" for "Konik
na biegunach"); their files.db rows keep the song, a new such file is asked about.

## Duplicate songs: a stricter key than the file matcher's

`song_duplicates.duplicate_key()` is deliberately *not* `_title_core()`.
Dropping every bracket, as file matching does, proposed 29 "duplicates" on
the real database, nearly all remixes, covers, acoustic or long versions -
songs of their own. The key drops only featured-artist credits (bracketed or
not) and junk-only brackets (`TITLE_JUNK_SUFFIXES` +
`DUPLICATE_TITLE_EXTRA_JUNK`: "Visualiser", "Teledysk", ...), which left 9
groups, 8 real. A title naming a version word the others don't
(`DUPLICATE_VERSION_WORDS`) still gets proposed - "No Scrubs" vs "No Scrubs
ft. Joanna Jones (Cover)" - but unticked. Only spelling-identical titles
(`spelling_key()`) are folded without asking, by "Resolve duplicated artists".

## "&", "+" and "and" in one artist name

`normalize()` drops "&" and "+" but keeps "and", so "The Ball & Chain" ("the
ball chain") and "The Ball And Chain" never met, and the duplicate rows lived
side by side (2026-11-25). `normalizer.and_word_key()` reads every whole word
of `SAME_AS_AND` ("&", "+", "and" and the other languages' "and" from
`artist_identity._JOINING_WORDS`; not "feat", "x", "vs" or "with", which credit
someone else) as "and". It is used where two spellings of *one* name are
compared: `artist_identity._names_match()`, `remove_duplicate_artists()`'s key,
`import_engine._match_artist_locally()` and `LocalSongMatcher.match_exact()`
(via `and_word_twins()`). It never splits a name, so a joined credit "A & B"
stays apart from "A" - splitting is "Split joined artist names"' job. "C+C"
and "R&B" keep their sign (not a word).

Every fold goes through `merge_songs()`: before it, the silent pass kept the
lowest id and lost the dropped row's link, album, year and extra artists.
It also runs on the global music session - it used to open its own, leaving
the deleted song alive in the session the rest of the app holds.

## Polish tags read as Latin-1

Old taggers wrote ID3 text in Windows-1250 while declaring Latin-1, so mutagen
returns "Ma³pa i ja" for "Małpa i ja" (ł and ³ share byte 0xB3). It scored
94% instead of matching. `read_file_metadata()` runs
`sanitize.text.fix_cp1250_mojibake()`, which re-reads the whole text as
Windows-1250 only when it holds a character real text never has: "³", "¹",
"¯" (Ż), a control character 0x80-0x9F (ś, ź, Ś, Ź), or "¿" inside a word (ż).
It can't simply re-read everything: "ñ", "ê", "ó" are fine Latin-1 letters
("España") that Windows-1250 would turn into "ń", "ę", "ó" - so "Mêskie
Granie" (Męskie), with nothing else wrong, stays for a hand fix. Text misread
as Windows-1252 rather than Latin-1 has "œ" (ś), which Latin-1 can't encode:
it is re-encoded as cp1252 then. Clean names (`repair_polish_mojibake()`)
applies the same to rows stored before the import repaired them, with two
more signals: a sure sign in one field of a song means its whole tag was
mis-read, so its title and album are re-read regardless (`force=True`; the
artist row is shared, so never forced); and a text without any sign is
re-read when every word that changes becomes a word the catalog already has
(`fix_cp1250_mojibake_by_words()`): "Mêskie Granie 2011-1" -> "Męskie", with
dozens of "Męskie Granie" albums around, while "Efêmera" would become
"Efęmera", a word nowhere else. Correct Polish text is never touched by a
forced re-read: its "ę", "ł" can't be encoded as Latin-1.

## Tags can carry HTML entities and site names

Files from some download sites have `&amp;` (and the like) literally in their
ID3 tags and names: "Major Lazer &amp; DJ Snake". `normalize()` would keep the
"amp" as a word, so `read_file_metadata()` - shared by the mp3 import, the
cover import, `files.db` and folder playlists - runs `html.unescape()` on the
artist, title and album it returns (sanitize's `html_entities` step, "mp3"
source); the folder playlist does the same for a
file name used as the title. The same pass drops download-site names
(`sanitize.text.strip_site_names()`: a word ending in a `SITE_NAME_TLDS` domain,
"y2meta.com - ...", "(greenmp3.com)", "- dscom.it"), the words listed in
`src/config/file_name_junk.txt` (any site whose domain isn't in the list,
"Y2Mate.is"; edit that file to add more - it's read once per run) and
Y2Mate's "-<11-char video id>-160k-<ms timestamp>" suffix, and *before* deciding
whether to read the file name: a tag artist that was only "y2meta.com" counts
as missing. `extract_unknown_data()` strips them from the file name before
`split_artist_title()`, which otherwise made the site the artist.

Emptying a field that is *only* a site name is kept to the sources where
something else names the artist (`pipeline._EMPTIES_SITE_NAME_FIELDS`: an mp3's
tags - the file name -, a video's channel - the YouTube import asks). A song
request has nothing else: its "dylan.pl" is a band's name, and emptying it
skipped the request as "Missing artist or title" (2026-11-22). Clean names never
empties a stored name anyway, so "stored" behaves as before.

## Full albums vs. tracks of the same name

A full album (`songs.kind = 'full_album'`) is usually titled like its album,
and so like its title track: "Migration" the album and "Migration" the song.
`_title_core()` also drops "(Full Album)" with the other brackets. Without a
rule, a track's file would be matched to the album row (and the import would
skip a genuinely new track as "already there"). So every matching entry point
in `import_engine` (`find_existing_song()`, `find_song_loosely()`, every
`LocalSongMatcher` path, and `find_similar_song()` — else the import's
end-of-batch "use the song already in the database?" offered a track the
album of its name) first passes the candidates through
`song_kinds.songs_for_entry(songs, title, duration_s)`:

- an entry that doesn't look like an album (no `FULL_ALBUM_TITLE_MARKERS`
  in its title, and shorter than 20 min **or of unknown length**) never
  matches a full album;
- one that does tries full albums (and rows whose own title has a marker)
  first, then the rest — a long file may be a mix kept as an ordinary song.

The length comes in the metadata as `duration_s`: `read_file_metadata()`
reads it from the mp3, `files.db` passes its stored one, the YouTube
playlist import takes yt-dlp's flat-playlist `duration`. Unknown length
counts as a track on purpose: an import of "Bonobo - Migration" must create
the track even when the album row exists. `find_existing_song()` also
matches "Migration (Full Album)" to the full album "Migration" (the title
with the marker cut out, `strip_full_album_marker()`).

## Reading a cover credit

`read_cover()` works on text alone and can't tell whose name a bracket holds:
"(Radiohead cover)" names the original, but "Naranca (Gingertail Cover)" names
the performer, and catalog rows with artist and title swapped ("Creep" -
"Vintage Postmodern Jukebox Radiohead Cover") read as a valid credit too. So
"ticked" in Find covers only means the name is exactly a stored artist's; it
isn't proof, and in the first run on the catalog six ticked songs were wrong.
Without brackets only a stored artist's name counts as a credit, since "Rolling
Keys Cover" may be a title or a name. "Cover by X" is the one form where the
stored artist is the original and the song moves to X. A possessive ending
the name ("(David Bowie's cover)", "(cover of David Bowie's song)") is cut,
unless a digit precedes it ("The B-52's") or `known_artist` knows the whole
name - it made an artist "David Bowie's" on 2026-11-18. Song matching needs no
rule of its own (unlike projects): a cover's row has the performer's artist,
so it can't meet the original's.

## Projects vs. the studio song of the same title

Once "(Like a Version)" leaves a title, "Boys" and "Boys" by one artist are two
recordings, so `songs_for_entry()` takes an entry's `project` and offers only
songs of that project; without one, only songs of no project. Any new matcher
has to pass it. A project is read only from whole spellings in the dictionary,
without review on import, so a general word ("Session", "Live") never belongs
there. An artist that is only the project with a plain title ("NPR Music Tiny
Desk Concert" - "Daughter") could be a band or a song: the import leaves the
names and marks the project, and only the stored-songs list offers the title as
the artist, unticked (`read_project(guess=True)`), and only when the spelling
names a concert, session or show (`_WHOLE_SET_WORD_RE`): the first run over the catalog read "Męskie Granie" -
"Rilke" as Rilke's whole set. A capital "I" alone right next to the spelling is a
"|" typed by hand ("Blogothèque" - "The Dø I A Take Away Show" -> The Dø), never
an "I" anywhere else - it's a word. For the same reason a project is cut out of an
artist only when a separator sets it apart: "Męskie Granie Orkiestra 2022" is a
name that contains the project, and came out as "Orkiestra 2022".
