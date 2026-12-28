"""What every metadata provider shares: the candidate shape, a polite HTTP client (throttle, retries, 429 handling), and the response cache.

A *candidate* is a dict: source (provider name), id, asin, title, subtitle, author, authors, narrators, series, series_position, runtime_minutes, cover_url, language, release_date. Providers fill what they know and leave the rest empty (rating, ratings_count, genres, pages and url only come from community sites)."""

import contextlib
import json
import threading
from datetime import UTC, datetime, timedelta

from strata_python import http as client

from app import db
from app.ingest.observe import emit, observer

USER_AGENT = "strata-listory/0.1 (personal audiobook catalogue)"
ATTEMPTS = 3
MAX_WAIT = 30.0  # the longest a single Retry-After is honoured
COOL_DOWN = 60.0  # a provider that still says 429 after the retries is left alone this long


class MatchError(RuntimeError):
    """Raised when a provider cannot be used right now (no key, rate limited, down)."""


def candidate(source: str, **f) -> dict:
    out = dict(
        source=source,
        id="",
        asin="",
        title="",
        subtitle="",
        author="",
        authors=[],
        narrators=[],
        series="",
        series_position=None,
        runtime_minutes=None,
        cover_url="",
        language="",
        release_date="",
        rating=None,
        ratings_count=None,
        genres=[],
        pages=None,
        url="",
        original_year=None,
        publisher="",
        isbns=[],
        description="",
        abridged=None,
        reviews=[],
        rating_details={},
    )
    out.update({k: v for k, v in f.items() if k in out})
    out["author"] = out["author"] or ", ".join(out["authors"])
    return out


class Http:
    """A throttled JSON client for one provider: strata-python's `http.Http` (the gap between requests, Retry-After, a cool-down, retries) answering the way providers expect. `request` returns the parsed body, None for a 404, and raises MatchError otherwise. Every attempt is shown to the job's observer."""

    def __init__(self, label: str, min_interval: float = 0.1, headers: dict | None = None):
        self.label, self.min_interval = label, min_interval
        self._call = threading.local()  # the query body of the request this thread is making, for the observer
        self.http = client.Http(
            USER_AGENT,
            min_interval=min_interval,
            attempts=ATTEMPTS,
            max_wait=MAX_WAIT,
            cool_down=COOL_DOWN,
            headers={"Content-Type": "application/json", **(headers or {})},
            observe=self._observe,
        )

    def _observe(self, reply: client.Reply, attempt: int) -> None:
        if observer.get() is None:
            return
        entry = dict(
            source=self.label,
            url=reply.url,
            query=self._call.query,
            fetched=datetime.now(UTC).isoformat(),
            attempt=attempt,
        )
        if reply.ok:
            with contextlib.suppress(ValueError):  # a body that is not JSON is reported by `request`
                entry["raw"] = reply.text() if self._call.text else reply.json()
        else:
            entry["error"] = reply.error or f"HTTP Error {reply.status}"
            if reply.status:
                entry["status"], entry["raw"] = reply.status, reply.body.decode("utf8", errors="replace")
        emit(**entry)

    def request(self, url: str, body: dict | None = None, headers: dict | None = None, *, text: bool = False):
        self._call.query, self._call.text = body, text
        # A POST is retried only when the server says it did nothing (429): a reset must not replay it.
        reply = self.http.request("GET" if body is None else "POST", url, json_body=body, headers=headers)
        if reply.status == 404:
            return None
        if reply.limited:
            raise MatchError(f"{self.label} answered 429")
        if reply.status and not reply.ok:
            raise MatchError(f"{self.label} answered {reply.status}")
        if not reply.ok:
            raise MatchError(f"{self.label} unreachable: {reply.error}")
        try:
            return reply.text() if text else reply.json()
        except ValueError as e:
            raise MatchError(f"{self.label} unreachable: {e}") from e


def cached(key: str, fetch, days: float = 7):
    """`fetch()` once per `days` for this key (None results are cached too: a book that is not there stays not there for that long)."""
    c = db.connect()
    try:
        r = c.execute("SELECT fetched, body FROM match_cache WHERE key=?", (key,)).fetchone()
        if r and datetime.now(UTC) - datetime.fromisoformat(r["fetched"]) < timedelta(days=days):
            result = json.loads(r["body"])
            emit(source=key, fetched=r["fetched"], cached=True, raw=result)
            return result
        body = fetch()
        with c:
            c.execute(
                "INSERT OR REPLACE INTO match_cache (key, fetched, body) VALUES (?, ?, ?)",
                (key, datetime.now(UTC).isoformat(), json.dumps(body)),
            )
        return body
    finally:
        c.close()


class Provider:
    """A source of book metadata. Override `search` and/or `by_asin`; `unavailable` explains why it cannot run (for example no API key)."""

    name = ""
    label = ""
    site = ""
    matching = (
        True  # takes part in title matching by default; False for sources used only to enrich a book you already have
    )
    min_interval = 0.2  # seconds between requests to this service (its rate limit, with margin)
    cache_days = 7  # how long its responses are reused; terms ask for cached data to be kept only as long as needed and refreshed

    def unavailable(self) -> str | None:
        return None

    def by_asin(self, asin: str) -> dict | None:
        return None

    def search(self, title: str, author: str = "") -> list[dict]:
        return []

    def cover_url(self, book_id: str) -> str:
        return ""

    def cache(self, key: str, fetch):
        return cached(f"{self.name}:{key}", fetch, self.cache_days)
