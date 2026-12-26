import re
import time
from urllib.parse import quote

from bs4 import BeautifulSoup
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from config.constants import ALBUM_TYPE_COMPILATION, PROJECT_ROOT, SPELLING_CHECK_THRESHOLD
from utils.common.debug import flog, slog
from utils.common.selenium_sessions import get_global_driver
from utils.common.soundtrack_names import soundtrack_work
from utils.common.text_utils import is_blacklisted_album, looks_like_compilation, similarity
from utils.discoveries.discovery_result import DiscoveryResult, YearDiscoveryResult

# Scrapes the public open.spotify.com web player instead of calling the
# official Web API, so no app registration / client_id-client_secret is
# needed. Searching and viewing track/album pages on open.spotify.com works
# without being logged in. Trade-off: this depends on undocumented frontend
# markup (data-testid attributes) rather than a stable API contract, so it's
# more likely to break if Spotify changes their web player.
MODULE_NAME = "Spotify fetcher (Selenium)"

# Last page that failed to load, overwritten each time - to see whether it was
# a cookie wall, an empty search or markup that changed.
DEBUG_SNAPSHOT_FILE = PROJECT_ROOT / "debug_spotify.html"


def _save_snapshot(driver) -> None:
    try:
        with open(DEBUG_SNAPSHOT_FILE, "w", encoding="utf-8") as f:
            f.write(driver.page_source)
    except Exception as e:
        flog(f"[Spotify] couldn't save the page to {DEBUG_SNAPSHOT_FILE.name}: {type(e).__name__}: {e}")


def _search_url(text: str, kind: str) -> str:
    # The query is a *path* segment here, so "/" must be escaped too (quote()
    # leaves it alone by default): "Jidyszland / Yiddishland" otherwise splits
    # the path and the search page never loads.
    return f"https://open.spotify.com/search/{quote(text, safe='')}/{kind}"


def _best_match(candidates, artist: str, title: str):
    """The value of the (value, title, artists) candidate whose title and
    artist both clear the similarity threshold, the best of them; None when
    none does."""
    best = None
    best_score = 0.0
    for value, found_title, found_artists in candidates:
        if not found_artists:
            continue
        title_sim = similarity(title, found_title)
        artist_sim = max(similarity(artist, a) for a in found_artists)
        if title_sim < SPELLING_CHECK_THRESHOLD or artist_sim < SPELLING_CHECK_THRESHOLD:
            continue
        if min(title_sim, artist_sim) > best_score:
            best_score = min(title_sim, artist_sim)
            best = value
    return best


def _artist_names(element) -> list[str]:
    return [a.get_text(strip=True) for a in element.select('a[href^="/artist/"]')]


def _find_matching_track(soup: BeautifulSoup, artist: str, title: str):
    """(href, matched_title, matched_artist) of the best-matching row of the
    '/tracks' search results grid, None if nothing clears the threshold."""
    def rows():
        for row in soup.select('[data-testid="tracklist-row"]'):
            link = row.select_one('a[href^="/track/"]')
            if link:
                artists = _artist_names(row)
                row_title = link.get_text(strip=True)
                yield (link["href"], row_title, artists[0] if artists else None), row_title, artists
    return _best_match(rows(), artist, title)


def _extract_album_from_track_page(soup: BeautifulSoup):
    """Returns (album, matched_title, matched_artist) or None."""
    section = soup.select_one('[data-testid="track-page"]')
    if not section:
        return None

    album_link = section.select_one('a[href^="/album/"]')
    if not album_link:
        return None
    album = album_link.get_text(strip=True)

    title_el = section.select_one('[data-testid="entityTitle"]')
    matched_title = title_el.get_text(strip=True) if title_el else None

    artist_el = section.select_one('a[data-testid="creator-link"]')
    matched_artist = artist_el.get_text(strip=True) if artist_el else None

    return album, matched_title, matched_artist


def _is_various_artists_album(soup: BeautifulSoup) -> bool:
    """A compilation's page names no artist (only "Various Artists", not a
    link) and its tracks have different artists. Both are needed, so that a
    change in Spotify's markup can't turn one artist's album into a compilation."""
    page = soup.select_one('[data-testid="album-page"]')
    if not page or page.select_one('a[data-testid="creator-link"]'):
        return False
    links = (row.select_one('a[href^="/artist/"]') for row in page.select('[data-testid="tracklist-row"]'))
    return len({link.get_text(strip=True) for link in links if link}) > 1


def get_album_name(artist: str, title: str) -> DiscoveryResult | None:
    driver = get_global_driver()
    if driver is None:
        flog("[Spotify] No browser available.")
        return None

    search_url = _search_url(f"{artist} {title}", "tracks")
    slog(search_url, priority=1)
    driver.get(search_url)
    time.sleep(2)

    try:
        WebDriverWait(driver, 8).until(
            EC.presence_of_all_elements_located((By.CSS_SELECTOR, '[data-testid="tracklist-row"]'))
        )
    except Exception:
        flog("[Spotify] No search results found")
        return None

    soup = BeautifulSoup(driver.page_source, "html.parser")
    match = _find_matching_track(soup, artist, title)
    if not match:
        flog("[Spotify] No matching track in search results")
        return None

    href, row_title, row_artist = match
    track_url = f"https://open.spotify.com{href}"
    slog(f"[Spotify] Found matching track: {track_url}", priority=1)
    driver.get(track_url)
    time.sleep(2)

    try:
        WebDriverWait(driver, 8).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, '[data-testid="track-page"]'))
        )
    except Exception:
        flog("[Spotify] Track page didn't load")
        return None

    track_soup = BeautifulSoup(driver.page_source, "html.parser")
    extracted = _extract_album_from_track_page(track_soup)
    if not extracted:
        return None

    album, matched_title, matched_artist = extracted
    if is_blacklisted_album(album, artist):
        return None

    # The track page doesn't say what kind of album it is, only the album's own
    # page does. One that doesn't load keeps the album. A soundtrack stays.
    album_href = track_soup.select_one('[data-testid="track-page"] a[href^="/album/"]')["href"]
    if not soundtrack_work(album):
        album_soup = _load(
            driver, f"https://open.spotify.com{album_href}", '[data-testid="album-page"] [data-testid="tracklist-row"]'
        )
        if album_soup and _is_various_artists_album(album_soup):
            flog(f"[Spotify] '{album}' is a various-artists compilation, skipping it")
            return None

    # The track page's date is its album's - what Years reads off it too
    year = _extract_year_from_page(track_soup, "track-page")
    album_id = _SPOTIFY_URL_RE.match(f"open.spotify.com{album_href.split('?')[0]}")
    return DiscoveryResult(
        album=album,
        matched_title=matched_title or row_title,
        matched_artist=matched_artist or row_artist,
        year=year.year if year else None,
        album_ids={"spotify_album_id": album_id.group(2)} if album_id else {},
    )


def _find_matching_album(soup: BeautifulSoup, artist: str, album: str):
    """The href of the best-matching '/albums' search result card, None if
    nothing clears the threshold."""
    def cards():
        for card in soup.select('[data-encore-id="card"]'):
            link = card.select_one('a[href^="/album/"]')
            title_el = card.select_one('[data-encore-id="cardTitle"]')
            if link and title_el:
                yield link["href"], title_el.get("title") or title_el.get_text(strip=True), _artist_names(card)
    return _best_match(cards(), artist, album)


def _load(driver, url: str, wait_selector: str) -> BeautifulSoup | None:
    driver.get(url)
    time.sleep(2)
    try:
        WebDriverWait(driver, 8).until(
            EC.presence_of_all_elements_located((By.CSS_SELECTOR, wait_selector))
        )
    except Exception:
        flog(f"[Spotify] Nothing matching {wait_selector} on {url} (page saved to {DEBUG_SNAPSHOT_FILE})")
        _save_snapshot(driver)
        return None
    return BeautifulSoup(driver.page_source, "html.parser")


def _extract_year_from_page(soup: BeautifulSoup, page_testid: str) -> YearDiscoveryResult | None:
    """Read the header of a track or album page. Its release-date is the
    release date of the track's album (for a single, the single itself) -
    only to be offered when the album reads like a compilation: "40 Piosenek
    Danuty Rinn" is of 2015, its songs of the 1970s."""
    section = soup.select_one(f'[data-testid="{page_testid}"]')
    if not section:
        return None
    date_el = section.select_one('[data-testid="release-date"]')
    match = re.search(r"\d{4}", date_el.get_text(strip=True)) if date_el else None
    if not match:
        return None

    title_el = section.select_one('[data-testid="entityTitle"]')
    artist_el = section.select_one('a[data-testid="creator-link"]')
    album_el = section.select_one('a[href^="/album/"]') if page_testid == "track-page" else None
    album = album_el.get_text(strip=True) if album_el else None
    unsure = looks_like_compilation(album) and not soundtrack_work(album)
    return YearDiscoveryResult(
        year=int(match.group(0)),
        needs_review=unsure,
        source_url=f'"{album}", maybe a compilation' if unsure else None,
        release_kind=ALBUM_TYPE_COMPILATION if unsure else None,
        matched_title=title_el.get_text(strip=True) if title_el else None,
        matched_artist=artist_el.get_text(strip=True) if artist_el else None,
    )


def get_release_year(artist: str, query: str, is_single: bool) -> YearDiscoveryResult | None:
    """is_single=True: query is a song title, read off its track page.
    is_single=False: query is an album title, searched among albums and read
    off the album page."""
    driver = get_global_driver()
    if driver is None:
        flog("[Spotify] No browser available.")
        return None

    kind, row_selector = ("tracks", '[data-testid="tracklist-row"]') if is_single else ("albums", '[data-encore-id="card"]')
    search_url = _search_url(f"{artist} {query}", kind)
    slog(search_url, priority=1)
    soup = _load(driver, search_url, row_selector)
    if soup is None:
        return None

    if is_single:
        match = _find_matching_track(soup, artist, query)
        href = match[0] if match else None
        page_testid = "track-page"
    else:
        href = _find_matching_album(soup, artist, query)
        page_testid = "album-page"
    if not href:
        flog(f"[Spotify] No matching {kind} in search results")
        return None

    page = _load(driver, f"https://open.spotify.com{href}", f'[data-testid="{page_testid}"]')
    if page is None:
        return None
    return _extract_year_from_page(page, page_testid)


# open.spotify.com/album/<id> or /track/<id>, optionally with a locale prefix
# ("/intl-pl/") and a share-tracking query ("?si=...").
_SPOTIFY_URL_RE = re.compile(
    r"^(?:https?://)?open\.spotify\.com/(?:intl-[a-z-]+/)?(album|track)/([A-Za-z0-9]+)", re.IGNORECASE
)


def normalize_spotify_url(url: str) -> str | None:
    """Canonical "https://open.spotify.com/<album|track>/<id>", or None if
    `url` isn't a Spotify album/track link."""
    match = _SPOTIFY_URL_RE.match((url or "").strip())
    if not match:
        return None
    return f"https://open.spotify.com/{match.group(1).lower()}/{match.group(2)}"


def get_release_year_from_url(url: str) -> YearDiscoveryResult | None:
    """Release year read straight off a known album/track page (a song's
    stored spotify_url), skipping the search entirely."""
    url = normalize_spotify_url(url)
    if url is None:
        return None
    driver = get_global_driver()
    if driver is None:
        flog("[Spotify] No browser available.")
        return None
    page_testid = "album-page" if "/album/" in url else "track-page"
    page = _load(driver, url, f'[data-testid="{page_testid}"]')
    if page is None:
        return None
    return _extract_year_from_page(page, page_testid)
