import importlib.util
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests
from pydantic import ValidationError

main_path = Path(__file__).resolve().parents[1] / "src" / "main.py"
main_spec = importlib.util.spec_from_file_location("scraper_main", main_path)
if main_spec is None or main_spec.loader is None:
    raise ImportError(f"Could not load module from {main_path}")
main = importlib.util.module_from_spec(main_spec)
main_spec.loader.exec_module(main)


def test_first_run_fetches_page_with_polite_headers_and_caches_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    cache_file = tmp_path / "cache" / "catalogue-page-1.html"
    expected_html = b"<html>catalogue page</html>"
    received_request = {}

    def fake_get(url, *, headers, timeout):
        received_request.update(url=url, headers=headers, timeout=timeout)
        return SimpleNamespace(status_code=200, content=expected_html)

    monkeypatch.setattr(main.requests, "get", fake_get)

    result = main.fetch_catalogue_page(cache_file)

    assert result == expected_html
    assert cache_file.read_bytes() == expected_html
    assert received_request == {
        "url": main.CATALOGUE_URL,
        "headers": {"User-Agent": main.USER_AGENT},
        "timeout": main.REQUEST_TIMEOUT_SECONDS,
    }
    output = capsys.readouterr().out
    assert "FETCH:" in output
    assert f"Response size: {len(expected_html)} bytes" in output
    assert expected_html.decode() not in output


def test_second_run_uses_cache_without_requesting_site(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    cache_file = tmp_path / "catalogue-page-1.html"
    expected_html = b"<html>saved catalogue</html>"
    cache_file.write_bytes(expected_html)

    def unexpected_request(*args, **kwargs):
        raise AssertionError("A cache hit must not make an HTTP request")

    monkeypatch.setattr(main.requests, "get", unexpected_request)

    result = main.fetch_catalogue_page(cache_file)

    assert result == expected_html
    output = capsys.readouterr().out
    assert "CACHE HIT:" in output
    assert f"Response size: {len(expected_html)} bytes" in output


def test_non_200_response_is_not_cached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_file = tmp_path / "catalogue-page-1.html"
    monkeypatch.setattr(
        main.requests,
        "get",
        lambda *args, **kwargs: SimpleNamespace(status_code=404, content=b"error"),
    )

    with pytest.raises(requests.HTTPError, match="received HTTP 404"):
        main.fetch_catalogue_page(cache_file)

    assert not cache_file.exists()


def test_discovers_three_pages_using_next_links_and_deduplicates_urls(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    # Cached fixtures keep this test offline while exercising real HTML parsing.
    pages = {
        1: b"""
            <article class="product_pod"><h3><a href="catalogue/book-one/index.html">One</a></h3></article>
            <article class="product_pod"><h3><a href="catalogue/shared/index.html">Shared</a></h3></article>
            <ul class="pager"><li class="next"><a href="catalogue/page-2.html">next</a></li></ul>
        """,
        2: b"""
            <article class="product_pod"><h3><a href="../book-two/index.html">Two</a></h3></article>
            <article class="product_pod"><h3><a href="shared/index.html">Shared again</a></h3></article>
            <ul class="pager"><li class="next"><a href="page-3.html">next</a></li></ul>
        """,
        3: b"""
            <article class="product_pod"><h3><a href="../book-three/index.html">Three</a></h3></article>
        """,
    }
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    for page_number, html in pages.items():
        (cache_dir / f"catalogue-page-{page_number}.html").write_bytes(html)

    urls = main.discover_book_urls(cache_dir)

    assert urls == [
        "https://books.toscrape.com/catalogue/book-one/index.html",
        "https://books.toscrape.com/catalogue/shared/index.html",
        "https://books.toscrape.com/book-two/index.html",
        "https://books.toscrape.com/book-three/index.html",
    ]
    assert capsys.readouterr().out.endswith(
        "catalogue_pages=3\ndiscovered=5\nunique_urls=4\n"
    )


def test_cached_pages_do_not_wait_or_send_http_requests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    cached_page = cache_dir / "catalogue-page-1.html"
    cached_page.write_bytes(b"<html></html>")
    monkeypatch.setattr(
        main.requests,
        "get",
        lambda *args, **kwargs: pytest.fail("A cache hit must not request the site"),
    )
    monkeypatch.setattr(
        main.time,
        "sleep",
        lambda seconds: pytest.fail("A cache hit must not sleep"),
    )

    assert main.PageCache(cache_dir).fetch(main.CATALOGUE_URL, 1) == b"<html></html>"


def test_live_requests_wait_at_least_half_second_between_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = {"now": 0.0}
    waits: list[float] = []

    def fake_sleep(seconds: float) -> None:
        waits.append(seconds)
        clock["now"] += seconds

    def fake_get(*args, **kwargs):
        return SimpleNamespace(status_code=200, content=b"<html></html>")

    monkeypatch.setattr(main.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(main.time, "sleep", fake_sleep)
    monkeypatch.setattr(main.requests, "get", fake_get)

    cache = main.PageCache(tmp_path)
    cache.fetch(main.CATALOGUE_URL, 1)
    cache.fetch("https://books.toscrape.com/catalogue/page-2.html", 2)

    assert waits == [main.MIN_REQUEST_INTERVAL_SECONDS]


def test_missing_next_link_before_third_page_is_reported(
    tmp_path: Path,
) -> None:
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    (cache_dir / "catalogue-page-1.html").write_text(
        '<article class="product_pod"><h3><a href="book/index.html">Book</a></h3></article>',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="page 1 has no next-page link"):
        main.discover_book_urls(cache_dir)


def test_extracts_raw_book_fields_from_product_area() -> None:
    html = b"""
        <html>
          <body>
            <p class="price_color">wrong area price</p>
            <article class="product_page">
              <div class="product_main">
                <h1>A Sample Book</h1>
                <p class="price_color">&pound;12.34</p>
                <p class="instock availability">In stock (4 available)</p>
                <p class="star-rating Three"></p>
              </div>
              <div id="product_description" class="sub-header">
                <h2>Product Description</h2>
              </div>
              <p>A short description.</p>
            </article>
          </body>
        </html>
    """
    fetched_at = "2026-12-11T00:00:00Z"

    record = main.parse_book_detail(
        html,
        "https://books.toscrape.com/catalogue/sample/index.html",
        "https://books.toscrape.com/catalogue/page-1.html",
        fetched_at,
    )

    assert record == {
        "title": "A Sample Book",
        "product_url": "https://books.toscrape.com/catalogue/sample/index.html",
        "price_text": "£12.34",
        "availability_text": "In stock (4 available)",
        "rating_text": "Three",
        "description": "A short description.",
        "source_page": "https://books.toscrape.com/catalogue/page-1.html",
        "fetched_at": fetched_at,
    }


def test_missing_product_description_is_recorded_as_null() -> None:
    html = b"""
        <article class="product_page">
          <div class="product_main">
            <h1>Book without description</h1>
          </div>
        </article>
    """

    record = main.parse_book_detail(
        html,
        "https://books.toscrape.com/catalogue/no-description/index.html",
        "https://books.toscrape.com/catalogue/page-1.html",
        "2026-12-11T00:00:00Z",
    )

    assert record["description"] is None
    assert len(record) == 8


def test_detail_cache_preserves_original_fetch_timestamp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock_values = iter([100.0, 100.0, 200.0, 200.0])
    monkeypatch.setattr(main.time, "monotonic", lambda: next(clock_values))
    monkeypatch.setattr(
        main.requests,
        "get",
        lambda *args, **kwargs: SimpleNamespace(
            status_code=200,
            content=b"<article class='product_page'></article>",
        ),
    )
    product_url = "https://books.toscrape.com/catalogue/sample/index.html"
    cache_file = main.detail_cache_path(tmp_path, product_url)
    cache = main.PageCache(tmp_path)

    html_first, timestamp_first = cache.fetch_with_timestamp(
        product_url, 1, cache_file
    )
    html_cached, timestamp_cached = cache.fetch_with_timestamp(
        product_url, 1, cache_file
    )

    assert html_cached == html_first
    assert timestamp_cached == timestamp_first
    assert timestamp_first.endswith("Z")
    assert cache_file.with_suffix(".html.fetched_at").read_text(
        encoding="utf-8"
    ) == timestamp_first


def test_extract_details_keeps_source_catalogue_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    html = b"""
        <article class="product_page">
          <div class="product_main">
            <h1>Cached Book</h1>
            <p class="price_color">&pound;5.00</p>
            <p class="availability">In stock</p>
            <p class="star-rating One"></p>
          </div>
        </article>
    """
    product_url = "https://books.toscrape.com/catalogue/cached-book/index.html"
    source_page = "https://books.toscrape.com/catalogue/page-2.html"
    cache_file = main.detail_cache_path(tmp_path, product_url)
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_bytes(html)
    cache_file.with_suffix(".html.fetched_at").write_text(
        "2026-12-11T00:00:00Z",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        main.requests,
        "get",
        lambda *args, **kwargs: pytest.fail("A cached detail page must not fetch"),
    )

    records = main.extract_book_details(
        [(product_url, source_page)],
        cache_dir=tmp_path,
    )

    assert len(records) == 1
    assert records[0]["source_page"] == source_page
    assert records[0]["fetched_at"] == "2026-12-11T00:00:00Z"


def valid_raw_record(**overrides: str | None) -> dict[str, str | None]:
    """Build a known-good raw detail record and allow one field to be varied."""
    record: dict[str, str | None] = {
        "title": "A Sample Book",
        "product_url": "https://books.toscrape.com/catalogue/sample/index.html",
        "price_text": "£51.77",
        "availability_text": "In stock (22 available)",
        "rating_text": "Three",
        "description": None,
        "source_page": "https://books.toscrape.com/catalogue/page-1.html",
        "fetched_at": "2026-12-11T00:00:00Z",
    }
    record.update(overrides)
    return record


def test_normalizes_price_and_keeps_original_text() -> None:
    record = main.normalize_book_record(valid_raw_record())

    assert record.price_text == "£51.77"
    assert record.price_gbp == 51.77
    assert record.description is None


@pytest.mark.parametrize("price_text", ["$51.77", "£abc", "£51.777", ""])
def test_invalid_price_is_rejected(price_text: str) -> None:
    with pytest.raises(ValueError, match="Unrecognized GBP price"):
        main.normalize_book_record(valid_raw_record(price_text=price_text))


@pytest.mark.parametrize(
    ("field", "url"),
    [
        ("product_url", "http://books.toscrape.com/book/index.html"),
        ("source_page", "http://books.toscrape.com/catalogue/page-1.html"),
    ],
)
def test_schema_rejects_non_https_urls(field: str, url: str) -> None:
    with pytest.raises(ValidationError, match="URL must use https"):
        main.normalize_book_record(valid_raw_record(**{field: url}))


def test_validation_keeps_one_record_per_canonical_product_url() -> None:
    first = valid_raw_record()
    duplicate = valid_raw_record(title="Duplicate copy")

    records, errors = main.validate_records([first, duplicate])

    assert len(records) == 1
    assert records[0].title == "A Sample Book"
    assert errors == []


def test_invalid_records_are_written_to_errors_not_books(
    tmp_path: Path,
) -> None:
    valid_records, errors = main.validate_records(
        [
            valid_raw_record(),
            valid_raw_record(price_text="$51.77"),
        ]
    )

    books_file, errors_file = main.write_json_outputs(
        valid_records,
        errors,
        tmp_path / "output",
    )
    books = json.loads(books_file.read_text(encoding="utf-8"))
    rejected = json.loads(errors_file.read_text(encoding="utf-8"))

    assert len(books) == 1
    assert books[0]["price_gbp"] == 51.77
    assert rejected[0]["record"]["price_text"] == "$51.77"
    assert "Unrecognized GBP price" in rejected[0]["reason"]


def test_writing_twice_replaces_json_instead_of_appending(
    tmp_path: Path,
) -> None:
    record = main.normalize_book_record(valid_raw_record())
    output_dir = tmp_path / "output"

    books_file, _ = main.write_json_outputs([record], [], output_dir)
    main.write_json_outputs([record], [], output_dir)
    books = json.loads(books_file.read_text(encoding="utf-8"))

    assert len(books) == 1
    assert books[0]["product_url"].startswith("https://")


@pytest.mark.parametrize(
    "failure",
    [
        requests.Timeout("simulated timeout"),
        SimpleNamespace(status_code=503, content=b"server error"),
    ],
)
def test_timeout_and_server_error_are_retried(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: Exception | SimpleNamespace,
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = {"now": 0.0}
    waits: list[float] = []
    responses = [failure, SimpleNamespace(status_code=200, content=b"<html>ok</html>")]
    calls = []

    def fake_sleep(seconds: float) -> None:
        waits.append(seconds)
        clock["now"] += seconds

    def fake_get(url, *, headers, timeout):
        calls.append(url)
        result = responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(main.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(main.time, "sleep", fake_sleep)
    monkeypatch.setattr(main.random, "uniform", lambda low, high: high)
    monkeypatch.setattr(main.requests, "get", fake_get)
    stats = main.RunStats()
    cache = main.PageCache(tmp_path, stats)

    with caplog.at_level(logging.INFO, logger=main.LOGGER.name):
        html = cache.fetch("https://books.toscrape.com/example.html", 1)

    assert html == b"<html>ok</html>"
    assert len(calls) == 2
    assert waits == [main.RETRY_BASE_DELAY_SECONDS]
    assert stats.retries == 1
    assert stats.pages_fetched == 1
    log_events = [
        json.loads(record.getMessage())
        for record in caplog.records
        if record.name == main.LOGGER.name
    ]
    assert any(
        event["event"] == "retry_scheduled"
        and event["url"] == "https://books.toscrape.com/example.html"
        and event["attempt"] == 1
        and event["status_code"] == (
            503 if isinstance(failure, SimpleNamespace) else None
        )
        for event in log_events
    )


def test_transient_failures_use_exponential_jitter_up_to_five_attempts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = {"now": 0.0}
    waits: list[float] = []
    responses = [
        SimpleNamespace(status_code=503, content=b"server error", headers={})
        for _ in range(main.MAX_REQUEST_ATTEMPTS - 1)
    ]
    responses.append(
        SimpleNamespace(status_code=200, content=b"<html>ok</html>", headers={})
    )

    def fake_sleep(seconds: float) -> None:
        waits.append(seconds)
        clock["now"] += seconds

    monkeypatch.setattr(main.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(main.time, "sleep", fake_sleep)
    monkeypatch.setattr(main.random, "uniform", lambda low, high: high)
    monkeypatch.setattr(
        main.requests,
        "get",
        lambda *args, **kwargs: responses.pop(0),
    )
    stats = main.RunStats()

    response = main.PageCache(tmp_path, stats)._request_page(
        "https://books.toscrape.com/retry.html"
    )

    assert response.status_code == 200
    assert len(waits) == main.MAX_REQUEST_ATTEMPTS - 1
    assert waits == [1.0, 2.0, 4.0, 8.0]
    assert stats.retries == main.MAX_REQUEST_ATTEMPTS - 1


def test_five_failed_attempts_stop_without_a_sixth_request(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = {"now": 0.0}
    waits: list[float] = []
    calls = []

    def fake_sleep(seconds: float) -> None:
        waits.append(seconds)
        clock["now"] += seconds

    def fake_get(*args, **kwargs):
        calls.append(args[0])
        return SimpleNamespace(status_code=503, content=b"server error", headers={})

    monkeypatch.setattr(main.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(main.time, "sleep", fake_sleep)
    monkeypatch.setattr(main.random, "uniform", lambda low, high: high)
    monkeypatch.setattr(main.requests, "get", fake_get)
    stats = main.RunStats()
    url = "https://books.toscrape.com/unavailable.html"

    with pytest.raises(requests.HTTPError, match="received HTTP 503"):
        main.PageCache(tmp_path, stats)._request_page(url)

    assert calls == [url] * main.MAX_REQUEST_ATTEMPTS
    assert waits == [1.0, 2.0, 4.0, 8.0]
    assert stats.retries == main.MAX_REQUEST_ATTEMPTS - 1


def test_retry_after_seconds_allow_rate_limit_retry_and_override_jitter(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = {"now": 0.0}
    waits: list[float] = []
    responses = [
        SimpleNamespace(
            status_code=429,
            content=b"server error",
            headers={"Retry-After": "10"},
        ),
        SimpleNamespace(status_code=200, content=b"<html>ok</html>", headers={}),
    ]

    def fake_sleep(seconds: float) -> None:
        waits.append(seconds)
        clock["now"] += seconds

    monkeypatch.setattr(main.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(main.time, "sleep", fake_sleep)
    monkeypatch.setattr(main.random, "uniform", lambda low, high: low)
    monkeypatch.setattr(
        main.requests,
        "get",
        lambda *args, **kwargs: responses.pop(0),
    )

    response = main.PageCache(tmp_path)._request_page(
        "https://books.toscrape.com/retry-after.html"
    )

    assert response.status_code == 200
    assert waits == [10.0]


def test_parse_retry_after_accepts_http_dates_and_rejects_invalid_values() -> None:
    now = datetime(2026, 12, 11, 0, 0, tzinfo=timezone.utc)

    assert (
        main.parse_retry_after("Fri, 11 Dec 2026 00:00:05 GMT", now)
        == 5.0
    )
    assert main.parse_retry_after("not a date", now) is None


@pytest.mark.parametrize("status_code", [403, 404, 429])
def test_forbidden_missing_or_unadvised_rate_limit_is_not_retried(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
) -> None:
    calls = []

    def fake_get(url, **kwargs):
        calls.append(url)
        return SimpleNamespace(status_code=status_code, content=b"not available")

    monkeypatch.setattr(main.requests, "get", fake_get)

    with pytest.raises(requests.HTTPError, match=f"HTTP {status_code}"):
        main.PageCache(tmp_path).fetch(
            "https://books.toscrape.com/missing.html",
            1,
        )

    assert len(calls) == 1


def test_fake_failed_book_keeps_sixty_good_records_and_writes_report(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    source_page = "https://books.toscrape.com/catalogue/page-1.html"
    product_html = b"""
        <article class="product_page">
          <div class="product_main">
            <h1>Cached Book</h1>
            <p class="price_color">&pound;5.00</p>
            <p class="availability">In stock</p>
            <p class="star-rating One"></p>
          </div>
        </article>
    """
    entries = []
    for book_number in range(60):
        product_url = (
            f"https://books.toscrape.com/catalogue/book-{book_number}/index.html"
        )
        entries.append((product_url, source_page))
        page_file = main.detail_cache_path(cache_dir, product_url)
        page_file.write_bytes(product_html)
        page_file.with_suffix(".html.fetched_at").write_text(
            "2026-12-11T00:00:00Z",
            encoding="utf-8",
        )

    fake_url = "https://books.toscrape.com/catalogue/fake-missing-book/index.html"
    entries.append((fake_url, source_page))
    fake_requests = []

    def fake_get(url, **kwargs):
        fake_requests.append(url)
        assert url == fake_url  # Keep the failure simulation completely offline.
        return SimpleNamespace(status_code=404, content=b"not found")

    monkeypatch.setattr(main.requests, "get", fake_get)
    stats = main.RunStats()
    cache = main.PageCache(cache_dir, stats)

    raw_records = main.extract_book_details(
        entries,
        cache_dir=cache_dir,
        page_cache=cache,
        stats=stats,
    )
    valid_records, errors = main.validate_records(raw_records)
    stats.valid_records = len(valid_records)
    stats.invalid_records = len(errors)
    books_file, errors_file = main.write_json_outputs(
        valid_records,
        errors,
        tmp_path / "output",
    )
    report_file = main.write_run_report(stats, tmp_path / "output")

    books = json.loads(books_file.read_text(encoding="utf-8"))
    report = json.loads(report_file.read_text(encoding="utf-8"))

    assert len(raw_records) == 60
    assert len(books) == 60
    assert json.loads(errors_file.read_text(encoding="utf-8")) == []
    assert fake_requests == [fake_url]
    assert report["valid_records"] == 60
    assert report["invalid_records"] == 0
    assert report["failed_pages"] == 1
    assert report["failed_page_details"] == [
        {
            "url": fake_url,
            "reason": (
                f"Expected HTTP 200 from {fake_url}; received HTTP 404"
            ),
        }
    ]
