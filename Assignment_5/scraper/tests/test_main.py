import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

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
        lambda *args, **kwargs: SimpleNamespace(status_code=503, content=b"error"),
    )

    with pytest.raises(requests.HTTPError, match="received HTTP 503"):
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
