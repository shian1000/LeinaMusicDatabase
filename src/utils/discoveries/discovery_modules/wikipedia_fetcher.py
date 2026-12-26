import warnings
import wikipedia
import requests
import re
import time
from bs4 import BeautifulSoup, GuessedAtParserWarning

from utils.common.debug import flog, slog
from utils.common.normalizer import normalize
from utils.common.text_utils import is_blacklisted_album, title_resembles
from utils.discoveries.discovery_result import DiscoveryResult, GenreDiscoveryResult
from config.constants import MUSICBRAINZ_API_USER_AGENT, SINGLES_ALBUM

# The wikipedia package parses HTML internally without picking a parser,
# which triggers this warning on every call — silence it here since our
# own BeautifulSoup calls below all specify "html.parser" explicitly.
warnings.filterwarnings("ignore", category=GuessedAtParserWarning, module="wikipedia")

# Wikimedia asks for a real contact in the User-Agent, like MusicBrainz: the
# project's, for our own page fetches and the wikipedia package's API calls
USER_AGENT = MUSICBRAINZ_API_USER_AGENT
wikipedia.set_user_agent(USER_AGENT)


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

MODULE_NAME = "Wikipedia fetcher (Curl)"
FROM_ALBUM_MARKER = "from the album"
STRIP_CHARS = " \"''\u201c\u2018\u201d\u2019"
GENERIC_HEADINGS = {
    "track listing", "tracklist", "track list",
    "disc 1", "disc 2", "disc 3",
    "side a", "side b", "side c", "side d",
    "standard edition", "deluxe edition", "bonus tracks",
}
# Between the names of a song's joint credit in an infobox
CREDIT_SEPARATORS = re.compile(r",\s*|\s+(?:and|&|featuring|feat\.|with)\s+", re.IGNORECASE)
# Sections whose lists are links, citations or songs outside any album, never a
# track listing: on a franchise page "See also" lists "Wangan Midnight", which
# held "Night"; "Depeche Mode discography" lists "Heroes" under "Music videos"
NON_TRACK_HEADINGS = {
    "contents", "see also", "references", "notes", "footnotes", "citations",
    "sources", "bibliography", "further reading", "external links",
    "music videos", "video albums", "videography", "filmography",
    "track listings and formats", "track listing and formats", "formats and track listings",
    "charts", "weekly charts", "year-end charts", "certifications", "release history",
    "personnel", "credits and personnel", "cover versions", "covers", "accolades", "tours",
    # a composer's page: Kutavičius' piece got the album "Works"
    "works", "selected works", "list of works", "compositions", "selected compositions", "list of compositions",
}
# A page about one song: "Heart of Glass (song)", "Heroes (David Bowie song)"
SONG_PAGE_TITLE = re.compile(r"\((?:[^()]*\s)?(?:song|single)\)\s*$", re.IGNORECASE)
SONG_INFOBOX_HEADER = re.compile(r"^(?:promotional\s+)?(?:single|song)\s+by\b", re.IGNORECASE)
# A song infobox's "Genre" row; its values are links, or text split at these
GENRE_LABEL = re.compile(r"^genres?$", re.IGNORECASE)
GENRE_SEPARATORS = re.compile(r"\s*[,;\n]\s*")
# Genres a song's page names come from its editors, not always sourced: the
# owner reviews them (discoveries_manager.discover_genre())
GENRE_NEVER_SURE = True


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def get_album_name(artist: str, title: str) -> DiscoveryResult | None:
    """Search Wikipedia for a song and return the album name, or None.

    On a song page matched_artist is its infobox's "Single by X", so the
    manager can turn down another artist's song of a resembling title
    ("TwoForty - Love Affair" found Alicia Keys' "Teenage Love Affair").
    matched_title stays None: the page is picked by its title resembling the
    queried one, so there's no independent title match to report."""
    page = _fetch_wikipedia_page(artist, title)
    if not page:
        return None

    soup = _fetch_soup(page.url)
    if not soup:
        return None

    # The song's own page ("Low (Cracker song)"), not an artist or album page
    # that merely contains a short title ("Low" in "Lower Than Atlantis")
    matched_artist = None
    if title_resembles(title, page.title):
        album = _extract_from_infobox(soup, title)
        matched_artist = _infobox_artist(soup, artist)
    elif _is_song_page(soup, page.title):
        # Another song's page: its lists are the single's formats, never an
        # album's tracks ("Heart - Of Glass" found "Heart of Glass (song)",
        # whose title names the artist, and took "Track listings and formats")
        flog(f"[Wikipedia] '{page.title}' is another song's page")
        return None
    elif _page_is_about_artist(soup, page.title, artist):
        album = _extract_from_track_listing(soup, page.title, title, artist)
    else:
        flog(f"[Wikipedia] '{page.title}' is neither {artist}'s page nor an album of theirs")
        return None

    if not album:
        flog(f"[Wikipedia] No album for the song on '{page.title}'")
        return None

    album = clean_album_title(album, artist)
    if is_blacklisted_album(album, artist):
        return None
    return DiscoveryResult(album=album, matched_artist=matched_artist)


def get_genre(artist: str, title: str, songs=None) -> GenreDiscoveryResult | None:
    """The genres in the infobox of the song's own page - never an album's or
    the artist's page. matched_artist as for get_album_name(); the title
    check is the page's title resembling the queried one."""
    page = _fetch_wikipedia_page(artist, title, strict=True)
    if not page:
        return None
    soup = _fetch_soup(page.url, strict=True)
    if not (title_resembles(title, SONG_PAGE_TITLE.sub("", page.title).strip()) and _is_song_page(soup, page.title)):
        flog(f"[Wikipedia] '{page.title}' isn't the page of '{artist} - {title}'")
        return None
    genres = _infobox_genres(soup)
    if not genres:
        flog(f"[Wikipedia] no genre in the infobox of '{page.title}'")
        return None
    return GenreDiscoveryResult(genres, matched_artist=_infobox_artist(soup, artist), source_ref=page.url,
                                never_sure=True)


# ---------------------------------------------------------------------------
# Helpers: fetching
# ---------------------------------------------------------------------------

def _fetch_wikipedia_page(artist: str, title: str, strict: bool = False):
    """Search Wikipedia and return the first matching page, or None. strict:
    a request that fails raises instead (get_genre(): not a miss)."""
    results = _search_with_retry(f"{artist} {title}", strict)
    if not results:
        flog("[Wikipedia] No search results")
        return None

    slog(results)

    try:
        page = wikipedia.page(results[0], auto_suggest=False)
    except (wikipedia.DisambiguationError, wikipedia.PageError) as exc:
        flog(f"[Wikipedia] No page for '{results[0]}': {type(exc).__name__}")
        return None
    except requests.exceptions.RequestException as exc:
        flog(f"[Wikipedia] Page request failed: {exc}")
        if strict:
            raise
        return None

    slog(f"Page title: {page.title}")
    return page


def _search_with_retry(query: str, strict: bool = False, retries: int = 3, delay: int = 2) -> list:
    """Run wikipedia.search with retries on transient request failures; after
    the last one [], or with strict the error raised."""
    for attempt in range(retries):
        try:
            return wikipedia.search(query)
        except requests.exceptions.RequestException:
            if attempt < retries - 1:
                time.sleep(delay)
            elif strict:
                raise
    return []


def _fetch_soup(url: str, strict: bool = False) -> BeautifulSoup | None:
    headers = {"User-Agent": USER_AGENT}
    try:
        response = requests.get(url, headers=headers, timeout=10)
        response.raise_for_status()
        slog(response)
        return BeautifulSoup(response.text, "html.parser")
    except requests.exceptions.RequestException as exc:
        flog(f"[Wikipedia] Page fetch failed: {exc}")
        if strict:
            raise
        return None


# ---------------------------------------------------------------------------
# Helpers: extraction
# ---------------------------------------------------------------------------

def _extract_from_infobox(soup: BeautifulSoup, title: str) -> str | None:
    """Case 1: page is the song — pull album from the infobox 'from the album' field."""
    infobox = soup.find("table", class_=re.compile(r"\binfobox\b"))
    if not infobox:
        return None

    # Strategy 1: find the dedicated "from the album" <th> cell and read
    # its text directly — avoids bleeding into the next row (e.g. "Released …")
    for th in infobox.find_all("th"):
        if FROM_ALBUM_MARKER in th.get_text(separator=" ", strip=True).lower():
            # Prefer the link text if present (cleanest), else the full cell text
            link = th.find("a")
            if link:
                album = link.get_text(strip=True)
            else:
                text = th.get_text(separator=" ", strip=True)
                idx = text.lower().find(FROM_ALBUM_MARKER)
                album = text[idx + len(FROM_ALBUM_MARKER):].strip(STRIP_CHARS)
            slog(f"Infobox album (th strategy): {album}")
            return album or None

    # Strategy 2: fallback — flatten the whole infobox and regex-parse as before
    infobox_text = infobox.get_text(separator=" ", strip=True)
    slog(f"Infobox preview: {infobox_text[:300]}")

    idx = infobox_text.lower().find(FROM_ALBUM_MARKER)
    if idx == -1:
        return None

    after = (
        infobox_text[idx + len(FROM_ALBUM_MARKER):]
        .strip(STRIP_CHARS)
        .replace("\xa0", " ")
    )

    match = re.match(r"([^\"\n\(\)]+?)(?:\s{2,}|[BRG][-\s])", after) or \
            re.match(r"([^\",\.\n\(\)]+)", after)

    if not match:
        return None

    album = match.group(1).strip(STRIP_CHARS)
    slog(f"Infobox album (fallback): {album}")
    return album or None


def _infobox_artist(soup: BeautifulSoup, artist: str) -> str | None:
    """The artist a song page's infobox credits ("Single by Alicia Keys"), or
    None when it names none. Of a joint credit ("Queen and David Bowie") the
    name equal to the queried artist, which the manager's artist check would
    otherwise turn down: it doesn't split names at "and"."""
    infobox = soup.find("table", class_=re.compile(r"\binfobox\b"))
    if not infobox:
        return None
    for th in infobox.find_all("th", class_="infobox-header"):
        match = re.search(r"\bby\s+(.+)$", th.get_text(separator=" ", strip=True).replace("\xa0", " "))
        if not match:
            continue
        credit = match.group(1).strip()
        for name in CREDIT_SEPARATORS.split(credit):
            if normalize(name) and normalize(name) == normalize(artist):
                return name
        return credit or None
    return None


def _infobox_genres(soup: BeautifulSoup) -> list[str]:
    """The infobox's "Genre" row as written, in its order, without the
    citation marks ("[1]")."""
    infobox = soup.find("table", class_=re.compile(r"\binfobox\b"))
    if not infobox:
        return []
    for th in infobox.find_all("th"):
        if not GENRE_LABEL.match(th.get_text(" ", strip=True)):
            continue
        cell = th.find_next_sibling("td")
        if cell is None:
            return []
        for mark in cell.find_all("sup"):
            mark.decompose()
        links = [a.get_text(" ", strip=True) for a in cell.find_all("a")]
        names = links or GENRE_SEPARATORS.split(cell.get_text("\n", strip=True))
        return [name for name in (n.strip(STRIP_CHARS) for n in names) if name]
    return []


def _is_song_page(soup: BeautifulSoup, page_title: str) -> bool:
    """Whether the page is about one song: "(song)" in its title, or an
    infobox of a single ("Single by Blondie")."""
    if SONG_PAGE_TITLE.search(page_title):
        return True
    infobox = soup.find("table", class_=re.compile(r"\binfobox\b"))
    return infobox is not None and any(
        SONG_INFOBOX_HEADER.match(th.get_text(separator=" ", strip=True).replace("\xa0", " "))
        for th in infobox.find_all("th", class_="infobox-header")
    )


def _page_is_about_artist(soup: BeautifulSoup, page_title: str, artist: str) -> bool:
    """Whether a page that isn't the song's own can list the artist's songs: its
    title names the artist ("X discography"), or its infobox credits them
    ("Studio album by X"). A TV show's page has tables of songs too, and
    "Week 3: Krzysztof Krawczyk Week" of "Taniec z gwiazdami" came back as an album."""
    wanted = normalize(artist)
    if not wanted:
        return False
    credit = _infobox_artist(soup, artist)
    return _contains_words(normalize(page_title), wanted) or (
        credit is not None and _contains_words(normalize(credit), wanted)
    )


def _extract_from_track_listing(
    soup: BeautifulSoup, page_title: str, title: str, artist: str | None = None
) -> str | None:
    """Case 2: page is the artist/album — scan track listing sections for the song."""
    for heading_text, anchor in _iter_heading_anchors(soup):
        slog(f"Checking heading: {heading_text}")

        if heading_text.lower() in NON_TRACK_HEADINGS:
            continue

        if is_blacklisted_album(heading_text, artist) and heading_text != SINGLES_ALBUM:
            slog("Skipping blacklisted heading")
            continue

        album = _find_song_under_heading(anchor, heading_text, page_title, title)
        if album:
            return album

    slog("No track listing container matched")
    return None


def _find_song_under_heading(
    anchor, heading_text: str, page_title: str, title: str
) -> str | None:
    """Walk siblings under a heading and return the album name if the song is found."""
    for sibling in anchor.find_next_siblings():
        # Stop at the next heading or mw-heading wrapper
        if sibling.name and re.match(r"^h[1-4]$", sibling.name):
            break
        if sibling.name == "div" and "mw-heading" in " ".join(sibling.get("class", [])):
            break

        container = _find_track_container(sibling)
        if container is None:
            continue

        container_text = container.get_text(separator=" ", strip=True)
        if not _contains_words(container_text, title):
            slog(f"Container found but song not in it: {container_text[:200]}")
            continue

        slog("Song found in container")
        if heading_text.lower() in GENERIC_HEADINGS:
            album = page_title
            slog(f"Generic heading — using page title: {album}")
        else:
            album = heading_text
            slog(f"Specific heading — using heading: {album}")
        return album

    return None


def _contains_words(text: str, title: str) -> bool:
    """Whether `title` appears in `text` as whole words: a plain substring
    check let "Night" match "Wangan Midnight"."""
    pattern = r"(?<!\w)" + re.escape(title.strip().lower()) + r"(?!\w)"
    return re.search(pattern, text.lower()) is not None


def _find_track_container(sibling):
    """Return the best track container element inside (or as) a sibling, or None."""
    # Explicit tracklist table
    if sibling.name == "table" and "tracklist" in sibling.get("class", []):
        slog("Case A: top-level tracklist table")
        return sibling

    nested = sibling.find("table", class_="tracklist")
    if nested:
        slog("Case A (nested): nested tracklist table")
        return nested

    # Plain list
    if sibling.name in ("ol", "ul"):
        slog("Case B: plain ol/ul list")
        return sibling

    nested_list = sibling.find(["ol", "ul"])
    if nested_list:
        slog("Case C: nested list inside sibling")
        return nested_list

    # Generic wikitable (e.g. Singles table)
    if sibling.name == "table":
        slog("Case D: plain wikitable")
        return sibling

    return None


def _iter_heading_anchors(soup: BeautifulSoup):
    """Yield (heading_text, anchor_element) for every h1–h4 in the page."""
    for node in soup.find_all(re.compile(r"^h[1-4]$")):
        parent = node.parent
        anchor = (
            parent
            if parent and "mw-heading" in " ".join(parent.get("class", []))
            else node
        )
        yield node.get_text(strip=True), anchor


# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------

def clean_album_title(album_name: str, artist: str) -> str:
    # Try artist-specific pattern first
    pattern = re.compile(
        r"\s*\(\s*" + re.escape(artist) + r"\s+album\s*\)", re.IGNORECASE
    )
    cleaned = pattern.sub("", album_name).strip()
    if cleaned != album_name:
        return cleaned

    # Fallback: strip any " (... album)" suffix
    return re.sub(r"\s*\([^)]*\balbum\b[^)]*\)", "", album_name, flags=re.IGNORECASE).strip()