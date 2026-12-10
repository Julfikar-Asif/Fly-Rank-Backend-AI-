# Books to Scrape practice project

A small, polite Python scraper for the Books to Scrape training site. It
collects the first three catalogue pages, extracts book details, validates
normalized records, and writes JSON outputs.

## Target classification

- **Target:** [Books to Scrape](https://books.toscrape.com/), the fictional
  bookstore linked from [ToScrape](https://toscrape.com/).
- **Why this target:** ToScrape describes Books to Scrape as a safe place for
  beginners to learn web scraping and validate scraping technology.
- **Scope:** Only the first three catalogue pages, up to 60 book listings.
- **Data collected:** Title, product URL, displayed and normalized price,
  availability, rating, description, source catalogue page, and fetch time.
- **Robots.txt:** Requested `https://books.toscrape.com/robots.txt` once; it
  returned HTTP 404, so no robots file was found. A missing file is not
  permission to scrape.
- **Appropriateness:** This limited practice uses a site that explicitly
  presents itself as a scraping sandbox and avoids unrelated sites or data.

I will not reuse this code on another site without checking its rules and terms first.

## Run it (Windows PowerShell)

From this directory, create a virtual environment, install the runtime
dependencies, then run the scraper:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe .\src\main.py
```

The run writes `output/books.json`, `output/errors.json`, and
`output/run-report.json`. The cache is stored locally in `cache/`; cached pages
are reused on later runs. To refresh the data, remove the local `cache/`
directory before running again.

To run the offline tests, install the development dependencies and run pytest:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest
```

## Record schema

Each accepted record is validated with the Pydantic `BookRecord` schema:

| Field | Type and requirements |
| --- | --- |
| `title` | Non-empty string |
| `product_url` | HTTPS URL; canonical identity for deduplication |
| `price_text` | Non-empty original price string, such as `£51.77` |
| `price_gbp` | Finite, non-negative number parsed from `price_text` |
| `availability_text` | Non-empty string |
| `rating_text` | One of `One`, `Two`, `Three`, `Four`, or `Five` |
| `description` | String or `null` when the page has no description |
| `source_page` | HTTPS catalogue-page URL |
| `fetched_at` | ISO 8601 UTC timestamp |

Extra fields are rejected. Invalid records and their validation reasons are
written to `output/errors.json`, not `books.json`. Output files are replaced
on each run, so rerunning does not append duplicate records.

## Politeness and failure handling

- Sends a named `FlyRankAssignment5` User-Agent and sets a 10-second timeout.
- Checks for HTTP 200 before parsing a response.
- Waits at least 0.5 seconds between live requests; cache reads do not contact
  the site or wait.
- Retries timeouts and HTTP 5xx responses up to five total attempts, using
  exponential backoff with jitter. It honors `Retry-After` delta-seconds and
  HTTP-date values, including for HTTP 429. HTTP 403 and 404 responses are
  never retried.
- Emits JSON-formatted request logs with the URL, status code, attempt number,
  and retry delay.
- Logs and skips a page that still fails, then reports failures in
  `output/run-report.json`.

The scraper follows the catalogue's next-page links and stops after page three.
It uses the HTML returned by the server, so a browser would only add cost and
is not needed for this assignment.

## Limitation and ethics

The parser depends on the site's current HTML structure, and cached pages are
not refreshed automatically. This project covers only the first three pages
of this practice site; it is not a general-purpose scraper.

Use an official API when one exists. Never bypass logins, paywalls, or blocks,
and collect only the data needed for the task.

## Sample run evidence

This is the report from a real run using the local cache. It found 60 valid
records, no invalid records, and no failed pages:

```json


{
  "started_at": "2026-12-10T19:58:43Z",
  "duration_seconds": 0.417,
  "pages_fetched": 0,
  "cache_hits": 63,
  "retries": 0,
  "valid_records": 60,
  "invalid_records": 0,
  "failed_pages": 0,
  "failed_page_details": []
}
```
