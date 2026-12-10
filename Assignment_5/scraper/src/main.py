"""Discover unique book URLs from the first three catalogue pages."""

import time
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup


PROJECT_DIR = Path(__file__).resolve().parents[1]
CACHE_DIR = PROJECT_DIR / "cache"
CACHE_FILE = CACHE_DIR / "catalogue-page-1.html"
CATALOGUE_URL = "https://books.toscrape.com/"
USER_AGENT = (
    "FlyRankAssignment5/1.0 "
    "(+https://github.com/Julfikar-Asif/Fly-Rank-Backend-AI-)"
)
REQUEST_TIMEOUT_SECONDS = 10
MIN_REQUEST_INTERVAL_SECONDS = 0.5
CATALOGUE_PAGE_LIMIT = 3


class PageCache:
    """Fetch catalogue pages once and reuse their saved HTML on later runs."""

    def __init__(self, cache_dir: Path = CACHE_DIR) -> None:
        self.cache_dir = cache_dir
        self.last_request_finished: float | None = None

    def fetch(
        self,
        url: str,
        page_number: int,
        cache_file: Path | None = None,
    ) -> bytes:
        """Load a page from cache, or politely request and save it."""
        page_cache = cache_file or (
            self.cache_dir / f"catalogue-page-{page_number}.html"
        )
        if page_cache.exists():
            # Cached pages are local reads, so they do not need a network delay.
            html = page_cache.read_bytes()
            print(f"CACHE HIT: {page_cache}")
        else:
            if self.last_request_finished is not None:
                # Wait after the previous live request before contacting the site again.
                elapsed = time.monotonic() - self.last_request_finished
                remaining = MIN_REQUEST_INTERVAL_SECONDS - elapsed
                if remaining > 0:
                    time.sleep(remaining)

            print(f"FETCH: {url}")
            response = requests.get(
                url,
                headers={"User-Agent": USER_AGENT},
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
            # Record the completed request even if its status is an error.
            self.last_request_finished = time.monotonic()

            # Only successful catalogue pages are valid input for the parser.
            if response.status_code != 200:
                raise requests.HTTPError(
                    f"Expected HTTP 200 from {url}; "
                    f"received HTTP {response.status_code}",
                    response=response,
                )

            html = response.content
            page_cache.parent.mkdir(parents=True, exist_ok=True)
            page_cache.write_bytes(html)

        # Report size without dumping the page markup into the terminal.
        print(f"Response size: {len(html)} bytes")
        return html


def fetch_catalogue_page(cache_file: Path = CACHE_FILE) -> bytes:
    """Keep the original Stage 1 helper for fetching page one."""
    cache = PageCache(cache_file.parent)
    return cache.fetch(CATALOGUE_URL, 1, cache_file)


def parse_catalogue_page(
    html: bytes, page_url: str
) -> tuple[list[str], str | None]:
    """Extract absolute product URLs and the catalogue's next-page URL."""
    soup = BeautifulSoup(html, "html.parser")
    book_urls = [
        urljoin(page_url, link["href"])
        for link in soup.select("article.product_pod h3 a[href]")
    ]

    next_link = soup.select_one("ul.pager li.next a[href]")
    next_url = urljoin(page_url, next_link["href"]) if next_link else None
    return book_urls, next_url


def discover_book_urls(cache_dir: Path = CACHE_DIR) -> list[str]:
    """Follow catalogue pagination for at most three pages and deduplicate books."""
    cache = PageCache(cache_dir)
    current_url = CATALOGUE_URL
    discovered_urls: list[str] = []

    for page_number in range(1, CATALOGUE_PAGE_LIMIT + 1):
        html = cache.fetch(current_url, page_number)
        page_book_urls, next_url = parse_catalogue_page(html, current_url)
        discovered_urls.extend(page_book_urls)

        # Stop exactly at the requested page limit; don't follow page four.
        if page_number < CATALOGUE_PAGE_LIMIT:
            if next_url is None:
                raise ValueError(
                    f"Catalogue page {page_number} has no next-page link"
                )
            current_url = next_url

    # dict preserves discovery order while dropping repeated product links.
    unique_urls = list(dict.fromkeys(discovered_urls))
    print(f"catalogue_pages={CATALOGUE_PAGE_LIMIT}")
    print(f"discovered={len(discovered_urls)}")
    print(f"unique_urls={len(unique_urls)}")
    return unique_urls


def main() -> None:
    """Discover the books on the first three catalogue pages."""
    discover_book_urls()


if __name__ == "__main__":
    main()
