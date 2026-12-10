"""Discover catalogue books and extract their raw product-page details."""

import hashlib
import json
import re
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Literal
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from pydantic import BaseModel, ConfigDict, HttpUrl, ValidationError, field_validator


PROJECT_DIR = Path(__file__).resolve().parents[1]
CACHE_DIR = PROJECT_DIR / "cache"
CACHE_FILE = CACHE_DIR / "catalogue-page-1.html"
OUTPUT_DIR = PROJECT_DIR / "output"
BOOKS_FILE = OUTPUT_DIR / "books.json"
ERRORS_FILE = OUTPUT_DIR / "errors.json"
CATALOGUE_URL = "https://books.toscrape.com/"
USER_AGENT = (
    "FlyRankAssignment5/1.0 "
    "(+https://github.com/Julfikar-Asif/Fly-Rank-Backend-AI-)"
)
REQUEST_TIMEOUT_SECONDS = 10
MIN_REQUEST_INTERVAL_SECONDS = 0.5
CATALOGUE_PAGE_LIMIT = 3
PRICE_PATTERN = re.compile(r"^£\s*(\d+(?:\.\d{1,2})?)$")


class BookRecord(BaseModel):
    """Validated shape of a normalized book record written to books.json."""

    model_config = ConfigDict(extra="forbid")

    title: str
    product_url: HttpUrl
    price_text: str
    price_gbp: float
    availability_text: str
    rating_text: Literal["One", "Two", "Three", "Four", "Five"]
    description: str | None = None
    source_page: HttpUrl
    fetched_at: datetime

    @field_validator("title", "price_text", "availability_text")
    @classmethod
    def required_text_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("value must not be blank")
        return value

    @field_validator("product_url", "source_page")
    @classmethod
    def urls_must_use_https(cls, value: HttpUrl) -> HttpUrl:
        if value.scheme != "https":
            raise ValueError("URL must use https")
        return value

    @field_validator("price_gbp")
    @classmethod
    def price_must_be_finite_and_non_negative(cls, value: float) -> float:
        if value < 0 or not float("-inf") < value < float("inf"):
            raise ValueError("price_gbp must be a finite, non-negative number")
        return value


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
        """Load HTML from cache, or politely request and save it."""
        html, _ = self.fetch_with_timestamp(url, page_number, cache_file)
        return html

    def fetch_with_timestamp(
        self,
        url: str,
        page_number: int,
        cache_file: Path | None = None,
    ) -> tuple[bytes, str]:
        """Return cached or fetched HTML with its original UTC fetch time."""
        page_cache = cache_file or (
            self.cache_dir / f"catalogue-page-{page_number}.html"
        )
        timestamp_cache = page_cache.with_suffix(page_cache.suffix + ".fetched_at")
        if page_cache.exists():
            # Cached pages are local reads, so they do not need a network delay.
            html = page_cache.read_bytes()
            print(f"CACHE HIT: {page_cache}")
            if timestamp_cache.exists():
                fetched_at = timestamp_cache.read_text(encoding="utf-8")
            else:
                # Older caches have no timestamp; record when this cache was adopted.
                fetched_at = current_utc_timestamp()
                timestamp_cache.write_text(fetched_at, encoding="utf-8")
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
            fetched_at = current_utc_timestamp()
            page_cache.parent.mkdir(parents=True, exist_ok=True)
            page_cache.write_bytes(html)
            timestamp_cache.write_text(fetched_at, encoding="utf-8")

        # Report size without dumping the page markup into the terminal.
        print(f"Response size: {len(html)} bytes")
        return html, fetched_at


def current_utc_timestamp() -> str:
    """Return a consistent ISO 8601 UTC timestamp for provenance."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace(
        "+00:00", "Z"
    )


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
    entries = discover_book_entries(cache_dir)
    return [product_url for product_url, _ in entries]


def discover_book_entries(
    cache_dir: Path = CACHE_DIR,
    page_cache: PageCache | None = None,
) -> list[tuple[str, str]]:
    """Return each unique product URL with the catalogue page it came from."""
    cache = page_cache or PageCache(cache_dir)
    current_url = CATALOGUE_URL
    discovered_entries: list[tuple[str, str]] = []

    for page_number in range(1, CATALOGUE_PAGE_LIMIT + 1):
        html = cache.fetch(current_url, page_number)
        page_book_urls, next_url = parse_catalogue_page(html, current_url)
        discovered_entries.extend(
            (product_url, current_url) for product_url in page_book_urls
        )

        # Stop exactly at the requested page limit; don't follow page four.
        if page_number < CATALOGUE_PAGE_LIMIT:
            if next_url is None:
                raise ValueError(
                    f"Catalogue page {page_number} has no next-page link"
                )
            current_url = next_url

    # Keep the first source page for each URL and preserve discovery order.
    unique_by_url: dict[str, str] = {}
    for product_url, source_page in discovered_entries:
        unique_by_url.setdefault(product_url, source_page)
    unique_entries = list(unique_by_url.items())
    print(f"catalogue_pages={CATALOGUE_PAGE_LIMIT}")
    print(f"discovered={len(discovered_entries)}")
    print(f"unique_urls={len(unique_entries)}")
    return unique_entries


def detail_cache_path(cache_dir: Path, product_url: str) -> Path:
    """Build a stable, filesystem-safe cache filename from a product URL."""
    url_hash = hashlib.sha256(product_url.encode("utf-8")).hexdigest()[:16]
    return cache_dir / f"book-{url_hash}.html"


def parse_book_detail(
    html: bytes,
    product_url: str,
    source_page: str,
    fetched_at: str,
) -> dict[str, str | None]:
    """Extract the eight raw fields from the product page's content area."""
    soup = BeautifulSoup(html, "html.parser")
    product = soup.select_one("article.product_page")
    product_main = product.select_one(".product_main") if product else None

    def text_from(selector: str) -> str | None:
        element = product_main.select_one(selector) if product_main else None
        return element.get_text(" ", strip=True) if element else None

    rating_element = (
        product_main.select_one("p.star-rating") if product_main else None
    )
    rating_text = None
    if rating_element:
        # The rating is stored as a CSS class (for example, "star-rating Three").
        rating_text = next(
            (
                class_name
                for class_name in rating_element.get("class", [])
                if class_name != "star-rating"
            ),
            None,
        )

    description_element = (
        product.select_one("#product_description + p") if product else None
    )
    description = (
        description_element.get_text(" ", strip=True)
        if description_element
        else None
    )

    return {
        "title": text_from("h1"),
        "product_url": product_url,
        "price_text": text_from(".price_color"),
        "availability_text": text_from(".availability"),
        "rating_text": rating_text,
        "description": description,
        "source_page": source_page,
        "fetched_at": fetched_at,
    }


def extract_book_details(
    entries: list[tuple[str, str]],
    cache_dir: Path = CACHE_DIR,
    page_cache: PageCache | None = None,
) -> list[dict[str, str | None]]:
    """Fetch/cache every product page and return its raw record."""
    cache = page_cache or PageCache(cache_dir)
    active_cache_dir = cache.cache_dir
    records = []
    for book_number, (product_url, source_page) in enumerate(entries, start=1):
        html, fetched_at = cache.fetch_with_timestamp(
            product_url,
            book_number,
            detail_cache_path(active_cache_dir, product_url),
        )
        records.append(
            parse_book_detail(html, product_url, source_page, fetched_at)
        )
    return records


def price_text_to_gbp(price_text: str | None) -> float:
    """Parse a displayed pound price into a numeric GBP value."""
    if price_text is None:
        raise ValueError("price_text is missing")

    match = PRICE_PATTERN.fullmatch(price_text.strip())
    if match is None:
        raise ValueError(f"Unrecognized GBP price: {price_text!r}")

    # Decimal avoids introducing binary rounding while parsing the text value.
    return float(Decimal(match.group(1)))


def normalize_book_record(raw_record: dict[str, str | None]) -> BookRecord:
    """Add the numeric price and validate all fields against the Pydantic schema."""
    normalized_record = {
        **raw_record,
        "price_gbp": price_text_to_gbp(raw_record.get("price_text")),
    }
    return BookRecord.model_validate(normalized_record)


def validate_records(
    raw_records: list[dict[str, str | None]],
) -> tuple[list[BookRecord], list[dict[str, object]]]:
    """Separate valid normalized records from invalid records and their reasons."""
    valid_records: list[BookRecord] = []
    errors: list[dict[str, object]] = []
    seen_product_urls: set[str] = set()

    for raw_record in raw_records:
        try:
            record = normalize_book_record(raw_record)
        except (ValueError, ValidationError) as error:
            errors.append({"record": raw_record, "reason": str(error)})
            continue

        # Pydantic validates/normalizes the URL before it is used as the identity.
        canonical_url = str(record.product_url)
        if canonical_url in seen_product_urls:
            continue
        seen_product_urls.add(canonical_url)
        valid_records.append(record)

    return valid_records, errors


def write_json_outputs(
    valid_records: list[BookRecord],
    errors: list[dict[str, object]],
    output_dir: Path = OUTPUT_DIR,
) -> tuple[Path, Path]:
    """Overwrite the JSON outputs so reruns replace records instead of appending."""
    output_dir.mkdir(parents=True, exist_ok=True)
    books_file = output_dir / "books.json"
    errors_file = output_dir / "errors.json"

    books_data = [record.model_dump(mode="json") for record in valid_records]
    books_file.write_text(
        json.dumps(books_data, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    errors_file.write_text(
        json.dumps(errors, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return books_file, errors_file


def main() -> None:
    """Extract, validate, and save the first three catalogue pages of books."""
    # Share the cache and request timer so politeness applies across all page types.
    cache = PageCache(CACHE_DIR)
    entries = discover_book_entries(page_cache=cache)
    raw_records = extract_book_details(entries, page_cache=cache)
    if raw_records:
        print(json.dumps(raw_records[0], indent=2, ensure_ascii=False))
    print(f"detail_pages={len(raw_records)}")

    valid_records, errors = validate_records(raw_records)
    books_file, errors_file = write_json_outputs(valid_records, errors)
    print(f"valid_records={len(valid_records)}")
    print(f"invalid_records={len(errors)}")
    print(f"books_file={books_file}")
    print(f"errors_file={errors_file}")


if __name__ == "__main__":
    main()
