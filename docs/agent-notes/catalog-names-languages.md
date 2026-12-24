# Names, languages, genres and lyrics in the catalog

Scope: `src/utils/database/` modules for Latin forms, other titles, genres, languages, origins and lyrics.
The short index of every module is `AGENTS.md` → Module map.

## `lyrics_store.py` - lyrics.db

`src/utils/database/lyrics_store.py` — `lyrics.db`, songs' lyrics (a fifth file next to
music.db, `migrations/lyrics/`, in `DB_FILES` so backups, migrations and the sharing copy take
it): one row per song (plain, LRC `synced`, `instrumental`, `source`), `lyrics_module_misses`
per song **and module** (not found = that module asked again after `LYRICS_RETRY_DAYS`, its text
rejected by the owner = never; a new module asks every song once; each miss holds the name it
was asked by, `lyrics_key()`, so a renamed song is asked again). A module that *fails* (no
network, LRCLIB's 429) must raise, never return [] - [] is remembered as "doesn't know the song"
(it was, 2026-11-12). Songs with `language` "zxx" (no words) or an instrumental version are never
looked up; the run ends offering to mark the songs nothing had words for (only one something hints
is instrumental - a source, an "Intro" / "Interlude" title, a genre of `INSTRUMENTAL_GENRE_HINTS` (only mostly
instrumental ones: jazz, electronic, house alone hint nothing), its album - is
left in the pending questions, `_may_be_instrumental()`) (ticked: those a source
says are instrumental; its facts also give the song's genres and its album's share of
instrumental songs, `lyrics_store.album_instrumental_shares()`, for the owner's rules). Filled by
Fetch database data → Fill missing data → "Lyrics" (`utils/ui/lyrics_review.py`, also the last
Run all step; Song actions → "Lyrics" shows one and looks it up again - `forget_lookups()` -,
takes a pasted text or one read from a page the owner gives - `utils/discoveries/lyrics_pages.py`,
a module's own reader for its site, else the page's block with the most lines; source `manual`,
the address in `source_ref` - or removes it). The page-reading modules share `lyrics_pages.fetch_page()` /
`text_lines()` (404 = no page, anything else not 200 raises) from the `get_lyrics()` discovery
modules (`library_tags_fetcher` = the song's own mp3 USLT tags, `lrclib_fetcher`,
`genius_lyrics_fetcher` = Genius's site search + lyrics page, `musixmatch_fetcher`,
`lyricstranslate_fetcher`, `tekstowo_fetcher`, `fajnanuta_fetcher` and `cuspajz_fetcher` = the page
their names make, `tekstovi_pjesama_fetcher` = the song on its artist's page; no keys, the last seven plain text only), asked `discoveries_manager._lyrics_queries()` in turn (the
name, synonyms, a joined name's parts, the main artists and them joined by "&" × the title, it
without brackets, the other titles; a cover's covered artist; last a medley's songs one by one -
a text of one of them is only reviewed), checked by
`discoveries_manager.discover_lyrics()` (same title + artist = sure, a resembling title reviewed, and so is
a text mostly in a script the song's stored language isn't written in - `language_names.written_otherwise()`:
LRCLIB's "Fisz Emade - Serce" held Jandro's Russian; the next module's sure text wins;
the length - ±3 s of ours - only decides whether the synced lines are kept).
Not a music.db table on purpose: ~25 MB that Leina Radio would download whole; the server
answers one song at `GET /lyrics/<songs.id>` and the phone falls back to its own LRCLIB lookup
([handoff](../handoffs/lyrics-for-musicdatabaseapp.md)). Its `lyrics_offsets` (migration 0005)
hold Leina Radio's lyrics timing per recording (a library file by `files.id`, a YouTube video),
sent as requests' `lyrics_offsets` table and served in that answer's `"offsets"` while the song's
synced lines keep the `synced_hash` they were set against (`musicdatabase_core/lyrics_timing.py`,
the hash the phone computes too); `utils/database/lyrics_offsets.py` takes them in the automatic
pass (`waiting_lyrics_offsets` until the song / LRCLIB's lines are settled) - no review, like
recording trims (`recording_trims.py`, [catalog-songs.md](catalog-songs.md)) the only phone values that land without it (timings, no catalog data; the lyrics a case fetches
from LRCLIB pass the Lyrics step's checks, `discoveries_manager.check_lyrics()`)
([handoff](../handoffs/lyrics-offsets-for-musicdatabaseapp.md)). Its `lyrics_latin` holds the lyrics in Latin
letters (`utils/common/lyrics_latin.py`: romanize's rules per line, Ukrainian also in the
owner's Slavic alphabet, `romanize.ukrainian_slavic()`), refreshed by `share_databases()` before
the copy and sent with the lyrics ([handoff](../handoffs/lyrics-latin-for-musicdatabaseapp.md)). **Never public** (the lyrics'
licence): `public_export` refuses its tables. Details: `docs/data-model.md`,
`docs/agent-notes/discovery-modules.md`.

## `other_titles.py`

`other_titles.py` — `songs.other_titles` (migration 0023, ";"-separated): a song's titles in other
languages, a wrong title it's known by, a line of its lyrics, an older spelling; search and every
matcher count them as titles (`latin_names.song_titles()`), merges keep both songs'
(`keep_other_titles_on_merge()`). Write them through `set_other_titles()` / `add_other_titles()`.
Leina Radio reads them ([handoff](../handoffs/other-titles-for-musicdatabaseapp.md)).

## `transliterations.py`

`transliterations.py` — `name_transliterations` (migration 0027): Latin forms of a name per
method (`constants.TRANSLITERATION_METHODS`, Ukrainian's `uk-national` / `uk-slavic` apart),
keyed by (table, row id, column): artists' names, songs' and albums' titles
(`refresh_transliterations()`, source `romanize`, before every sharing copy; the artists' also in
Resolve duplicates → "Resolve duplicated additional names of artists", which then removes
synonyms repeating a name - exact ones unasked, `normalize()`-equal ones ticked). The owner's
rows (source `owner`) are never refreshed; triggers drop a deleted row's forms and a renamed
one's automatic ones, merges carry the owner's (`keep_transliterations_on_merge()`).
The system is picked by `latin_names._latin_args()`: a song's own language first (none: the one
nearly all its artist's songs have), an album's songs' most common one. The refresh works
everything out before its first write (the file isn't locked meanwhile) and loads artists and
songs in batches (`selectinload`) - lazy loads made it 20-50 s for the catalog instead of 3 s.
Titles' rows are only shown and searched by Leina Radio: nothing here matches by them, so
`files_index.catalog_fingerprint()` hashes only the artists' (else every newly filled language
would match the whole library again).
`Artist.transliterations` (view-only, loaded with the artists) counts like synonyms: in
`artist_match_synonyms()`, `artist_own_names()`, SQL `transliterated_artist_ids()` - a new
artist-name lookup takes them through those. In the public copy, since every artist load reads
the table ([handoff](../handoffs/name-transliterations-for-musicdatabaseapp.md)).

## `latin_names.py`

`latin_names.py` — Latin forms of names in other alphabets (`songs.title_latin`,
`artists.name_latin`, `albums.title_latin`, migration 0011; "Кино" → "Kino"), which Leina Radio
shows as "Кино (Kino)" and sends as field corrections. The owner writes them (song/artist
editor, Manage database → "Fill in Latin forms of names in other alphabets" =
`utils/ui/latin_forms_review.py` - suggestions left unticked are remembered as having no Latin
form on a yes, a stylised name like "✻H+3+ЯД✻7luCJIo0T6..." (owner, 2026-12-03), the rest - and a
name left empty one by one - wait in the pending questions -, a Run all step after Languages, or a reviewed correction);
suggestions come from `utils/common/romanize.py`, each with what chose its system
(`latin_basis()`: the alphabet, the song's language - for a song without one, "artist's songs":
the language nearly all its artist's other songs have, `languages.artist_main_language()`, the
Languages step's own proposal rule (Монеточка's "Заново", 2026-12-03) -, letters only one language has - Bulgarian's ъ before a
consonant too -, those letters in the artist's other names (`artist_letters`: its name and songs' titles,
so Тіна Кароль, born in Russia, is Ukrainian), the artist's origin, or a guess). All but the last two are ticked at first and taken by the
`latin_forms` automation rule, on by default (owner, 2026-11-22); the step is one of
`CLEAN_UP_STEPS` since the owner approved a sample (2026-11-25). A name is stored in its own alphabet (owner, 2026-11-12); a Belarusian
one in Cyrillic, its Latin form in Belarusian Lacinka, even when the upload is in Lacinka; what a
band itself writes in Latin stays, the Cyrillic as another title (data-model.md). Search treats them as names, matching as synonyms / second titles:
code that hands an artist's synonyms to matching passes `artist_match_synonyms(artist)`, not
`artist.synonyms` (as a list of names: `artist_synonyms(artist)`; any synonyms text is split by
`artist_credits.split_synonyms()`, never by hand). Details: `docs/data-model.md`.

## `genres.py`

`genres.py` — `songs.genre` (migration 0013), read by Leina Radio's song radio: genres
comma-separated, main one first, **one spelling per genre** across the database (the phone only
matches equal names). Every write goes through `clean_genres()` / `set_song_genre()`
(MusicBrainz's genre list `src/config/musicbrainz_genres.txt`, `GENRE_SYNONYMS`, then the
spelling music.db already uses); never assign `song.genre` raw text.

## `languages.py` - languages and origins

`languages.py` — `songs.language` (Leina Radio's stats "Języki" and search use the exact value):
ISO 639-3 codes, one per language ([ADR-0008](../decisions/0008-language-codes.md); macrolanguages as such - `zho`, `nor`,
`hbs` beside `hrv` / `srp`), several joined by " / " (`eng / jpn`), `LANGUAGE_UNKNOWN` `"und"` the
imports' placeholder, `LANGUAGE_INSTRUMENTAL` `"zxx"` = no words, ISO's local-use range for what it
has no code for (`qiv` invented, `qpl` pseudo-Latin, `qpd` Podlachian, `constants.LANGUAGE_NAMES`).
Leina Radio shows each code's name in its own language
([handoff](../handoffs/language-codes-for-musicdatabaseapp.md)). The detection rules work in
codes too; a name is only shown (`language_name()` / `language_label()`, "jpn (Japanese)") or read
(`language_code()`: ISO 639-1 / -2 / -3 codes, pycountry's English names, `LANGUAGE_NAMES`,
`LANGUAGE_SYNONYMS`, other ISO codes of one language through `LANGUAGE_CODE_ALIASES`).
Unlike genres, cleaning needs no database: `Song`'s `@validates("language")` runs
`utils/common/language_names.clean_language()` on every ORM write, so a typed or sent name is
stored as its code (a name with no code is kept as written). Older rows: Manage database →
"Unify language and country names" (`utils/ui/language_review.py`, `languages.spelling_fixes()`);
a new synonym needs it run once. Leina Radio's language corrections are compared as codes
(`inbox_field_corrections.same_value(..., column)`). `romanize.py` and `transliteration.py` key
on the codes as well.
`artists.origin` the same way (`Artist`'s validator → `utils/common/origin_names.clean_origin()`):
"Country - Region - City", the country in one English form (owner, 2026-11-19: translated for
display later, one form stored; `ORIGIN_COUNTRY_SYNONYMS`, pycountry with `ORIGIN_COUNTRY_NAMES`),
the UK's countries as "United Kingdom - England", "City, Country" turned around, the old "#"
dropped, junk from mp3 tags cleared. Leina Radio takes the part before the first " - " as the
country. Filled by Fill missing data →
"Languages" (same file; only for a song whose lyrics are stored or that every lyrics module on has
answered for, however long ago - `lyrics_store.songs_missing_lyrics(..., songs=, retry=False)`;
the rest wait for the Lyrics step unmarked, whether it runs or not (owner, 2026-12-15), but not a
song that step is done with, which it never asks a module turned on later (340 waited for good,
2026-12-24) - `_after_lyrics()`; then at most "Max songs to process per fetch" a run, local modules too, the
rest unmarked for the next run - unattended, a run starts at a random place of the list, and a song
is marked done once every module answered, found or not, but not when one couldn't be asked: until
2026-12-23 the timer marked none it found nothing for and asked about the same ~60 songs every
run, 299 of 315 runs saving nothing; the `get_language()` kind: the stored lyrics read by langdetect with the
owner's rules in `language_names.song_language()` - alphabet and letters narrow the field, each
line counts once, the stanzas vote, a text holding a translation isn't read, a few languages
langdetect lacks come from their letters / words (`LANGUAGE_MARKS`), a reading where it puts
them (Hungarian, Slovenian, ...) is sure only with that language's own words (`LANGUAGE_PROOF_WORDS`),
invented ones never, the
ex-Yugoslav languages go by country and year (`YUGOSLAV_COUNTRIES`; neither known = asked at the
end: typed now or looked up again once the artist's origin is known) -, Musixmatch, MusicBrainz's
work (`never_sure`: the work's language, an instrumental cover's too), last YouTube's audio language of the song's own video (`youtube_language_fetcher`, the
Data API with `YOUTUBE_API_KEY` only, ~1/3 of videos, ~94% right: `never_sure`, always the
owner's review list) - `docs/agent-notes/discovery-modules.md`). A Run all step, in
`LOOKUP_STEPS` but off for the timer by default (`AUTOMATION_STEPS_OFF_BY_DEFAULT`; the owner
turned it on in Settings → "Automation" on 2026-12-15, once it waited for Lyrics and took the
per-run cap - see "Run all" in [clean-up-steps.md](clean-up-steps.md)).
