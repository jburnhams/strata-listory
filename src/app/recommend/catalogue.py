"""The books a recommendation can name: English, unabridged Audible recordings from the local index, one per (title, first author).

Every rating set is matched to these on the same key, so a rating from any source counts for the same book (identify.textkeys makes the keys)."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from app.identify.textkeys import person_key, person_variants, title_key, title_main

# a subtitle that only says what kind of book it is: "X: A Novel" is "X", "X: Volume Two" is not
GENERIC = re.compile(r"\s*[:\-–(]\s*an?\s+(?:[\w']+\s+){0,3}(?:novel|novella|thriller|mystery|memoir)\)?\s*$", re.I)


@dataclass
class Book:
    id: int
    asin: str
    region: str
    title: str
    title_key: str
    authors: list[str]
    author_keys: list[str]
    series: str
    series_pos: str
    ratings: int
    rating: float = 0.0
    keys: set[tuple[str, str]] = field(default_factory=set)

    @property
    def author_key(self) -> str:
        return self.author_keys[0]


def ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


class Catalogue:
    def __init__(self) -> None:
        self.books: list[Book] = []
        self.by_key: dict[tuple[str, str], int] = {}

    def add(self, book: Book) -> None:
        self.books.append(book)
        for key in book.keys:
            self.by_key.setdefault(key, book.id)

    def match(self, title: str, author: str) -> int | None:
        """The book with this title by this author, or None: the full title first, then the part before any subtitle."""
        names = person_variants(author)
        for t in dict.fromkeys((title_key(title), title_main(title))):
            for name in names:
                found = self.by_key.get((t, name)) if t else None
                if found is not None:
                    return found
        return None


def keys_for(title: str, authors: list[str]) -> set[tuple[str, str]]:
    return {(t, n) for t in (title_key(title), title_main(title)) if t for a in authors[:2] for n in person_variants(a)}


def load(audible_dir: Path) -> Catalogue:
    """Read the Audible index (UK first: it is the store this library is bought from, so its recording is the one shown)."""
    index = ro(audible_dir / "index.sqlite")
    authors: dict[tuple[str, str], list[str]] = {}
    for asin, region, name in index.execute("select asin, region, name from credit where role = 'Author'"):
        authors.setdefault((asin, region), []).append(name)
    cat = Catalogue()
    seen: dict[tuple[str, str], list[tuple[str, bool]]] = {}
    sql = (
        "select asin, region, title, series, series_pos, ratings from book where language = 'english' "
        "and coalesce(abridged, 0) = 0 and region = ? order by ratings desc"
    )
    for region in ("uk", "us"):
        for asin, _, title, series, pos, ratings in index.execute(sql, (region,)):
            names = authors.get((asin, region))
            if not title or not names:
                continue
            keys = keys_for(title, names)
            first = (title_main(title), person_key(names[0]))
            if not keys or not first[0] or not first[1]:
                continue
            # The same work again (the other store's recording, or with and without a subtitle), not another volume of it
            full, plain = title_key(title), title_key(GENERIC.sub("", title)) == first[0]
            versions = seen.setdefault(first, [])
            if any(full == other or plain or other_plain for other, other_plain in versions):
                continue
            versions.append((full, plain))
            cat.add(
                Book(
                    len(cat.books),
                    asin,
                    region,
                    title,
                    title_key(title),
                    names,
                    [person_key(n) for n in names],
                    series or "",
                    pos or "",
                    ratings or 0,
                    keys=keys | {first},
                )
            )
    return cat
