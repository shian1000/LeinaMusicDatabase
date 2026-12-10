import re

from utils.common.debug import flog
from utils.common.normalizer import normalize
from utils.common.request_pacing import RequestPacer
from utils.common.text_utils import title_resembles
from utils.discoveries.discovery_modules.cuspajz_fetcher import slug
from utils.discoveries.discovery_result import LyricsDiscoveryResult
from utils.discoveries.lyrics_pages import _text_of, fetch_page
from config.constants import TEKSTOVI_PJESAMA_MIN_INTERVAL, TEKSTOVI_PJESAMA_PAGES_MAX, TEKSTOVI_PJESAMA_URL

# Tekstovi pjesama (tekstovi-pjesama.com): Croatian / ex-Yugoslav songs, new
# ones too (Elemental's "Dobra djeca", 2026, which no other module had). A
# song's address holds no artist and a title several artists share gets a
# number ("/pjesma/kuca/" is En Face's, Elemental's is "/pjesma/kuca-2/"), and
# its search finds only articles, so the song is looked up on its artist's page
# ("/autor/<artist>/", every song on one page). Plain text only. Its terms
# don't allow reading its pages either; at the owner's choice (2026-12-10), for
# the private catalog.
MODULE_NAME = "Tekstovi pjesama (Curl)"

_pacer = RequestPacer(TEKSTOVI_PJESAMA_MIN_INTERVAL)
# <title>: "Elemental - Dobra djeca - Tekst pjesme - Tekstovi pjesama"
_PAGE_TITLE = re.compile(r"^(?P<artist>.+?) - (?P<title>.+?) - Tekst pjesme")
# A guest in the song's name on the artist's page: "Daj mi (with Master Mijagy)"
_WITH_GUEST = re.compile(r"\s*\(with [^()]*\)\s*$", re.IGNORECASE)
# Who sings a stanza, on its first line: "Refren:", "Remi:"
_SINGER_LINE = re.compile(r"^[^\s:][^:\n]{0,30}:$")
# The songs on each artist's page asked for in this run: {artist slug: [(title, url)]}
_artist_songs: dict[str, list[tuple[str, str]]] = {}


def _songs_of(artist: str) -> list[tuple[str, str]]:
    key = slug(artist)
    if key not in _artist_songs:
        soup = fetch_page(f"{TEKSTOVI_PJESAMA_URL}/autor/{key}/", "Tekstovi pjesama", _pacer)
        links = soup.select("div.item-title a[href*='/pjesma/']") if soup is not None else []
        _artist_songs[key] = [(link.get_text(strip=True), link["href"]) for link in links]
    return _artist_songs[key]


def page_lyrics(soup) -> str | None:
    """The song's stanzas, a "<p>" each, without the singer naming one."""
    stanzas = []
    for paragraph in soup.select("div.tdb_single_content .tdb-block-inner > p"):
        lines = (_text_of(paragraph) or "").splitlines()
        if lines and _SINGER_LINE.match(lines[0].strip()):
            lines = lines[1:]
        if text := "\n".join(lines).strip():
            stanzas.append(text)
    return "\n\n".join(stanzas) or None


def get_lyrics(artist: str, title: str, duration_s: float | None = None, songs=None) -> list[LyricsDiscoveryResult]:
    """The artist's songs named `title`, else those whose name resembles it;
    at most TEKSTOVI_PJESAMA_PAGES_MAX pages opened. Raises when the site
    can't be asked."""
    if not (slug(artist) and slug(title)):
        return []
    songs = _songs_of(artist)
    # Only the same name when the page has it: "Dobar dan" resembles "Dobra djeca"
    candidates = ([(name, url) for name, url in songs if normalize(_WITH_GUEST.sub("", name)) == normalize(title)]
                  or [(name, url) for name, url in songs
                      if title_resembles(title, _WITH_GUEST.sub("", name)) or title_resembles(title, name)])
    found = []
    for _, url in candidates[:TEKSTOVI_PJESAMA_PAGES_MAX]:
        soup = fetch_page(url, "Tekstovi pjesama", _pacer)
        names = _PAGE_TITLE.match(soup.title.get_text(strip=True)) if soup is not None and soup.title else None
        plain = page_lyrics(soup) if names else None
        if not (names and plain):
            flog(f"[Tekstovi pjesama] no lyrics on {url}")
            continue
        found.append(LyricsDiscoveryResult(plain=plain, matched_artist=names["artist"],
                                           matched_title=names["title"], source_ref=url))
    return found
