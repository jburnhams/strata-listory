"""Audible's "listeners also chose" list for a marked book, kept in data/recommend/sims.sqlite (apart from recs.sqlite, which a rebuild
replaces). The same unofficial catalogue endpoint the identification search uses, asked only for books a person has marked."""

from __future__ import annotations

import json
import sqlite3
import time
import urllib.parse
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from app.identify.textkeys import person_key, title_key, title_main
from app.providers.base import Http

HOSTS = dict(uk="api.audible.co.uk", us="api.audible.com")
KEEP_DAYS = 90

Request = Callable[[str], Any]


def http_request() -> Request:
    return Http("Audible", 1.0).request


class Sims:
    def __init__(self, path: Path, request: Request | None = None):
        self.path, self.request = path, request or http_request()

    def _db(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=30)
        db.execute(
            "create table if not exists sims (asin text, region text, items text, fetched real, primary key (asin, region))"
        )
        return db

    def stored(self, asin: str, region: str) -> list[dict[str, str]] | None:
        if not self.path.exists():
            return None
        db = self._db()
        try:
            row = db.execute("select items, fetched from sims where asin = ? and region = ?", (asin, region)).fetchone()
        finally:
            db.close()
        return json.loads(row[0]) if row and time.time() - row[1] < KEEP_DAYS * 86400 else None

    def stored_many(self, pairs: Iterable[tuple[str, str]]) -> dict[tuple[str, str], list[dict[str, str]]]:
        """Read-only batch lookup across `(asin, region)` pairs without creating `sims.sqlite`."""
        want = set(pairs)
        if not want or not self.path.exists():
            return {}
        asins = list({asin for asin, _ in want})
        cutoff = time.time() - KEEP_DAYS * 86400
        out: dict[tuple[str, str], list[dict[str, str]]] = {}
        db = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, timeout=30)
        try:
            for start in range(0, len(asins), 500):
                chunk = asins[start : start + 500]
                placeholders = ",".join("?" for _ in chunk)
                rows = db.execute(
                    f"select asin, region, items from sims where asin in ({placeholders}) and fetched > ?",
                    (*chunk, cutoff),
                ).fetchall()
                for asin, region, items in rows:
                    if (asin, region) in want:
                        out[(asin, region)] = json.loads(items)
        except sqlite3.OperationalError:
            return {}
        finally:
            db.close()
        return out

    def fetch(self, asin: str, region: str) -> list[dict[str, str]]:
        kept = self.stored(asin, region)
        if kept is not None:
            return kept
        query = urllib.parse.urlencode(
            dict(similarity_type="RawSimilarities", num_results=50, response_groups="contributors,product_desc")
        )
        raw = self.request(f"https://{HOSTS.get(region, HOSTS['uk'])}/1.0/catalog/products/{asin}/sims?{query}") or {}
        items = [
            dict(asin=p.get("asin", ""), title=p.get("title", ""), author=(p.get("authors") or [{}])[0].get("name", ""))
            for p in raw.get("similar_products") or []
        ]
        db = self._db()
        with db:
            db.execute("insert or replace into sims values (?,?,?,?)", (asin, region, json.dumps(items), time.time()))
        db.close()
        return items


def resolve(recs: sqlite3.Connection, items: list[dict[str, str]], not_by: str) -> list[int]:
    """The listed books this index knows, in Audible's order, without the seed's own author."""
    out: list[int] = []
    for item in items:
        author = person_key(item["author"])
        row = None
        for key in (title_key(item["title"]), title_main(item["title"])):
            row = (
                row
                or recs.execute(
                    "select id, author_key from book where title_key = ? and author_key = ?", (key, author)
                ).fetchone()
            )
        row = row or recs.execute("select id, author_key from book where asin = ?", (item["asin"],)).fetchone()
        if row and row[1] != not_by and row[0] not in out:
            out.append(row[0])
    return out
