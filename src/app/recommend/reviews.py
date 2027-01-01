"""Cached community reviews for a book (Hardcover and Audible), kept in data/recommend/reviews.sqlite (apart from recs.sqlite,
which a rebuild replaces). Asked only when a person expands a book on Discover."""

from __future__ import annotations

import json
import sqlite3
import time
import urllib.parse
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from app.covers import net
from app.enrichment import sources
from app.providers.audible import HOSTS

KEEP_DAYS = 90
MAX_REVIEWS = 8
SOURCE_LABEL = {"hardcover": "Hardcover", "audible": "Audible", "audible_local": "Audible"}

Fetcher = Callable[[str, str, str, str], tuple[list[dict[str, Any]], bool]]


def _normalize_reviews(results: Sequence[sources.Result]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for res in results:
        label = SOURCE_LABEL.get(res.source, res.source)
        for rev in res.reviews or []:
            text = (rev.get("text") or "").strip()
            if not text:
                continue
            key = " ".join(text.lower().split())[:200]
            if key in seen:
                continue
            seen.add(key)
            out.append(
                dict(
                    source=res.source,
                    label=label,
                    user=rev.get("user") or "Reader",
                    rating=rev.get("rating"),
                    title=rev.get("title") or "",
                    text=text,
                    spoilers=bool(rev.get("spoilers")),
                    likes=int(rev.get("likes") or 0),
                    date=rev.get("date") or "",
                    url=res.url or "",
                )
            )
    out.sort(key=lambda x: (-x["likes"], x["source"]))
    return out[:MAX_REVIEWS]


def fetch_online(title: str, author: str, asin: str = "", region: str = "") -> tuple[list[dict[str, Any]], bool]:
    """Fetch reviews from Hardcover and Audible for one book. Returns `(reviews, cacheable)` where `cacheable` is False
    only when every attempted source errored or was rate-limited."""
    ctx = sources.Context(title=title, author=author, asins=[asin] if asin else [])
    results: list[sources.Result] = []
    statuses: list[str] = []

    hc_items, hc_rec = sources.hardcover(ctx)
    results.extend(hc_items)
    statuses.append(str(hc_rec.get("status") or "none"))

    if asin:
        primary = region if region in HOSTS else "uk"
        order = [primary, "us" if primary == "uk" else "uk"]
        aud_status = "none"
        for reg in order:
            host = HOSTS[reg]
            url = f"https://{host}/1.0/catalog/products/{urllib.parse.quote(asin)}?" + urllib.parse.urlencode(
                dict(response_groups=sources.AUDIBLE_GROUPS)
            )
            r = net.get(url)
            if r.status == 404:
                continue
            if not r.ok:
                aud_status = "limited" if r.limited else "error"
                break
            try:
                p = r.json().get("product") or {}
            except ValueError:
                aud_status = "error"
                break
            res = sources._audible_result("audible", asin, reg, p)
            results.append(res)
            aud_status = "found" if res.reviews else "none"
            break
        statuses.append(aud_status)

    attempted = [st for st in statuses if st != "skipped"]
    cacheable = not (attempted and all(st in ("error", "limited") for st in attempted))
    return _normalize_reviews(results), cacheable


class Reviews:
    def __init__(self, path: Path, fetcher: Fetcher | None = None):
        self.path = path
        self.fetcher: Fetcher = fetcher or fetch_online

    def _db(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=30)
        db.execute(
            "create table if not exists reviews "
            "(title_key text, author_key text, items text, fetched real, primary key (title_key, author_key))"
        )
        return db

    def stored(self, title_key: str, author_key: str) -> list[dict[str, Any]] | None:
        db = self._db()
        row = db.execute(
            "select items, fetched from reviews where title_key = ? and author_key = ?", (title_key, author_key)
        ).fetchone()
        db.close()
        return json.loads(row[0]) if row and time.time() - row[1] < KEEP_DAYS * 86400 else None

    def fetch(
        self,
        title_key: str,
        author_key: str,
        *,
        title: str = "",
        author: str = "",
        asin: str = "",
        region: str = "",
    ) -> list[dict[str, Any]]:
        kept = self.stored(title_key, author_key)
        if kept is not None:
            return kept
        items, cacheable = self.fetcher(title, author, asin, region)
        if cacheable:
            db = self._db()
            with db:
                db.execute(
                    "insert or replace into reviews values (?,?,?,?)",
                    (title_key, author_key, json.dumps(items), time.time()),
                )
            db.close()
        return items
