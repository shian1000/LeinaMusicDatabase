import importlib.util
import logging
import logging.handlers
import math
import os
import re
import shutil
import subprocess
import sys
import time
from difflib import SequenceMatcher
from pathlib import Path

import questionary
from googleapiclient.errors import HttpError
from utils.youtube.yt_cache import save_cache, song_key
from utils.youtube.yt_cache import load_cache, init_cache, clear_cache, update_cache_songs
from utils.common.text_utils import remove_brackets, similarity, scaled_similarity_threshold
from utils.common.normalizer import APOSTROPHES, fold_diacritics, normalize
from utils.common.title_patterns import BRACKETED
from utils.youtube.transliteration import is_transliterable, transliterate
from utils.database.database_sessions import submit_global_database_session
from utils.common.debug import LOG_BACKUP_COUNT, LOG_MAX_BYTES, flog
from utils.common import trace
from settings import Settings
from config.constants import (
    FULL_ALBUM_MIN_DURATION_S, NO_VIDEO_SENTINEL, PROJECT_ROOT, VERSION_KIND_LABELS, VERSION_OTHER, YOUTUBE_REGION, YTDLP_SEARCH_TIMEOUT,
)
from utils.database.song_kinds import strip_full_album_marker
from utils.common.version_names import read_version, video_names_version
import json
from utils.common.artist_credits import split_synonyms


SCOPES = ["https://www.googleapis.com/auth/youtube"]

TOKEN_PATH = str(PROJECT_ROOT / ".secrets" / "token.json")
CLIENT_SECRET_PATH = str(PROJECT_ROOT / ".secrets" / "client_secret.json")

# NO_VIDEO_SENTINEL ("N/A", confirmed: no video at all) lives in config/constants.py


class QuotaExceededError(Exception):
    """The YouTube Data API's daily quota is used up: stop for today, keep the progress."""


class SearchUnavailable(Exception):
    """yt-dlp's search didn't answer (timed out, no binary): nothing is known
    about the song's video - not the same as finding none."""

# Dedicated, always-on log file for the "reuse/validate/persist
# Song.youtube_video_id" flow in create_yt_playlist() — separate from the
# app-wide debug.log (utils.common.debug), which is silent unless a `.debug`
# file is present, so a stale/invalid stored link or a failed DB write is
# still traceable after the fact without the user needing to have debug mode
# on ahead of time. Rotated like debug.log (2 MB, 3 old files).
_LOG_PATH = PROJECT_ROOT / "youtube_link_cache.log"
_logger = logging.getLogger("youtube_link_cache")
if not _logger.handlers:
    _handler = logging.handlers.RotatingFileHandler(
        _LOG_PATH, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUP_COUNT, encoding="utf-8")
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    _logger.addHandler(_handler)
    _logger.setLevel(logging.INFO)
    _logger.propagate = False

HQ_KEYWORDS = ["hq", "hd", "high quality", "official audio", "audio", "remaster", "flac", "320", "official"]
# "official" is a genuine trust signal on its own, not just as part of
# "official audio" — being confirmed official content and being in the
# less-preferred video format are two separate axes, but previously only
# the format axis (VIDEO_KEYWORDS' penalty) was tracked, so a video
# correctly labeled "[Official Music Video]" scored *worse* than a random,
# unlabeled fan upload that said nothing distinguishing at all. Real case:
# Foals - 2001, a bare-number title where every candidate ties at 1.0
# relevance/artist_relevance (so quality alone decides) — the real official
# video used to score -1 (video penalty, no offsetting signal) while a
# random lyric video and an unlabeled "'2001'" upload both coasted to 0
# purely by not saying anything. "official" already dedupes against
# "official audio"/"official mv" via _non_overlapping_hits (a hit wholly
# contained in another hit from the same list doesn't double-count), so
# this doesn't change scoring for anything already covered by those.
# Keywords that suggest we should deprioritize (lower = worse). "track by
# track" (a band explaining/promoting an album track, not the track itself)
# joins the same category as "react"/"review"/"teaser" — content *about* the
# song, not the song. Real case: Rival Sons - Darkfighter, where a "Track by
# Track" promo video only barely lost to the real official audio (margin
# 0.29) on view count alone before this — the same fragile-near-tie shape
# fixed for Daði Freyr, but for "isn't music at all" rather than "isn't the
# canonical arrangement". "club edit" joins for the same reason as "remix" —
# a genuinely different mix of the track, not the plain one. Real case:
# Betoko - Breaking (Original Mix) — a "(Club Edit)" upload, distributed to
# a Topic channel with its own `track` metadata, tied 1.0/1.0
# relevance/artist_relevance with the real "(OKO Recordings)" upload (an
# artist-channel upload with no official-release metadata at all) and won
# purely on the unconditional official-release quality bonus — see that
# bonus's own gating fix below for why this keyword alone wasn't enough.
# "reaction" joins "react" as its own explicit entry (rather than relying on
# "react" substring-matching it) now that keyword matching requires a whole
# word — see _keyword_present()'s docstring for why plain substring matching
# was retired.
LQ_KEYWORDS = ["concert", "tour", "performance", "session", "acoustic", "cover", "karaoke", "instrumental", "remix", "club edit", "sped up", "slowed", "nightcore", "8d audio", "bass boosted", "demo", "dub", "orchestra", "orchestral", "react", "reaction", "review", "teaser", "eurovision version", "high tone", "track by track"]
# Titles matching these are content *explaining/analyzing* the song, not a
# recording of it at all — unlike LQ_KEYWORDS above (still real recordings
# of the song, just a different arrangement/quality), these fully
# disqualify a candidate (relevance forced to 0, see score_result()) rather
# than just costing it a quality tiebreak. That distinction matters
# structurally: `quality` only ever breaks a tie between candidates already
# sharing the top relevance score — it can never rescue a search where the
# *only* candidate at 1.0 relevance is the wrong kind of content. Real case:
# Taco Hemingway - "Fuck Your List" is age-restricted and invisible to
# anonymous search entirely (verified against every yt-dlp `player_client`
# option — see search_video_ytdlp()'s docstring), so a "Tłumaczenie Taco
# Hemingway - Fuck Your List | LyricsTranslationTV" video (a lyrics
# translation, not the song) was the *only* candidate whose title
# title-contained the exact expected title — no quality penalty, however
# large, could have stopped it from winning, since nothing else tied its
# relevance for `quality` to even be consulted against.
NOT_THE_SONG_KEYWORDS = ["tłumaczenie", "lyrics translation"]
# "live"/"na żywo" get a bigger penalty than the rest of LQ_KEYWORDS: a live
# recording is essentially never the plain studio version (unlike, say, an
# "acoustic" cut, which occasionally *is* the canonical release), so it
# deserves to reliably outweigh a moderate popularity edge, not just barely
# tip the balance. Real case: Daði Freyr - Bitte's official video (235K
# views) only barely beat a live recording (23K views) at the old uniform
# -1 weight — a coincidence away from picking the live version instead.
# "woodstock" is grouped in here too — Poland's Pol'and'Rock/Woodstock
# festival is a live-performance event, and its name shows up in tags/titles
# in many forms ("Woodstock", "#Woodstock2016", "woodstock") that a plain
# lowercased substring check already catches without listing each variant.
# "jools holland" is the same shape of gap as "woodstock": a specific,
# unambiguous live-performance venue whose own name carries no English
# "live"/"concert" word at all. Real case: Benjamin Clementine - Cornerstone
# — the real official video (7Dc5BQ31iLw, 6.7M views) lost to a BBC "Later...
# with Jools Holland" clip (CJJNl1p-PGA, 1.2M views, quality 5.06 vs 4.83)
# purely because the official video's own "(Official Video)" tag cost it the
# VIDEO_PENALTY while the Jools Holland clip incurred no LQ penalty at all
# and even picked up an HQ bonus from "HD" (BBC Two HD).
# "when in rome" is the same shape again — Genesis' "When in Rome 2007" is a
# specific, named live concert film/DVD whose own title carries no "live"
# wording. Real case: Genesis - Firth Of Fifth — a "..., I Know What I Like
# (When in Rome 2007)" reupload (11.3M views) had no LQ penalty at all and
# nearly outscored the real official audio purely on view count; the
# official audio still won that particular run, but only because it happened
# to be in the fetched candidate pool — a less popular or absent official
# candidate would have lost to this the same way Jools Holland did.
STRONG_LQ_KEYWORDS = ["live", "na żywo", "woodstock", "jools holland", "when in rome"]
STRONG_LQ_PENALTY = 3
VIDEO_KEYWORDS = ["official video", "music video", "mv", "official mv", "video clip"]
# Lowered from -2: being a video instead of an audio-only upload isn't
# itself evidence of being the *wrong* content, just a format preference —
# but at -2 it was heavily enough weighted to make the correct, far more
# popular official video lose to an obscure alternate cut just for being a
# video (e.g. Måneskin's 230M-view official video losing to an 8.9M-view
# "Eurovision Version" reupload that triggered no penalty at all).
VIDEO_PENALTY = 1
# Phrases that are an especially strong, unambiguous "this is the real,
# official, unedited upload" signal — trusted with a bigger bonus than the
# generic HQ_KEYWORDS list. "oficjalny odsłuch albumu" is Polish for
# "official album listen" (a label's official full-album premiere upload).
HIGH_TRUST_KEYWORDS = ["oficjalny odsłuch albumu"]
HIGH_TRUST_BONUS = 4

# Generic descriptor words that don't identify a *specific* version on their
# own — used to filter noise out of a DB title's bracket content before
# treating it as a "which exact version" selector (see _selector_tokens()).
# Built from the keyword lists above plus common remix/version vocabulary,
# so a bracket that's just ordinary branding ("Official Video", "HD") never
# gets treated as a meaningful selector — only bracket content with real,
# specific identifying words left over (a named remixer, a collaborator)
# does.
_SELECTOR_STOPWORDS = {
    word
    for phrase in HQ_KEYWORDS + LQ_KEYWORDS + STRONG_LQ_KEYWORDS + VIDEO_KEYWORDS + HIGH_TRUST_KEYWORDS
    for word in phrase.split()
} | {"remix", "mix", "edit", "extended", "radio", "club", "vip", "feat", "ft", "featuring", "prod", "the", "and", "of", "with", "by"}
SELECTOR_MATCH_BONUS = 3
# Words naming which cut of a song a bracket asks for. A DB title asking for
# one ("(DJ Koze radio edit)") against a candidate naming another ("(DJ Koze's
# Disco Edit)") is a different recording even with the same remixer, so the
# candidate is scored like an alternate version (see _version_conflict()).
# Real case: Låpsley - Operator, the disco edit (official-release metadata,
# selector bonus for "Koze") beat the radio edit on those bonuses alone.
VERSION_KIND_WORDS = frozenset({"radio", "disco", "club", "extended", "original", "vip", "dub", "instrumental",
                                "acoustic", "unplugged", "short", "dance", "piano"})
# Quality bonus per featured artist (additional_song_artists role 'feat')
# whose name shows up in a candidate's title/tags/channel. Only a tiebreak,
# never required: uploads routinely drop the "(feat. X)" credit entirely.
FEAT_ARTIST_BONUS = 1

# Baseline minimum title relevance a candidate must have to be accepted at
# all (see _min_relevance_for — short titles require a much higher bar than
# this). Without this, two candidates that both score 0 on the keyword lists
# above are indistinguishable, so a completely unrelated video could "win"
# just by being returned first. Gating on title (rather than artist+title
# combined) matters: a wrong song by a same-named artist, or a wrong video
# that merely shares a caption like "[Save Ukraine - #StopWar]" with the
# requested title, can still look deceptively similar once the artist name
# or shared junk text is folded into one comparison string.
MIN_RELEVANCE = 0.5

# Minimum artist_relevance a candidate must clear to be picked at all, on
# top of (never instead of) the title relevance gate above. The title-only
# gate (see score_result()'s docstring for why relevance is title-only) has
# a blind spot: a completely unrelated song by a completely unrelated
# artist can still pass it on title alone, by coincidence. Real case: Taco
# Hemingway - "Fuck Your List" is age-restricted and invisible to anonymous
# search entirely (see search_video_ytdlp()'s docstring). Once the one
# candidate that did title-match ("Tłumaczenie ... | LyricsTranslationTV",
# a translation video, not the song — see NOT_THE_SONG_KEYWORDS) is
# disqualified, the next-best title match was "Fuck ya list" by "Paccman
# chico" — an entirely unrelated artist, relevance 0.85 from coincidental
# character overlap with "Fuck Your List", but artist_relevance only 0.29.
# Rejecting that (reporting no match, which is what happens when the
# genuine video is unreachable) is safer than confidently adding a wrong
# song. 0.35 sits well above that 0.29 and well below every legitimate
# candidate's artist_relevance across the existing regression suite (a real
# title/channel match — even a heavily decorated one, or one relying on
# containment rather than a raw ratio — clears at least ~0.5 in every case
# checked).
MIN_ARTIST_RELEVANCE = 0.35
# The artist_relevance below which a title only contained in the candidate's
# (not alike as a whole) doesn't count - score_result()
CONTAINED_TITLE_MIN_ARTIST_RELEVANCE = 0.75

# Unicode ranges for scripts written without spaces between words/characters
# (hiragana/katakana, CJK ideographs, hangul syllables). Titles in these
# scripts need substring-containment matching instead of whole-word regex
# matching, since there's no word boundary to anchor on.
_NO_SPACES_SCRIPT = re.compile(r"[぀-ヿ㐀-鿿가-힯]")


def _keyword_present(keyword: str, text: str) -> bool:
    """Whether `keyword` appears in `text` as a whole word/phrase, not merely
    as a substring of a longer, unrelated word. Used for every keyword list
    in this file (HQ/LQ/STRONG_LQ/VIDEO/HIGH_TRUST/NOT_THE_SONG) — plain `kw
    in text` was the check here until a real case exposed it as unsafe: `Al
    Di Meola - Double Concerto`'s real Topic-channel upload (bare title
    "Double Concerto") silently took LQ_KEYWORDS' "concert" entry as a hit,
    because "concert" is a literal substring of "Concerto". This had always
    been true, but stayed harmless as long as the official-release quality
    bonus applied unconditionally (see that bonus's own docstring) — gating
    the bonus on "no LQ hit at all" (to fix a different real case, Betoko -
    Breaking) suddenly made this latent false positive decisive, dropping
    the real upload's quality enough to lose to an unrelated live recording.
    Every existing keyword-list entry is a real word or phrase on its own
    (never intended to match as a fragment of some other word), so this is a
    strictly more correct check everywhere it's used, not a narrower one for
    just this case — the existing dedup in `_non_overlapping_hits()` (e.g.
    "audio" inside "official audio") still works unchanged, since those are
    cases of one *whole word* being a phrase's own substring, which a word
    boundary still finds on both sides of the space.
    """
    return re.search(r"\b" + re.escape(keyword) + r"\b", text) is not None



# ---------------------------------------------------------
# AUTHENTICATION
# ---------------------------------------------------------
# Google's client libraries are imported where they're used: loading them takes
# about a second, which every start of the app and the timer paid

def _oauth_client_id() -> str | None:
    try:
        with open(CLIENT_SECRET_PATH) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return (data.get("installed") or data.get("web") or {}).get("client_id")


class YouTubeLoginError(Exception):
    """No usable YouTube login and none can be made here and now - the
    message says why. Raised instead of opening a login that would hang."""


def _browser_login_possible() -> bool:
    """The OAuth flow waits for a browser on this machine to come back to a
    localhost port; in an ssh session without a display (MusicDatabase-
    Remote.sh) nothing ever does, and the app hangs."""
    over_ssh = bool(os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY"))
    has_display = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    return has_display or not over_ssh


def _saved_credentials():
    """The saved token, or None when there's none, it can't be read, or it
    belongs to another OAuth client (client_secret.json replaced, e.g. after
    its Google Cloud project was deleted: such a token only gets "Project ...
    has been deleted" errors)."""
    from google.oauth2.credentials import Credentials

    if not os.path.exists(TOKEN_PATH):
        return None
    try:
        creds = Credentials.from_authorized_user_file(TOKEN_PATH, SCOPES)
    except (OSError, ValueError) as exc:
        flog(f"[YouTube login] {TOKEN_PATH} unreadable: {exc}")
        print("The saved YouTube login can't be read - logging in again.")
        return None
    if creds.client_id != _oauth_client_id():
        print("The saved YouTube login is for another OAuth client - logging in again.")
        return None
    return creds


def get_youtube_service():
    """Authenticate and return a YouTube API service instance.
    YouTubeLoginError when Google can't be reached to refresh the login (a
    network problem isn't a reason to log in again) or a browser login is
    needed where none can happen (ssh without a display)."""
    from google.auth.exceptions import RefreshError, TransportError
    from google.auth.transport.requests import Request
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    creds = _saved_credentials()
    if creds and creds.valid:
        return build("youtube", "v3", credentials=creds)

    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except TransportError as exc:
            flog(f"[YouTube login] refresh failed, network: {exc}")
            raise YouTubeLoginError(f"Can't reach Google to refresh the YouTube login ({exc}). "
                                    "Check the connection and try again.") from exc
        except RefreshError as exc:
            # Revoked or expired for good (e.g. "invalid_grant": an OAuth app
            # left in "Testing" loses it after 7 days) - only a new login helps
            flog(f"[YouTube login] refresh refused: {exc}")
            print(f"The saved YouTube login no longer works ({exc}) - logging in again.")
            creds = None

    if not creds or not creds.valid:
        if not _browser_login_possible():
            raise YouTubeLoginError(
                "YouTube needs a new login in a browser, which can't open over ssh. "
                "Run this once on the computer's own desktop, then try again here.")
        print("Opening a browser to log in to YouTube...")
        flow = InstalledAppFlow.from_client_secrets_file(CLIENT_SECRET_PATH, SCOPES)
        creds = flow.run_local_server(port=0)

    # Save token for next time
    with open(TOKEN_PATH, "w") as token:
        token.write(creds.to_json())
    os.chmod(TOKEN_PATH, 0o600)
    return build("youtube", "v3", credentials=creds)


# ---------------------------------------------------------
# RUNNING YT-DLP
# ---------------------------------------------------------

def ytdlp_command() -> list[str]:
    """How to start yt-dlp: the venv's own first (the one ytdlp_update keeps
    current - there is none on the system PATH here), then one on PATH, then
    `python -m yt_dlp`. Plain "yt-dlp" when none is found, so the caller's
    FileNotFoundError says it's missing."""
    venv_ytdlp = Path(sys.prefix) / "bin" / "yt-dlp"
    if venv_ytdlp.exists():
        return [str(venv_ytdlp)]
    on_path = shutil.which("yt-dlp") or shutil.which("yt-dlp.exe")
    if on_path:
        return [on_path]
    if importlib.util.find_spec("yt_dlp") is not None:
        return [sys.executable, "-m", "yt_dlp"]
    return ["yt-dlp"]


def run_ytdlp(args: list[str], **kwargs) -> subprocess.CompletedProcess:
    """Runs yt-dlp with `args` (keyword arguments go to subprocess.run). The venv's bin goes first on
    PATH, so yt-dlp finds the venv's deno for YouTube's JS challenges also
    when the venv isn't activated (`venv/bin/python main.py`)."""
    env = os.environ.copy()
    venv_bin = Path(sys.prefix) / "bin"
    if venv_bin.is_dir():
        env["PATH"] = os.pathsep.join(filter(None, [str(venv_bin), env.get("PATH")]))
    started = time.monotonic()
    outcome = "failed"
    try:
        result = subprocess.run([*ytdlp_command(), *args], env=env, **kwargs)
        stdout = getattr(result, "stdout", None)
        errors = ytdlp_errors(result) if isinstance(getattr(result, "stderr", None), str) else ""
        outcome = (f"exit {getattr(result, 'returncode', '?')}, "
                   f"{len(stdout.splitlines()) if isinstance(stdout, str) else '?'} line(s)"
                   + (f", {trace.short(errors)}" if errors else ""))
        return result
    except subprocess.TimeoutExpired:
        outcome = f"timed out after {kwargs.get('timeout')}s"
        raise
    finally:
        # Every run, from verbosity 1 (Settings -> Debug log): which ones an import repeats
        elapsed = time.monotonic() - started
        trace.Calls.ytdlp_runs += 1
        trace.Calls.ytdlp_seconds += elapsed
        trace.mlog(f"[yt-dlp] {elapsed:.2f}s {outcome}: {trace.short(' '.join(args))}", trace.TRACE)


# ---------------------------------------------------------
# DOWNLOADING VIDEOS
# ---------------------------------------------------------

def download_youtube_video(url: str, output_dir: str | None = None) -> str | None:
    """Download a video from a YouTube link using yt-dlp."""
    link = (url or "").strip()
    if not link:
        print("  ✖ No link provided")
        return None

    target_dir = output_dir or str(Path(__file__).resolve().parents[3] / "import")
    Path(target_dir).mkdir(parents=True, exist_ok=True)

    output_template = str(Path(target_dir) / "%(title)s.%(ext)s")
    command = [
        "--no-playlist",
        "-x",
        "--audio-format",
        "mp3",
        "--audio-quality",
        "0",
        "-o",
        output_template,
        "--print",
        "after_move:filepath",
        link,
    ]

    print(f"\nDownloading from: {link}")
    try:
        result = run_ytdlp(
            command,
            capture_output=True,
            text=True,
            timeout=1800,
        )
    except FileNotFoundError:
        print("  ✖ yt-dlp is not installed or not available on PATH")
        return None
    except subprocess.TimeoutExpired:
        print("  ✖ Download timed out")
        return None

    if result.returncode != 0:
        error_output = (result.stderr or result.stdout).strip()
        if error_output:
            print(f"  ✖ Download failed: {error_output}")
        else:
            print("  ✖ Download failed")
        return None

    downloaded_path = None
    for line in result.stdout.splitlines():
        candidate = line.strip()
        if candidate:
            downloaded_path = candidate

    if downloaded_path:
        print(f"  ✔ Downloaded: {downloaded_path}")
    else:
        print("  ✔ Download completed")

    return downloaded_path


# ---------------------------------------------------------
# PLAYLIST CREATION
# ---------------------------------------------------------

def create_playlist(youtube, title: str, description: str = "") -> str:
    """Create a YouTube playlist and return its ID."""

    request_body = {
        "snippet": {
            "title": title,
            "description": description
        },
        "status": {"privacyStatus": "private"}
    }

    response = trace.api_call(youtube.playlists().insert(
        part="snippet,status",
        body=request_body
    ), f"playlists.insert {title!r}")

    playlist_id = response["id"]
    print(f"Created playlist with ID: {playlist_id}")
    return playlist_id


# ---------------------------------------------------------
# SEARCHING VIDEOS
# ---------------------------------------------------------

def _bracket_selector_hints(title: str) -> list[str]:
    """Extract bracket-wrapped text from a DB title before _relevance_text()
    discards it for good.

    Bracketed text is stripped for the main relevance comparison because
    it's *usually* disposable annotation ("[Official Video]", "[WIDEO]") —
    but sometimes it's the opposite: the specific version being asked for.
    Real case: DB title "Get Back (Lorin Rymbu & Denis Rynda Remix
    Extended)" — stripping the bracket for relevance meant *any* remix of
    "Get Back" scored identical 1.0 relevance, so a completely different
    remix won. Rather than guessing up front whether a given bracket is
    junk or a meaningful selector (the two look identical syntactically),
    keep what's stripped and check it separately in score_result() against
    the *candidate's* own (unstripped) title/tags — see _selector_tokens().
    """
    return [m.strip() for m in re.findall(BRACKETED, title) if m.strip()]


def _selector_tokens(hint: str) -> set[str]:
    """Reduce a bracket hint to its specific, identifying words.

    Generic branding words ("Official", "Video", "Remix", "Extended", ...)
    are filtered via _SELECTOR_STOPWORDS, so a plain "[Official Video]"
    bracket reduces to an empty set (never treated as a meaningful selector
    to match against), while "Lorin Rymbu & Denis Rynda Remix Extended"
    reduces to the actual identifying names: {"lorin", "rymbu", "denis",
    "rynda"}.
    """
    words = re.findall(r"\w+", hint.lower())
    return {w for w in words if w not in _SELECTOR_STOPWORDS and len(w) > 2}


def _version_conflict(title: str, artist: str, candidate_title: str) -> bool:
    """Whether the DB title's brackets name a kind of version
    (VERSION_KIND_WORDS) that the candidate lacks while naming another one.
    Words of the bare title and of the artist don't count on the candidate's
    side: "Radio Ga Ga (Extended)" isn't contradicted by "Radio Ga Ga"."""
    wanted = {w for hint in _bracket_selector_hints(title)
              for w in re.findall(r"\w+", hint.lower()) if w in VERSION_KIND_WORDS}
    if not wanted:
        return False
    own = set(re.findall(r"\w+", f"{remove_brackets(title)} {artist}".lower()))
    named = {w for w in re.findall(r"\w+", candidate_title.lower()) if w in VERSION_KIND_WORDS} - own
    return bool(named - wanted) and not wanted <= named


def _relevance_text(text: str) -> str:
    """Strip bracketed annotations, hashtags, and apostrophe variance before
    comparing titles/artists.

    DB titles/video titles often carry junk like "[Official Video]" or
    "[Save Ukraine - #StopWar]" that isn't part of the song's identity. If
    two unrelated videos both happen to carry the same bracketed tag, a
    plain similarity check on the raw strings would rate them as similar
    for the wrong reason, so that text is dropped before comparing.

    Apostrophes are stripped entirely (not just normalized to one style) —
    real case: DB title "Ain't Messin' 'Round" against a candidate titled
    "Ain't Messin 'Round" (missing the first apostrophe) scored relevance
    0.69, not 1.0, because that single missing character breaks both the
    whole-word containment match and depresses the similarity ratio — enough
    for a much worse, but exactly-punctuated, candidate to outrank it before
    quality is ever consulted. Reuses `normalizer.APOSTROPHES`, the same
    apostrophe-variant set already trusted elsewhere in the app for exactly
    this kind of fuzzy match (`rule_apostrophe_and_common_word_diff`).
    """
    text = remove_brackets(text)
    text = re.sub(r"#\w+", "", text)
    text = re.sub(f"[{re.escape(APOSTROPHES)}]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _collapse_repeated_letters(text: str) -> str:
    """Collapse runs of 2+ identical letters to a single one.

    Tolerates the common doubled-letter typo/spelling-variant pattern (DB
    title "Pompei" vs the real "Pompeii") as one more relevance signal,
    without loosening the relevance bar itself for short titles in general —
    this is applied equally to both sides of the comparison, so it only
    helps when a title is otherwise an exact match modulo a repeated letter,
    not a blanket relaxation of what counts as similar. Real case: "Bastille
    - Pompei" scored 0.50 relevance against the real "Pompeii" (needed 0.85
    for a title this short — see _min_relevance_for) purely from that single
    missing letter; collapsed, both become "Pompei" and match exactly. This
    matters more for short titles specifically because a single-character
    difference is a much larger fraction of a short string's similarity()
    ratio than of a long one's — the same scaled threshold that protects
    short titles from false positives also makes them brittle to this exact
    kind of minor, legitimate spelling variance.
    """
    return re.sub(r"(.)\1+", r"\1", text)


def _drop_punctuation(text: str) -> str:
    """Punctuation as spaces, collapsed - "kochasz, to" == "Kochasz To".
    A punctuation-only title (":/") is kept as it is, it has nothing else."""
    dropped = re.sub(r"\s+", " ", re.sub(r"[^\w\s]|_", " ", text)).strip()
    return dropped or text


def _text_containment(expected: str, candidate: str) -> float:
    """How much of `expected` shows up intact inside `candidate`.

    A plain whole-string similarity() ratio unfairly penalizes a short,
    exact title buried in a longer, decorated candidate title (e.g. title
    "As" vs candidate "Gosia Kunc - As" scores only ~0.24 on similarity()
    alone, despite being an exact match) — the surrounding text dilutes the
    ratio. This checks containment directly instead. Used for both title and
    artist relevance — the same dilution problem hits artist matching too
    (e.g. a real official upload titled "... // Official Music Video // AFM
    Records" scored lower artist_relevance than a short, undecorated reaction
    video's title, purely from the extra branding text diluting the ratio).

    For space-delimited scripts, containment only counts if `expected`
    appears as a whole word/phrase, not merely as a substring of a longer
    word — otherwise a short title like "As" would spuriously "contain-match"
    inside an unrelated candidate like "Asian Kungfu Generation - ...".
    Scripts written without spaces (CJK/hangul) have no such word boundary to
    anchor on, so a contiguous-run match is used instead; that's safe there
    because each character carries far more information than a Latin one, so
    short runs aren't the coincidental-substring risk they are in English.
    """
    if not expected:
        return 0.0
    if _NO_SPACES_SCRIPT.search(expected):
        match = SequenceMatcher(None, expected.lower(), candidate.lower()).find_longest_match(
            0, len(expected), 0, len(candidate)
        )
        return match.size / len(expected)
    # Punctuation at either end is dropped first: \b next to it needs a word
    # character on the other side, so a title ending in "!" ("O, matko!")
    # could never contain-match and lost to a bare "O Matko (Live)" on
    # similarity - and "Jr." shouldn't need the uploader's dot either.
    core = re.sub(r"^\W+|\W+$", "", expected.lower())
    if not core:
        return 0.0
    pattern = r"\b" + re.escape(core) + r"\b"
    return 1.0 if re.search(pattern, candidate.lower()) else 0.0


def _normalize_multi_artist_punctuation(text: str) -> str:
    """Treat comma/slash/ampersand as interchangeable multi-artist separators.

    A DB artist field for a collaboration and a candidate's own title/channel
    name often list the same artists with different punctuation conventions
    — DB `"Waglewski, Fisz, Emade"` (comma-separated) vs. the real Topic
    channel's display name `"Waglewski / Fisz / Emade - Topic"`
    (slash-separated). Real case: this punctuation-only difference dropped
    `artist_relevance` to 0.741 for the genuine Topic-channel upload while an
    unrelated "(live Frytka Off)" reupload — whose title happens to spell the
    names with plain spaces, no punctuation at all — scored 0.833 purely from
    being textually closer to the comma-separated DB spelling. Since
    `artist_relevance` is compared *before* `quality` in score_result()'s sort
    tuple, that was enough to pick the live recording over the Topic-channel
    upload despite `quality` correctly ranking them the other way around
    (+3.33 vs -2.77) — see docs/agent-notes/youtube-search-matching.md's
    "SLAUGHTER TO PREVAIL" case for the same tuple-ordering failure shape.
    Used as an extra `max()` candidate in `_artist_relevance_for()`, not a
    destructive rewrite, so this only ever adds a way to match, never
    loosens what already matched.
    """
    return re.sub(r"\s+", " ", re.sub(r"[,/&]", " ", text)).strip()


def _artist_channel_handle_match(expected: str, channel_clean: str) -> float:
    """A channel *handle* often concatenates the artist name with a suffix
    and no separator at all (e.g. `"sunsaymusic"`, or the already-documented
    `"ElvisCrespovevo"` tag in the Suavemente case) — squeezed together with
    no word boundary, `_text_containment()`'s whole-word requirement can
    never match it (`\\bsunsay\\b` doesn't match inside "sunsaymusic": there's
    no boundary before the "m"). Real case: SunSay's real channel is
    literally `"sunsaymusic"` — the correct, bare-title Topic-style upload
    there only ever scored artist_relevance ~0.71 via plain similarity(),
    while a wrong candidate whose own *title* spells "SunSay" as a separate
    word scored a full 1.0 via ordinary containment. Since artist_relevance
    is compared *before* `quality` in score_result()'s sort tuple, the wrong
    candidate won even though `quality` (view count, official-release
    metadata) decisively favored the right one. Squeeze both sides (strip
    spaces) and check a plain prefix match instead — safe because it only
    ever adds a match for a channel that starts with the *exact* artist
    name, never loosens an existing match.
    """
    squeezed_expected = re.sub(r"\s+", "", expected.lower())
    squeezed_channel = re.sub(r"\s+", "", channel_clean.lower())
    if squeezed_expected and squeezed_channel.startswith(squeezed_expected):
        return 1.0
    return 0.0


# Separators between individual names in a combined "A ft. B" / "A, B, C"
# artist field. Deliberately case-insensitive and tolerant of an optional
# trailing "." ("feat"/"feat.", "ft"/"ft.") — real DB/candidate spellings
# aren't consistent about the period.
_MULTI_ARTIST_SEPARATOR = re.compile(r"\s*(?:,|/|&|\bfeat\.?\b|\bft\.?\b|\bfeaturing\b|\bx\b|\bvs\.?\b)\s*", re.IGNORECASE)


def _multi_artist_tokens(expected: str) -> list[str]:
    """Split a combined multi-artist field into its individual name tokens —
    only returned when there genuinely are 2+ names (a plain single-artist
    name with no separator returns `[]`), so callers can treat an empty
    result as "not a collab field, don't apply this mechanism".
    """
    parts = [p.strip() for p in _MULTI_ARTIST_SEPARATOR.split(expected) if p.strip()]
    return parts if len(parts) > 1 else []


def _multi_artist_names_all_present(expected: str, haystack: str) -> float:
    """1.0 when every individual name in a combined "A ft. B" artist field is
    present (as a whole word/phrase, via `_text_containment()`) *somewhere*
    in `haystack` — not necessarily adjacent to each other or in the DB's own
    order, unlike every other check in `_artist_relevance_for()`. Real
    uploads routinely split a "ft."/"feat." credit across the song title
    itself (e.g. `"Drenchill - Freed from Desire ft. Indiiana"` — the primary
    and featured artist end up on opposite sides of the title), and the
    connector word varies ("ft." vs "feat." vs a bare comma) — no amount of
    whole-phrase containment or punctuation normalization
    (`_normalize_multi_artist_punctuation()`) can bridge either gap, since
    both assume the names stay adjacent.

    Real case: `Drenchill ft. Indiiana - Freed From Desire` — every real
    upload spelled the credit differently enough (`"... ft. Indiiana"`,
    `"... (feat. Indiiana)"`, `"..., Indiiana"`) to score only 0.44-0.69
    artist_relevance, while a `"(Bass Boosted)"` reupload happened to spell
    the whole DB phrase `"Drenchill ft. Indiiana"` verbatim and contiguously,
    scoring a clean 1.0 via ordinary containment — enough to win outright
    since artist_relevance sorts before `quality` (which already correctly
    penalized `"Bass Boosted"`, -1.64 vs the real uploads' 3.4-5.4).

    Deliberately requires *every* token present, not just one — a solo track
    by only the featured artist (or only the primary one) still shouldn't
    match a search for the collab. Only ever adds a way to score 1.0, so this
    can't loosen an already-correct match, only rescue one that plain
    containment/similarity structurally can't reach.
    """
    tokens = _multi_artist_tokens(expected)
    if not tokens:
        return 0.0
    if all(_text_containment(tok, haystack) >= 1.0 for tok in tokens):
        return 1.0
    return 0.0


def _artist_relevance_for(name: str, candidate_clean: str, channel_clean: str, split_multi_artist: bool = True) -> float:
    """artist_relevance for one candidate name against one artist name —
    factored out so score_result() can take the max across the DB artist
    name and any known synonyms without duplicating this logic per name.

    Also tries a diacritic-folded comparison (`fold_diacritics()`, the same
    helper title relevance already uses) — unlike title relevance, this
    wasn't previously applied here at all. Real case: `La Vida Bohème -
    Radio Capital` (DB has the accented "è") — the real official upload is
    hosted on a label channel ("Nacional Records", contributing nothing to
    artist_relevance), so its only signal is a `similarity()` ratio against
    the video's own title text ("La Vida Boheme - Radio Capital", no accent),
    diluted further by the trailing song title — without folding, that
    scored only 0.59. A lower-quality "(En Vivo)" reupload, hosted on the
    artist's *own* channel (bare "La Vida Boheme", no accent, no decoration
    at all), scored 0.93 from that clean channel-name match alone — enough to
    win on artist_relevance before `quality` (which correctly favored the
    official video, 4.29 vs 1.20) was ever consulted. Folding closes the
    accent gap for both the label-hosted and artist-hosted case, so this only
    ever adds a way to match — the same "extra max() branch" pattern already
    used for punctuation normalization above.

    Also tries `_multi_artist_names_all_present()` — see that function's own
    docstring for why a combined "A ft. B" field needs its names checked
    independently, not just as one phrase, once real uploads split them
    across the song title itself.
    """
    expected = _relevance_text(name)
    expected_normalized = _normalize_multi_artist_punctuation(expected)
    expected_folded = fold_diacritics(expected)
    relevance = 0.0
    if expected and candidate_clean:
        candidate_normalized = _normalize_multi_artist_punctuation(candidate_clean)
        candidate_folded = fold_diacritics(candidate_clean)
        relevance = max(
            similarity(expected, candidate_clean),
            _text_containment(expected, candidate_clean),
            similarity(expected_normalized, candidate_normalized),
            _text_containment(expected_normalized, candidate_normalized),
            similarity(expected_folded, candidate_folded),
            _text_containment(expected_folded, candidate_folded),
        )
    if expected and channel_clean:
        channel_normalized = _normalize_multi_artist_punctuation(channel_clean)
        channel_folded = fold_diacritics(channel_clean)
        relevance = max(
            relevance,
            similarity(expected, channel_clean),
            _text_containment(expected, channel_clean),
            similarity(expected_normalized, channel_normalized),
            _text_containment(expected_normalized, channel_normalized),
            similarity(expected_folded, channel_folded),
            _text_containment(expected_folded, channel_folded),
            _artist_channel_handle_match(expected, channel_clean),
        )
    # split_multi_artist=False when the song's artists are known explicitly
    # (score_result()'s main_artists) - the regex split would only guess at
    # them, and wrongly ("Final Fantasy X OST" -> "Final Fantasy" + "OST").
    if split_multi_artist:
        relevance = max(
            relevance,
            _multi_artist_names_all_present(expected, f"{candidate_clean} {channel_clean}".lower()),
        )
    return relevance


def _artist_name_present(name: str, haystack: str) -> bool:
    """`name` appears as a whole word/phrase in `haystack` (already
    lowercased), directly or with diacritics folded on both sides."""
    expected = _relevance_text(name).lower()
    if not expected:
        return False
    return (
        _text_containment(expected, haystack) >= 1.0
        or _text_containment(fold_diacritics(expected), fold_diacritics(haystack)) >= 1.0
    )


def _credited_artists_all_present(artists: list[list[str]], haystack: str) -> float:
    """1.0 when every credited artist shows up in `haystack` under at least
    one of its names (name or a synonym) - the explicit-credits counterpart
    of `_multi_artist_names_all_present()`, which has to guess the names by
    splitting one joined string. Order-free, like that function."""
    if not artists:
        return 0.0
    if all(any(_artist_name_present(n, haystack) for n in names) for names in artists):
        return 1.0
    return 0.0


def _credit_kwargs(artist_credits: dict | None) -> dict:
    """score_result() kwargs from a song's artist credits
    (`song_artists.song_artist_credits()`, also stored as-is in the playlist
    cache): {"main": [[name, synonyms], ...], "feat": [[name, synonyms], ...]}."""
    if not artist_credits:
        return {}
    return {
        "main_artists": [tuple(a) for a in artist_credits.get("main", [])],
        "feat_artists": [tuple(a) for a in artist_credits.get("feat", [])],
    }


def _min_relevance_for(title: str) -> float:
    """Short titles need a near-exact match.

    A whole-string similarity() ratio is unreliable for short strings: e.g.
    similarity("nix", "netflix top 10 trailer compilation") is already 0.67
    just from incidental character overlap, well past a loose bar. Scale the
    required relevance up for short titles the same way
    scaled_similarity_threshold() already does for short artist names
    elsewhere in this codebase.
    """
    expected_title = _relevance_text(title)
    return scaled_similarity_threshold(expected_title, expected_title, MIN_RELEVANCE)


def _is_topic_channel(channel: str) -> bool:
    """YouTube auto-generates a "<Artist> - Topic" channel per artist for
    official, single-track audio uploads (title = bare song title, no
    artist prefix). These are exactly the plain, unedited version a music
    library wants, so they're worth a quality bonus like HQ_KEYWORDS.

    Real gap this doesn't cover: yt-dlp's `channel` field doesn't reliably
    carry the "- Topic" suffix even for a genuine auto-generated Topic
    channel — some report the underlying default name literally (e.g.
    `"Вольны Хор - Topic"`), but others report a claimed/branded custom name
    with no "Topic" wording anywhere (e.g. Al Di Meola's Topic channel is
    just `"Al Di Meola"`, SunSay's is `"sunsaymusic"`), even though the
    YouTube website displays both as "<Artist> – Topic". This function only
    catches the first kind — see `_is_official_release()` below for the
    signal that catches both.
    """
    return channel.strip().lower().replace(" ", "").endswith("-topic")


def _is_official_release(channel: str, track: str | None) -> bool:
    """True for a genuine official/auto-generated music distribution upload,
    catching both the channels `_is_topic_channel()` recognizes by name and
    the ones it can't (see its docstring).

    `track` is yt-dlp-only (its search JSON exposes YouTube Music's own
    `track`/`artists`/`album` metadata for free; the Data API's
    `search().list()` doesn't) and is populated *only* for tracks actually
    distributed to YouTube by a label/aggregator — every such candidate's
    `description` literally starts "Provided to YouTube by ..." / contains
    "Auto-generated by YouTube.". A fan reupload, live bootleg, or cover
    never has it, `None` reliably. Verified directly against real yt-dlp
    output for three real cases (Al Di Meola - Double Concerto, SunSay - В
    твоих глазах сияю я, SunSay - Немовля): every wrong pick in production
    had `track=None`, every correct pick had `track` set — including cases
    where the wrong pick had *far* more views (a live Budapest recording,
    91K views, beat the real Topic-channel upload, 10.9K views, purely
    because `_is_topic_channel()` didn't recognize `channel="Al Di Meola"`
    as a Topic channel at all and no other signal offset the view-count
    gap). This is a stronger, more general signal than any keyword list or
    the channel-name heuristic, and previously went unused entirely.
    """
    if channel and _is_topic_channel(channel):
        return True
    return bool(track)


def _popularity_bonus(view_count: int | None) -> float:
    """Log-scaled quality bonus from view count — a low-effort reupload
    (an excerpt, an instrumental rip, a random remix) is almost always
    watched far less than the real/official upload of the same song, even
    when keyword-based quality scoring can't tell them apart (e.g. neither
    title mentions "audio"/"remix" at all). View count spans several orders
    of magnitude (tens to millions), so it's log-scaled and centered on
    ~1000 views (log10 == 3) to land in roughly the same range as the
    existing +/-1..4 keyword-based quality adjustments, rather than
    swamping them.
    """
    if not view_count or view_count <= 0:
        return 0.0
    return math.log10(view_count) - 3


def score_result(
    candidate_title: str,
    artist: str,
    title: str,
    channel: str = "",
    view_count: int | None = None,
    tags: list[str] | None = None,
    artist_synonyms: str | None = None,
    track: str | None = None,
    main_artists: list[tuple[str, str | None]] | None = None,
    feat_artists: list[tuple[str, str | None]] | None = None,
) -> tuple[float, float, float]:
    """Score a candidate video: (title relevance, artist relevance, quality).

    Acceptance is gated on title relevance alone (see _min_relevance_for) —
    the title is what distinguishes the specific song, and folding the
    artist name into that comparison lets a wrong song by the same (or
    similarly spelled) artist score deceptively high. Artist relevance is
    kept only as a tiebreaker: when multiple candidates clear the title bar
    (e.g. the same generic title from different artists), prefer the one
    whose artist also matches. `channel` (the uploader/channel name) is
    checked too, not just the video title — a "<Artist> - Topic" upload's
    title is deliberately just the song title with no artist mentioned at
    all, so the title alone would otherwise make a correct match look like
    it has no artist relevance.

    `view_count` is optional because it's only free from yt-dlp's search
    JSON — the YouTube Data API's search().list() doesn't return it (getting
    it there needs a separate videos().list() call per candidate, burning
    quota), so API-sourced candidates just don't get a popularity term.

    `tags` (also yt-dlp-only/free) are folded into the keyword scan alongside
    the title, not used for relevance — a live recording's *title* often
    carries no signal at all (e.g. "Oberschlesien - Król Olch #Woodstock2016"
    has no English "live"/"concert" keyword), but its uploader-assigned tags
    did: "...na żywo" (Polish for "live") plus repeated festival names, while
    the actual studio upload's tags were clean. Deliberately tags only, not
    `description` — tags are curated keywords, description is freeform prose
    where "live" could appear in unrelated boilerplate (tour dates, etc.) and
    false-positive.

    `title`'s bracket content also gets a second look after relevance is
    computed: if it contains a specific selector (a named remix/collaborator,
    not just generic branding — see _selector_tokens()), a candidate whose
    own title or tags actually mention it earns SELECTOR_MATCH_BONUS. This
    doesn't affect the relevance gate itself, only the tiebreak — if no
    candidate mentions the specific remix asked for, we still want to fall
    back to whatever's available rather than reject everything outright.

    `artist_synonyms` (the artists table's `synonyms` column, comma-separated
    — see split_synonyms()) is checked alongside `artist` for
    artist_relevance, taking the max across all names. No amount of
    string-similarity tuning can bridge a real name change — this is the
    only mechanism that can.

    `track` (yt-dlp-only/free, like `view_count`/`tags`) is YouTube Music's
    own metadata for a genuinely label-distributed release — see
    `_is_official_release()`. It's an alternative to `_is_topic_channel()`'s
    channel-name-suffix check, not an addition to it: both grant the same
    quality bonus, since yt-dlp's `channel` field doesn't reliably carry the
    "- Topic" suffix even for a real Topic channel (see that function's
    docstring), and `track` catches exactly the cases it misses.

    `main_artists` / `feat_artists` ((name, synonyms) pairs) are only passed
    for a song with additional artists (additional_song_artists), with
    `artist` then being the joined "A x B" label. Every main artist must
    appear - under its name or a synonym, in any order - for the full 1.0
    artist_relevance (a solo upload by just one of them shouldn't win), and
    `artist_synonyms` then counts only when there's a single main artist,
    since one artist's synonym alone can't stand for the whole collab. Each
    featured artist found adds FEAT_ARTIST_BONUS to quality, never required.
    Without them, a joined artist name is still split by regex as before.
    """
    expected_title = _relevance_text(title)
    candidate_clean = _relevance_text(candidate_title)
    if expected_title and candidate_clean:
        # Both variance-tolerance transforms are folded into one "maximally
        # normalized" pass rather than kept as separate max() branches — a
        # title can need both at once (a doubled letter *and* a missing
        # accent), and running them together costs nothing extra since
        # neither transform is destructive when the other's pattern isn't
        # present (collapsing is a no-op with no repeated letters; folding
        # is a no-op with no diacritics).
        # Punctuation goes too: ranking is lexicographic, so a Topic upload
        # missing one comma ("Jeżeli kochasz, to..." -> 0.986) lost to an
        # exactly-punctuated album reupload before its quality was compared.
        expected_title_normalized = _collapse_repeated_letters(fold_diacritics(_drop_punctuation(expected_title)))
        candidate_clean_normalized = _collapse_repeated_letters(fold_diacritics(_drop_punctuation(candidate_clean)))
        title_similarity = max(similarity(expected_title, candidate_clean),
                               similarity(expected_title_normalized, candidate_clean_normalized))
        relevance = max(
            title_similarity,
            _text_containment(expected_title, candidate_clean),
            _text_containment(expected_title_normalized, candidate_clean_normalized),
        )
    else:
        relevance = title_similarity = 0.0
    if any(_keyword_present(kw, candidate_title.lower()) for kw in NOT_THE_SONG_KEYWORDS):
        relevance = 0.0
    # A version asked for (its marker in `title`, project_names.search_title()) is only an
    # upload naming that kind, in its title or tags: Alabama Shakes' live "Gimme All Your
    # Love" found the studio "(Official Audio)", 2026-12-15. A plain "version" narrows nothing
    asked = read_version(title)
    if asked and asked.kind != VERSION_OTHER and not video_names_version(
            f"{candidate_title} {' '.join(tags or [])}", asked.kind):
        relevance = 0.0

    channel_clean = _relevance_text(channel)
    multi_main = bool(main_artists) and len(main_artists) > 1
    # Synonyms bridge real name changes no similarity can (`Бумбокс`'s channel is `familyboombox`) -
    # docs/agent-notes/youtube-search-matching.md
    names = [artist] if multi_main else [artist, *split_synonyms(artist_synonyms)]
    artist_relevance = max(
        _artist_relevance_for(name, candidate_clean, channel_clean, split_multi_artist=not main_artists)
        for name in names
    )
    # Raw (bracket-keeping) title: a co-artist or guest is often credited
    # only inside "(feat. X)", which _relevance_text() strips
    credit_haystack = f"{candidate_title} {channel}".lower()
    if multi_main:
        artist_relevance = max(
            artist_relevance,
            _credited_artists_all_present(
                [[name, *split_synonyms(syn)] for name, syn in main_artists], credit_haystack
            ),
        )
    # A title found only inside a longer one counts when the artist is named
    # too: "Ocean" inside "Alice is afraid of the ocean" (TizandKev), with
    # "Alice" alone 0.54 alike to "Alice & the Mountain", won the search for
    # that song (2026-12-04) - the artist's own upload wasn't among the hits
    if artist_relevance < CONTAINED_TITLE_MIN_ARTIST_RELEVANCE:
        relevance = title_similarity

    # Title-only text for most keyword scanning. Uploader-supplied `tags`
    # are much noisier than they first looked: real case, "Elvis Crespo -
    # Suavemente"'s official Vevo upload carries generic, broadly-cast SEO
    # tags ("remix", "karaoke", "instrumental") that don't describe *this*
    # upload's content at all — they're just adjacent searches the label
    # also wants to rank for. Scanning those against LQ_KEYWORDS incorrectly
    # penalized the real video (and, since an LQ hit suppresses the whole HQ
    # bonus block, cost it the "official" bonus too — a 5-point swing,
    # enough to lose to an unrelated lower-view collab). tags stay in scope
    # only for STRONG_LQ_KEYWORDS (see below) and the selector-hint bonus,
    # both of which look for specific signals unlikely to be blanket
    # SEO-stuffed the way generic descriptor words are.
    title_lower = candidate_title.lower()
    keyword_text = title_lower
    if tags:
        keyword_text += " " + " ".join(tags).lower()

    def _non_overlapping_hits(keywords: list[str], text: str) -> list[str]:
        # Some keyword-list entries are substrings of others in the same list
        # (e.g. "audio" inside "official audio", "mv" inside "official mv",
        # "orchestra" inside "orchestral") — matching both against the same
        # title text double-counts what is really a single signal. Drop any
        # hit that's wholly contained in another hit from the same list
        # before scoring.
        hits = [kw for kw in keywords if _keyword_present(kw, text)]
        return [kw for kw in hits if not any(kw != other and kw in other for other in hits)]

    lq_hits = _non_overlapping_hits(LQ_KEYWORDS, title_lower)
    # Another cut than the one asked for counts like an LQ hit: no HQ /
    # official bonus, -1, and no selector bonus for the shared remixer
    other_version = _version_conflict(title, artist, candidate_title)
    if other_version:
        lq_hits.append("other version")
    # STRONG_LQ_KEYWORDS deliberately still scans tags too — that's the
    # entire reason it exists (OBERSCHLESIEN's live festival tag ("na żywo")
    # wasn't in the title at all), and "live"/"na żywo"/"woodstock" are
    # specific enough signals that a channel is unlikely to blanket-tag them
    # onto an unrelated upload the way "remix"/"karaoke" get SEO-stuffed.
    strong_lq_hits = [kw for kw in STRONG_LQ_KEYWORDS if _keyword_present(kw, keyword_text)]
    quality = 0
    # An "Official Audio" / "HQ" label only means the video is well-produced,
    # not that it's the plain studio version — a professionally released
    # remix or demo can carry that label too. If the title already signals
    # an alternate arrangement (LQ_KEYWORDS/STRONG_LQ_KEYWORDS), don't let
    # the HQ bonus offset that penalty, or a polished remix/dub upload
    # out-scores the real thing (e.g. Foals - 2001: a "(Dan Carey Dub) -
    # Official Audio" reupload was outranking the actual official video
    # because "official audio" gave +4 from the double-count bug above,
    # dwarfing a single -1 dub/remix hit).
    if not lq_hits and not strong_lq_hits:
        quality += 2 * len(_non_overlapping_hits(HQ_KEYWORDS, title_lower))
    quality -= VIDEO_PENALTY * len(_non_overlapping_hits(VIDEO_KEYWORDS, title_lower))
    quality -= len(lq_hits)
    quality -= STRONG_LQ_PENALTY * len(strong_lq_hits)
    # Same reasoning as the HQ bonus above, extended to this trust signal:
    # being a genuine label/aggregator-distributed release doesn't mean it's
    # the plain canonical version — a label can distribute a remix or club
    # edit through the same Topic-channel/`track`-metadata pipeline as the
    # original. Real case: Betoko - Breaking (Original Mix) — a "(Club
    # Edit)" upload had its own `track` metadata (genuinely official-release,
    # not a fan reupload) and this bonus applied unconditionally, outscoring
    # the real "(OKO Recordings)" upload (no official-release metadata at
    # all, just the artist's own channel) despite both tying on
    # relevance/artist_relevance. Withholding this bonus when the title
    # already signals an alternate version — same gate as the HQ block — lets
    # the LQ_KEYWORDS penalty actually decide instead of being swamped by an
    # unconditional trust bonus for the wrong version.
    if _is_official_release(channel, track) and not lq_hits and not strong_lq_hits:
        quality += 2
    quality += HIGH_TRUST_BONUS * len([kw for kw in HIGH_TRUST_KEYWORDS if _keyword_present(kw, title_lower)])
    for hint in [] if other_version else _bracket_selector_hints(title):
        tokens = _selector_tokens(hint)
        if tokens and all(re.search(r"\b" + re.escape(tok) + r"\b", keyword_text) for tok in tokens):
            quality += SELECTOR_MATCH_BONUS
            break
    if feat_artists:
        feat_haystack = f"{credit_haystack} {' '.join(tags or [])}".lower()
        quality += FEAT_ARTIST_BONUS * sum(
            any(_artist_name_present(n, feat_haystack) for n in [name, *split_synonyms(syn)])
            for name, syn in feat_artists
        )
    quality += _popularity_bonus(view_count)
    return relevance, artist_relevance, quality


def _is_plain_official_audio(video_title: str) -> bool:
    lowered = video_title.lower()
    return _keyword_present("official audio", lowered) and not any(
        _keyword_present(kw, lowered) for kw in LQ_KEYWORDS + STRONG_LQ_KEYWORDS
    )


def _official_audio_twin(ranked: list) -> int:
    """Index in `ranked` (best first) of the candidate to pick: the winner,
    unless it's a labelled video ("Official Video", "MV", ...) and the same
    channel also uploaded an "Official Audio" of the song, as relevant and
    not another version (live, acoustic, remix, ...) - the owner wants the
    audio then (2026-10-26), however many more views the video has. Real
    case: Larkin Poe - Bleach Blonde Bottle Blues, the official video (4.2M
    views) beat the band's own official audio (113K) on popularity alone,
    4.62 to 4.05. Only the same channel: a fan reupload calling itself
    "Official Audio" proves nothing."""
    (relevance, artist_relevance, _), _, video_title, _, channel = ranked[0]
    channel = normalize(channel or "")
    lowered = video_title.lower()
    if not channel or not any(_keyword_present(kw, lowered) for kw in VIDEO_KEYWORDS):
        return 0
    for i, ((rel, artist_rel, _), _, other_title, _, other_channel) in enumerate(ranked[1:], 1):
        if (rel >= relevance and artist_rel >= artist_relevance and normalize(other_channel or "") == channel
                and _is_plain_official_audio(other_title)):
            return i
    return 0


def _select_best_candidate(
    candidates: list[tuple[tuple[float, float, float], str, str, bool, str]], title: str
) -> tuple[str | None, float, bool]:
    """Pick the winning (video_id, best_relevance, is_official) from a
    (score, video_id, video_title, is_official, channel) list, gated on both title
    relevance (_min_relevance_for) and MIN_ARTIST_RELEVANCE — see that
    constant's docstring for why the artist floor is needed on top of the
    (deliberately title-only) relevance gate. Shared by the yt-dlp and Data
    API search paths so both reject the same way and both report
    `is_official` (see _is_official_release()) for the alternate-script
    retry (transliteration.py) to decide against: a winning candidate that
    isn't a confirmed official release is exactly the case where the *real*
    official upload might be hiding under the other script — see the
    "Cicha, jak maja śmierć"/"Ihołki" real cases in the conversation this
    was built from, where the genuine official upload (Cyrillic title)
    scored too low on relevance to even be considered against the DB's
    Lacinka title, leaving only live reuploads to pick from.

    `best_relevance` is 0.0 and `is_official` is False when no candidate
    even clears the artist floor — there's no meaningful "closest" title
    relevance to report in that case since every title-only match was to an
    implausible artist.
    """
    plausible = [c for c in candidates if c[0][1] >= MIN_ARTIST_RELEVANCE]
    if not plausible:
        print("  ✖ No relevant match (no candidate had a plausible artist match)")
        return None, 0.0, False

    plausible.sort(key=lambda x: x[0], reverse=True)
    plausible.insert(0, plausible.pop(_official_audio_twin(plausible)))
    (best_relevance, best_artist_relevance, best_quality), best_id, best_title, is_official, _ = plausible[0]
    required = _min_relevance_for(title)
    if best_relevance < required:
        print(f"  ✖ No relevant match (closest: {best_title}, relevance={best_relevance:.2f}, needed {required:.2f})")
        return None, best_relevance, False
    print(f"  ✔ Best match (relevance={best_relevance:.2f}, score={best_quality}): {best_title} [{best_id}]")
    return best_id, best_relevance, is_official


def _run_ytdlp_search(query: str, max_results: int, timeout: int = YTDLP_SEARCH_TIMEOUT):
    """One yt-dlp `--dump-json` search attempt. Returns the completed process,
    or None on timeout/missing-binary (a real failure, not worth retrying)."""
    try:
        return run_ytdlp(
            [
                "--dump-json",
                "--no-playlist",
                f"ytsearch{max_results}:{query}",
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError) as e:
        print(f"  ✖ yt-dlp unavailable: {e}")
        flog(f"[yt-dlp] unavailable: {e}")
        return None


def ytdlp_errors(result) -> str:
    """yt-dlp's ERROR lines from a finished run, joined for one log line;
    "" when it printed none."""
    return " | ".join(line for line in (getattr(result, "stderr", None) or "").splitlines()
                      if line.startswith("ERROR"))


def _log_ytdlp_errors(query: str, result) -> None:
    """Keep yt-dlp's ERROR lines (an unavailable hit, a throttled request) in
    debug.log even when the search still returned something - otherwise a
    flaky search leaves no trace of why it failed."""
    errors = ytdlp_errors(result)
    if errors or not result.stdout.strip():
        flog(f"[yt-dlp] search '{query}' exit={result.returncode}: " + (errors or "no output, no error"))


def _search_video_ytdlp_once(
    artist: str, title: str, max_results: int, artist_synonyms: str | None, max_attempts: int,
    artist_credits: dict | None = None, full_album: bool = False, raise_unavailable: bool = False,
) -> tuple[str | None, float, bool]:
    """One yt-dlp search-and-score attempt for one exact title string.

    Returns (video_id, best_relevance, is_official) — video_id is None when
    nothing cleared _min_relevance_for(title), but best_relevance still
    reports how close the closest candidate got. `is_official` (see
    _is_official_release()) tells a caller whether the winning pick is a
    confirmed official release, so it can decide whether a transliterated
    retry (see search_video_ytdlp) is worth attempting.

    Success is judged by stdout alone, not the exit code: yt-dlp exits 1 when
    any single search hit fails to extract (a removed/unavailable video) yet
    still prints every other hit - real case, "Conrado Tornado - Nim wstanie
    dzień" returned the right video plus three others alongside one
    "This video is not available" error, and all of it used to be discarded.

    `max_attempts` retries an empty-stdout response once before giving up. This is a transient-failure retry, not a wider net: yt-dlp's
    anonymous scraping search is confirmed non-deterministic run-to-run for
    the exact same query — real case, "Waglewski, Fisz, Emade - Bóg" returned
    zero results in one production run (forcing a fallback to the API, which
    only had a "(live Frytka Off)" reupload to offer) but returned 7 good
    candidates, including the correct Topic-channel upload, moments later on
    an identical retry. One retry, no backoff, is deliberately cheap — it
    only needs to survive a momentary hiccup, not a real outage (the
    subprocess timeout/API fallback already handle that).

    Known limitation this can't fix: an age-restricted video (e.g. Taco
    Hemingway - "Fuck Your List", flagged by YouTube's own community
    guidelines) is invisible to anonymous `ytsearch` regardless of retries —
    verified directly against every yt-dlp `player_client` option (web,
    tv_embedded, android, ios, mweb, ...), none surface it, while it's the
    #1 organic result on youtube.com's own search for a signed-out session.
    This is the same failure mode already documented for `"<name> Sex ..."`
    queries, just a different trigger (profanity vs. the word "Sex") — no
    retry count or client switch bypasses it; only a signed-in/age-verified
    session could, which the API fallback's OAuth session may or may not
    have depending on the authenticated account's own age-verification
    status. `LQ_KEYWORDS` gaining "tłumaczenie"/"lyrics translation" is what
    actually helps this specific case — it stops the API fallback's best
    candidate (a lyrics-translation channel, not the song) from winning by
    default once nothing better is available.
    """
    if full_album:
        # A whole album (songs.kind): its title without "(Full Album)", the
        # words in the query instead, and only videos as long as an album
        title = strip_full_album_marker(title)
        query = f"{artist} - {title} full album"
    else:
        query = f"{artist} - {title}"
    print(f"\nSearching via yt-dlp for: {query}")

    result = None
    for attempt in range(max_attempts):
        result = _run_ytdlp_search(query, max_results)
        if result is None:
            # timeout/missing binary — not a transient case, don't retry
            if raise_unavailable:
                raise SearchUnavailable(query)
            return None, 0.0, False
        if result.stdout.strip():
            break
        if attempt + 1 < max_attempts:
            print("  ⚠ yt-dlp returned no results, retrying once...")

    _log_ytdlp_errors(query, result)
    if not result.stdout.strip():
        print("  ✖ yt-dlp returned no results")
        return None, 0.0, False

    candidates = []
    for line in result.stdout.strip().splitlines():
        try:
            info = json.loads(line)
            video_id = info.get("id")
            video_title = info.get("title", "")
            channel = info.get("channel") or info.get("uploader") or ""
            view_count = info.get("view_count")
            tags = info.get("tags")
            track = info.get("track")
            if full_album and (info.get("duration") or 0) < FULL_ALBUM_MIN_DURATION_S:
                continue
            if video_id:
                candidates.append(
                    (
                        score_result(
                            video_title, artist, title, channel, view_count, tags, artist_synonyms, track,
                            **_credit_kwargs(artist_credits),
                        ),
                        video_id,
                        video_title,
                        _is_official_release(channel, track),
                        channel,
                    )
                )
        except json.JSONDecodeError:
            continue

    if not candidates:
        return None, 0.0, False

    return _select_best_candidate(candidates, title)


def _alternative_titles(title: str, language: str | None, title_latin: str | None) -> list[str]:
    """Other spellings of `title` to retry a search with: the
    transliteration for a registered language, then the owner's Latin form
    (songs.title_latin, "Gruppa krovi" for "Группа крови")."""
    alternatives = []
    if is_transliterable(language):
        alternatives.append(transliterate(title, language))
    asked = read_version(title)
    if asked and title_latin and read_version(title_latin) is None:
        # A version's marker (search_title()) goes with the Latin form too, or score_result()
        # would take the studio upload there
        title_latin = f"{title_latin} ({asked.label or VERSION_KIND_LABELS[asked.kind]})"
    alternatives.append(title_latin)
    seen, result = {normalize(title)}, []
    for alt in alternatives:
        if alt and alt.strip() and normalize(alt) not in seen:
            seen.add(normalize(alt))
            result.append(alt.strip())
    return result


def search_video_ytdlp(
    artist: str,
    title: str,
    max_results: int = 8,
    artist_synonyms: str | None = None,
    max_attempts: int = 2,
    language: str | None = None,
    artist_credits: dict | None = None,
    title_latin: str | None = None,
    full_album: bool = False,
    raise_unavailable: bool = False,
) -> str | None:
    """Search YouTube using yt-dlp (no API quota used). See
    _search_video_ytdlp_once() for the actual search-and-score logic.
    `full_album`: the song is a whole album (songs.kind) - a "full album"
    video at least FULL_ALBUM_MIN_DURATION_S long is searched for.
    `raise_unavailable`: a search yt-dlp didn't answer raises
    SearchUnavailable instead of returning None (found nothing).

    `language` (the songs table's `language` column) enables a second
    attempt with the title transliterated into the other script — triggered
    when this attempt found nothing at all, OR found something that isn't a
    confirmed official release (see _is_official_release()): a non-official
    winner is exactly the situation where the genuine official upload might
    be sitting under the other script, invisible to this attempt's relevance
    check (real case: "Cicha, jak maja śmierć"/"Ihołki" — the official
    Cyrillic-titled upload scored too low against the Lacinka DB title to
    even be considered, leaving only live reuploads to pick from). If the
    alt attempt also fails to find an official release, the original pick
    (if any) is kept — it's still better than nothing. `title_latin` (the
    owner's Latin form of the title) is retried the same way, after it.
    """
    return _search_with_alternative_titles(
        lambda t: _search_video_ytdlp_once(artist, t, max_results, artist_synonyms, max_attempts, artist_credits,
                                           full_album, raise_unavailable),
        title, language, title_latin, "yt-dlp")


def _search_with_alternative_titles(search_once, title: str, language: str | None, title_latin: str | None,
                                    how: str) -> str | None:
    """`search_once(title)` -> (video_id, relevance, is_official) for the
    title, then for each of its other spellings until one finds an official
    release; else the first video found, None when none was."""
    video_id, _, is_official = search_once(title)
    if video_id and is_official:
        return video_id
    for alt_title in _alternative_titles(title, language, title_latin):
        print(f"  ↩ Retrying {how} with the title written as: {alt_title}")
        alt_video_id, _, alt_official = search_once(alt_title)
        if alt_video_id and alt_official:
            return alt_video_id
        video_id = video_id or alt_video_id
    return video_id


def _search_video_api_once(
    youtube, artist: str, title: str, artist_synonyms: str | None, artist_credits: dict | None = None
) -> tuple[str | None, float, bool]:
    """One YouTube Data API search-and-score attempt for one exact title
    string. Returns (video_id, best_relevance, is_official) — see
    _search_video_ytdlp_once(). The Data API never exposes yt-dlp's `track`
    metadata, so `is_official` here can only ever come from
    _is_topic_channel()'s channel-name check, never the track-based signal."""
    query = f"{artist} - {title}"
    print(f"  Searching API for: {query}")

    try:
        response = trace.api_call(youtube.search().list(
            part="snippet",
            q=query,
            type="video",
            maxResults=8,
            videoCategoryId="10",  # Music category
            safeSearch="none",
        ), f"search.list {query!r}")

    except HttpError as e:
        if is_quota_exceeded(e):
            print("🛑 YouTube API quota exceeded. Stopping.")
            raise QuotaExceededError() from e
        raise

    items = response.get("items", [])
    if not items:
        print("  ✖ No results found")
        return None, 0.0, False

    candidates = [
        (
            score_result(
                item["snippet"]["title"],
                artist,
                title,
                item["snippet"].get("channelTitle", ""),
                artist_synonyms=artist_synonyms,
                **_credit_kwargs(artist_credits),
            ),
            item["id"]["videoId"],
            item["snippet"]["title"],
            _is_official_release(item["snippet"].get("channelTitle", ""), None),
            item["snippet"].get("channelTitle", ""),
        )
        for item in items
    ]
    return _select_best_candidate(candidates, title)


def search_video(
    youtube, artist: str, title: str, artist_synonyms: str | None = None, language: str | None = None,
    artist_credits: dict | None = None, title_latin: str | None = None, full_album: bool = False,
) -> str | None:
    """Search for a video, preferring HQ audio. Uses yt-dlp first, YT API as fallback.
    A `full_album` (songs.kind) is searched for with yt-dlp only: the API's
    search results carry no length to tell an album from a track by.

    `language` (the songs table's `language` column) enables a second search
    attempt, with the title transliterated into the other script, for
    languages registered in transliteration.py — see search_video_ytdlp()'s
    docstring for the exact trigger condition (nothing found, or the winner
    isn't a confirmed official release).
    """

    # Try yt-dlp first — free, no quota
    video_id = search_video_ytdlp(
        artist, title, artist_synonyms=artist_synonyms, language=language, artist_credits=artist_credits,
        title_latin=title_latin, full_album=full_album,
    )
    if video_id or full_album:
        return video_id

    # Fallback: YouTube Data API
    print("  ↩ Falling back to YouTube API...")
    return _search_with_alternative_titles(
        lambda t: _search_video_api_once(youtube, artist, t, artist_synonyms, artist_credits),
        title, language, title_latin, "YouTube API")


# yt-dlp ERROR lines that mean YouTube didn't answer the question at all -
# rate limiting (HTTP 429) and the "confirm you're not a bot" wall it puts up
# after it. Checked before _VIDEO_GONE_ERRORS: a blocked check says nothing
# about the video (2026-10-13: a video that played fine on the phone came
# back "Sign in to confirm you're not a bot" and was shown as dead).
# "Sign in to confirm your age" lands here too - the video exists.
_YTDLP_BLOCKED_ERRORS = (
    "not a bot", "sign in to confirm", "429", "too many requests", "try again later",
)
# ...and the ones that mean the video itself is gone: removed, private,
# unavailable, channel terminated - or there but never playable without a
# paid account, which Leina Radio hasn't ("only available to Music Premium
# members": Utada's "Beautiful World (Planitb Acoustica Mix / 2014
# Remastered)" on "Utada - Topic" became a song's link, 2026-12-18). Any
# other error (region, channel members-only, network) leaves the answer unknown.
_VIDEO_GONE_ERRORS = (
    "video unavailable", "this video is not available", "this video is no longer available",
    "private video", "has been removed", "account associated with this video has been terminated",
    "this video does not exist", "only available to music premium members",
)


# video_playability()'s first try. Its warnings are read, so no --no-warnings
_QUICK_CHECK_ARGS = ("--simulate", "--ignore-no-formats-error", "--extractor-args",
                     "youtube:skip=hls,dash,translated_subs;player_skip=js")


def video_playability(video_id: str | None, timeout: int = 20) -> bool | None:
    """Whether a YouTube video plays, asked with yt-dlp (`--simulate`, no
    download, no API quota): True = plays, False = gone (removed, private,
    unavailable, channel terminated) or Music Premium only, None = couldn't tell (YouTube blocked
    the check, rate limiting, region/age limits, yt-dlp missing or too slow).

    Asked without solving YouTube's JS challenges first (2-4 s and little
    memory instead of 6-12 s and ~380 MB of deno): a video that lists formats
    then plays. One that lists none is asked again in full, whose answer counts."""
    if not video_id:
        return False
    url = f"https://www.youtube.com/watch?v={video_id}"
    try:
        result = run_ytdlp([*_QUICK_CHECK_ARGS, url], capture_output=True, text=True, timeout=timeout)
        if result.returncode == 0 and "no video formats found" not in (result.stderr or "").lower():
            return True
        result = run_ytdlp(["--simulate", "--no-warnings", url], capture_output=True, text=True, timeout=timeout)
    except (subprocess.TimeoutExpired, FileNotFoundError) as e:
        flog(f"[yt-dlp] couldn't check video {video_id}: {e}")
        return None

    if result.returncode == 0:
        return True
    output = (result.stderr or result.stdout or "").strip().splitlines()
    errors = [line for line in output if line.startswith("ERROR")] or output[-1:]
    message = errors[-1] if errors else "unknown error"
    lowered = message.lower()
    if any(marker in lowered for marker in _YTDLP_BLOCKED_ERRORS):
        flog(f"[yt-dlp] couldn't check video {video_id}, YouTube blocked it: {message}")
        return None
    if any(marker in lowered for marker in _VIDEO_GONE_ERRORS):
        _logger.info(f"video_id={video_id} failed validation: {message}")
        return False
    flog(f"[yt-dlp] couldn't tell whether video {video_id} plays: {message}")
    return None


# videos.list takes at most 50 ids per call (1 quota unit per call)
_API_VIDEOS_PER_CALL = 50
_GONE_UPLOAD_STATUSES = {"deleted", "failed", "rejected"}


def _read_only_youtube_service():
    """A Data API client for reading public data without a browser login: the
    YOUTUBE_API_KEY from .env, else the saved OAuth token if it's still
    valid or refreshable. None when neither works - never starts the OAuth
    browser flow (the app is often run over ssh)."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    if Settings.youtube_api_key:
        return build("youtube", "v3", developerKey=Settings.youtube_api_key, cache_discovery=False)
    try:
        creds = Credentials.from_authorized_user_file(TOKEN_PATH, SCOPES)
        if not creds.valid:
            creds.refresh(Request())
    except Exception as exc:
        flog(f"[YouTube API] no API key and no usable token ({type(exc).__name__}) - skipping the API check")
        return None
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def _region_blocked(regions: dict) -> bool:
    if YOUTUBE_REGION in regions.get("blocked", []):
        return True
    return "allowed" in regions and YOUTUBE_REGION not in regions["allowed"]


def _videos_list(video_ids, part: str, what: str):
    """(ids, videos.list response) for each batch of the given videos, asked
    as it's iterated (an error comes from the loop); None when the API can't
    be used."""
    ids = list(dict.fromkeys(v for v in video_ids if v and v != NO_VIDEO_SENTINEL))
    service = _read_only_youtube_service() if ids else None
    if ids and service is None:
        return None

    def batches():
        for start in range(0, len(ids), _API_VIDEOS_PER_CALL):
            chunk = ids[start:start + _API_VIDEOS_PER_CALL]
            yield chunk, trace.api_call(service.videos().list(part=part, id=",".join(chunk), maxResults=50),
                                        f"videos.list {what} of {len(chunk)} video(s)")
    return batches()


def videos_exist_via_api(video_ids, streams: set | None = None, details: dict | None = None) -> dict | None:
    """{video id: False if YouTube's Data API says the video is gone (not
    listed at all = deleted, private or channel terminated; private; upload
    deleted/failed/rejected) or region-blocked in YOUTUBE_REGION, True if
    it's listed, public/unlisted and allowed here}. Region blocks are how
    dead "Topic" uploads look (2026-10-13: Elise Trouw's 49JVQEOkNmY,
    unlisted and blocked in nearly every country, PL included).
    None when the API can't be used. Not affected by yt-dlp's rate limiting
    or bot wall, but it can't see everything: a video YouTube refuses to
    play ("UNPLAYABLE" Topic uploads, 2026-10-12) may still be listed as
    fine, so True isn't proof that it plays - only False is final.
    `streams`, when given, gets the listed videos that are a live stream, an
    upcoming one or 0 seconds long - an ended stream with no recording
    (2026-11-25: 02eMuzRAapY, "Offline" in yt-dlp) is listed as fine too.
    `details`, when given, gets {video id: {"title": ..., "channel": ...,
    "description": ..., "duration_s": seconds or None}} of every listed video,
    gone or not (the review shows them).
    The snippet costs no more quota (a call is 1 unit whatever its parts)."""
    snippet = streams is not None or details is not None
    batches = _videos_list(video_ids, "status,contentDetails" + (",snippet" if snippet else ""), "status")
    if batches is None:
        return None
    result = {}
    try:
        for chunk, response in batches:
            listed = {item["id"]: item for item in response.get("items", [])}
            for video_id in chunk:
                item = listed.get(video_id)
                status = (item or {}).get("status", {})
                regions = (item or {}).get("contentDetails", {}).get("regionRestriction", {})
                result[video_id] = (
                    item is not None
                    and status.get("privacyStatus") != "private"
                    and status.get("uploadStatus") not in _GONE_UPLOAD_STATUSES
                    and not _region_blocked(regions)
                )
                if streams is not None and result[video_id] and _is_stream(item):
                    streams.add(video_id)
                if details is not None and item is not None:
                    about = item.get("snippet", {})
                    details[video_id] = {"title": about.get("title"), "channel": about.get("channelTitle"),
                                         "description": about.get("description"),
                                         "duration_s": _duration_s(item)}
    except Exception as exc:
        flog(f"[YouTube API] videos.list failed: {exc}")
        return None
    return result


_ISO_DURATION = re.compile(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$")


def _duration_s(item: dict) -> int | None:
    """A videos.list item's length in seconds, 0 for a stream still to come."""
    match = _ISO_DURATION.match(item.get("contentDetails", {}).get("duration") or "")
    if match is None:
        return None
    days, hours, minutes, seconds = (int(g or 0) for g in match.groups())
    return ((days * 24 + hours) * 60 + minutes) * 60 + seconds


def _is_stream(item: dict) -> bool:
    """Is a videos.list item a live or upcoming stream, or 0 seconds long
    (a stream that ended without a recording: "P0D")?"""
    if item.get("snippet", {}).get("liveBroadcastContent") in ("live", "upcoming"):
        return True
    return _duration_s(item) == 0


def video_durations_via_api(video_ids, on_found=None) -> dict | None:
    """{video id: length in seconds} from the YouTube Data API, batched (one
    quota unit per 50 videos); a video it doesn't list is left out. None
    when the API can't be used. `on_found` gets each batch's lengths as they
    come, so what came before an error isn't lost
    (utils/database/video_durations.py stores them)."""
    batches = _videos_list(video_ids, "contentDetails", "lengths")
    if batches is None:
        return None
    result = {}
    try:
        for _chunk, response in batches:
            batch = {}
            for item in response.get("items", []):
                seconds = _duration_s(item)
                if seconds is not None:
                    batch[item["id"]] = seconds
            result.update(batch)
            if on_found and batch:
                on_found(batch)
    except Exception as exc:
        flog(f"[YouTube API] videos.list (durations) failed: {exc}")
        return None
    return result


def audio_languages_via_api(video_ids) -> dict | None:
    """{video id: its snippet.defaultAudioLanguage, a BCP-47 code ("en",
    "pt-BR", "zxx"), "" when the uploader set none or the video isn't listed},
    batched (one quota unit per 50 videos). Only with the YOUTUBE_API_KEY -
    never the OAuth token; None without it or when the API fails."""
    if not Settings.youtube_api_key:
        return None
    batches = _videos_list(video_ids, "snippet", "audio languages")
    if batches is None:
        return None
    result = {}
    try:
        for chunk, response in batches:
            listed = {item["id"]: item.get("snippet", {}) for item in response.get("items", [])}
            result.update({video_id: listed.get(video_id, {}).get("defaultAudioLanguage") or ""
                           for video_id in chunk})
    except Exception as exc:
        flog(f"[YouTube API] videos.list (audio languages) failed: {exc}")
        return None
    return result


def is_video_id_valid(video_id: str | None, timeout: int = 20) -> bool:
    """Check whether a stored YouTube video ID still resolves to a watchable
    video.

    `Song.youtube_video_id` (whether set manually or by `save_video_id_to_song()`
    below) can go stale after the fact — the video gets deleted, made
    private, or taken down — and trusting it blindly would keep adding a dead
    link to every future playlist instead of falling back to a fresh search.
    Only a definite "gone" from video_playability() counts as invalid: when
    the check itself fails (yt-dlp missing, timeout, YouTube's bot wall) the
    link is trusted, since a dead-looking link can end up cleared from the DB.
    """
    return video_playability(video_id, timeout) is not False


def _ytdlp_print(video_id: str | None, template: str, what: str, timeout: int) -> str | None:
    """The last line yt-dlp prints for `template` about a video (no download),
    None when there's no video or yt-dlp gives nothing (`what` it was after
    goes into debug.log)."""
    if not video_id or video_id == NO_VIDEO_SENTINEL:
        return None
    try:
        result = run_ytdlp(
            ["--skip-download", "--no-warnings", "--print", template, f"https://www.youtube.com/watch?v={video_id}"],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError) as e:
        print(f"  ✖ yt-dlp unavailable: {e}")
        flog(f"[yt-dlp] unavailable: {e}")
        return None
    if result.returncode != 0 or not result.stdout.strip():
        flog(f"[yt-dlp] no {what} for video {video_id}: {ytdlp_errors(result) or 'no output'}")
        return None
    return result.stdout.strip().splitlines()[-1]


def get_video_release_year(video_id: str | None, timeout: int = 30) -> int | None:
    """Year a video was released, read via yt-dlp (no download, no API quota).

    Prefers `release_date`/`release_year` - YouTube Music's "Released on" for
    an official upload, the real release date - over `upload_date`, which for
    anything else (a live session, a reupload) is only when the video went up.
    None if the video doesn't resolve or carries no date at all.
    """
    line = _ytdlp_print(video_id, "%(release_date)s|%(release_year)s|%(upload_date)s", "date", timeout)
    for value in (line or "").split("|"):
        match = re.match(r"(\d{4})", value)
        if match:
            return int(match.group(1))
    return None


def get_video_album(video_id: str | None, timeout: int = 30) -> tuple[str, str, str] | None:
    """(album, track title, artist) from a video's YouTube Music metadata, read
    via yt-dlp. Only official "Provided to YouTube" uploads carry it; None for
    any other video, or one that doesn't resolve. `artist` may list several
    names ("Zlypni, Данило Грицак")."""
    line = _ytdlp_print(video_id, "%(album)s\t%(track)s\t%(artist)s", "album", timeout)
    if line is None:
        return None
    # yt-dlp prints "NA" for a field the video doesn't have
    album, track, artist = [("" if f == "NA" else f.strip()) for f in (line.split("\t") + ["", "", ""])[:3]]
    if not album:
        flog(f"[yt-dlp] video {video_id} carries no album (not an official upload)")
        return None
    return album, track, artist


# watch?v=<id> (any youtube.com host incl. music./m.), youtu.be/<id>,
# /shorts/<id>, /embed/<id>, /live/<id>, or a bare 11-character id
_VIDEO_URL_RE = re.compile(
    r"(?:youtube\.com/(?:watch\?(?:.*&)?v=|shorts/|embed/|live/)|youtu\.be/)([A-Za-z0-9_-]{11})"
)
_BARE_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


def extract_video_id(url: str) -> str | None:
    """The 11-character video id from a YouTube link the user pasted, or
    None if it isn't one."""
    text = (url or "").strip()
    if _BARE_VIDEO_ID_RE.match(text):
        return text
    match = _VIDEO_URL_RE.search(text)
    return match.group(1) if match else None


def save_video_id_to_song(song, video_id: str | None) -> None:
    """Persist a resolved YouTube video ID onto the song's DB record, or
    clear a stale one when `video_id` is `None`.

    Called by `create_yt_playlist()` whenever `search_video()` finds a match
    for a song, so the video only ever needs to be found once — future
    playlist runs pick it up straight from `Song.youtube_video_id`, the same
    "already have a video_id, skip search" path a manually-set override
    already uses (see docs/agent-notes/youtube-search-matching.md). Also
    called with `video_id=None` to wipe a stored link that `is_video_id_valid()`
    just found dead (deleted/private on YouTube's end) and that a fallback
    search couldn't replace — otherwise the dead link would sit in the DB
    and get re-validated (and fail again) on every future run.
    """
    if song.youtube_video_id == video_id:
        return
    song.youtube_video_id = video_id
    submit_global_database_session()
    if video_id:
        _logger.info(f"Saved video_id={video_id} to DB for {song.artist.name} - {song.title}")
    else:
        _logger.info(f"Cleared stale video_id from DB for {song.artist.name} - {song.title}")


# ---------------------------------------------------------
# INSERTING VIDEOS WITH RETRY LOGIC
# ---------------------------------------------------------

def is_quota_exceeded(error: HttpError) -> bool:
    """The one test for "the daily API quota is used up", for searching and
    for adding to playlists alike: any of the error's reasons, or - when the
    body isn't the usual JSON - the word anywhere in it."""
    content = error.content or b""
    try:
        reasons = [e.get("reason") for e in json.loads(content.decode("utf-8"))["error"]["errors"]]
    except (ValueError, KeyError, TypeError, AttributeError):
        return b"quotaExceeded" in content
    return "quotaExceeded" in reasons

def add_video_to_playlist(youtube, playlist_id: str, video_id: str) -> bool:
    """Add a video to playlist with retry logic for API conflicts."""

    body = {
        "snippet": {
            "playlistId": playlist_id,
            "resourceId": {
                "kind": "youtube#video",
                "videoId": video_id,
            }
        }
    }

    for attempt in range(3):
        try:
            trace.api_call(youtube.playlistItems().insert(
                part="snippet",
                body=body
            ), f"playlistItems.insert {video_id}")

            print("  ➕ Added to playlist")
            time.sleep(0.3)  # Give API breathing room
            return True

        except HttpError as e:
            if is_quota_exceeded(e):
                # Let the caller's `except HttpError` handle this the same
                # way it does for search-quota errors: save progress and
                # stop, instead of silently dropping this song.
                raise

            if e.resp.status in (409, 500, 503):
                print(f"  ⚠ API error {e.resp.status}, retry {attempt+1}/3 …")
                time.sleep(1 + attempt)
                continue

            print("  ✖ Failed permanently:", e)
            return False

    print("  ✖ Failed after retries")
    return False


def _load_bad_videos():
    """music.db's bad_youtube_videos (inbox_requests.BadVideos), read through
    the menu's session the songs come from; None when no session is open."""
    from utils.database.database_sessions import get_global_database_sessions
    # inbox_requests imports this module
    from utils.database.inbox_requests import load_bad_videos

    sessions = get_global_database_sessions()
    return load_bad_videos(sessions[0]) if sessions else None


def create_yt_playlist(song_list, playlist_name: str):
    youtube = get_youtube_service()
    bad_videos = _load_bad_videos()

    # An unfinished playlist of this name; others keep their own progress
    cache = load_cache(playlist_name)

    try:
        # -------------------
        # Handle playlist setup
        # -------------------
        if cache:
            choice = questionary.select(
                f"Unfinished playlist '{playlist_name}' found. What do you want to do?",
                choices=[
                    "Resume unfinished playlist",
                    "Start over (create new playlist)",
                    "Cancel",
                ]
            ).ask()

            if choice == "Resume unfinished playlist":
                print("📂 Resuming unfinished playlist")
                playlist_id = cache["playlist_id"]
                # The songs picked now, not the ones picked last time
                new, dropped = update_cache_songs(cache, song_list)
                if new:
                    print(f"  {new} song(s) not in it before will be added too")
                if dropped:
                    print(f"  {dropped} song(s) not picked this time are left out")

            elif choice == "Start over (create new playlist)":
                clear_cache(playlist_name)
                playlist_id = create_playlist(
                    youtube,
                    title=playlist_name,
                    description="Generated automatically"
                )
                cache = init_cache(playlist_id, playlist_name, song_list)

            else:
                return

        else:
            playlist_id = create_playlist(
                youtube,
                title=playlist_name,
                description="Generated automatically"
            )
            cache = init_cache(playlist_id, playlist_name, song_list)

        if not cache:
            raise RuntimeError("Cache was not initialized")

        # Maps a cache key back to the actual Song DB object, so a
        # freshly-found video can be written back to Song.youtube_video_id
        # (see save_video_id_to_song()) once search_video() finds it.
        songs_by_key = {song_key(song): song for song in song_list}

        # -------------------
        # Add videos to playlist
        # -------------------
        for key, entry in cache["songs"].items():
            if entry["added"]:
                continue

            artist = entry["artist"]
            title = entry["title"]
            artist_synonyms = entry.get("synonyms")
            language = entry.get("language")
            artist_credits = entry.get("credits")
            title_latin = entry.get("title_latin")
            full_album = entry.get("full_album", False)

            # Step 1: a video_id already on the cache entry (pre-filled from
            # Song.youtube_video_id at init_cache() time, or left over from a
            # previous, interrupted run) is trusted only after confirming it
            # still resolves — a link can go stale after it was set.
            video_id = entry.get("video_id")

            song = songs_by_key.get(key)
            if video_id == NO_VIDEO_SENTINEL:
                _logger.info(f"Skipped {artist} - {title}: marked as having no video (N/A)")
                print(f"  ⏭ {artist} - {title}: marked as having no video on YouTube (N/A), left out")
                continue

            stored_video_id_was_invalid = False
            if video_id:
                if is_video_id_valid(video_id):
                    _logger.info(f"Reusing stored video_id={video_id} for {artist} - {title}")
                else:
                    _logger.warning(f"Stored video_id={video_id} for {artist} - {title} is no longer valid — searching again")
                    print("  ⚠ Stored YouTube link looks invalid, searching again...")
                    video_id = None
                    stored_video_id_was_invalid = True

            # Step 2: no usable stored link — search as before.
            if not video_id:
                video_id = search_video(
                    youtube, artist, entry.get("search_title") or title, artist_synonyms=artist_synonyms, language=language,
                    artist_credits=artist_credits, title_latin=title_latin, full_album=full_album,
                )
                rejected = bad_videos.why(video_id, getattr(song, "id", None)) if bad_videos and video_id else None
                if rejected:
                    _logger.info(f"Found only video_id={video_id} for {artist} - {title}, rejected before: {rejected}")
                    print(f"  ✖ The video found was rejected before ({rejected}), not added")
                    video_id = None
                if not video_id:
                    _logger.info(f"No video found for {artist} - {title}")
                    print("  ❌ No video found")
                    if stored_video_id_was_invalid:
                        # The old link is confirmed dead and nothing replaced
                        # it — clear it from both the cache and the DB so it
                        # doesn't keep getting re-validated (and failing
                        # again) on every future run.
                        entry["video_id"] = None
                        save_cache(cache)
                        if song is not None:
                            save_video_id_to_song(song, None)
                        else:
                            _logger.warning(f"Could not map {artist} - {title} back to a Song object — stale video_id not cleared from DB")
                    continue
                entry["video_id"] = video_id
                save_cache(cache)

                # Step 3: a newly-found video is saved back to the DB so
                # future playlist runs don't need to search for it again.
                if song is not None:
                    save_video_id_to_song(song, video_id)
                else:
                    _logger.warning(f"Could not map {artist} - {title} back to a Song object — video_id not persisted to DB")

            if not add_video_to_playlist(youtube, playlist_id, video_id):
                # Not added — leave entry["added"] False so this song is
                # retried on the next run instead of being silently dropped.
                continue

            entry["added"] = True
            save_cache(cache)

    except (HttpError, QuotaExceededError) as e:
        # cache is None when creating the playlist itself failed: nothing to resume
        if cache:
            save_cache(cache)
        if isinstance(e, QuotaExceededError) or is_quota_exceeded(e):
            print("\n🚫 YouTube API quota exceeded.")
            print("💾 Progress saved — you can resume later.")
            return
        raise

    except KeyboardInterrupt:
        if cache:
            save_cache(cache)
        print("\n⏸ Interrupted by user. Progress saved.")
        return

    # -------------------
    # Completed successfully
    # -------------------
    print("\nPlaylist creation complete!")
    clear_cache(playlist_name)

