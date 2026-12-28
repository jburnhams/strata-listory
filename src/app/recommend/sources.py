"""The public rating sets, each read as (reader, book) pairs for books the reader liked (4 or 5 of 5), matched to the catalogue.

Reader numbers are only unique within one set. Sources and their terms are listed in docs/recommendations.md."""

from __future__ import annotations

import csv
import gzip
import io
import json
import re
import shutil
import sqlite3
import subprocess
import tarfile
import zipfile
from collections.abc import Iterator
from pathlib import Path

import numpy as np

from app.recommend.catalogue import Catalogue

Pairs = tuple[np.ndarray, np.ndarray]  # reader ids, catalogue book ids


def _pairs(users: list[int], books: list[int]) -> Pairs:
    return np.asarray(users, dtype=np.int64), np.asarray(books, dtype=np.int64)


def _bare(title: str) -> str:
    """Goodreads and Amazon put the series in brackets after the title."""
    return re.sub(r"\s*\([^()]*#[^()]*\)\s*$", "", title or "")


def goodbooks(root: Path, cat: Catalogue) -> Pairs:
    found = {}
    with open(root / "goodbooks/books.csv", newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            for title in (r.get("original_title"), _bare(r["title"])):
                book = cat.match(title or "", r["authors"].split(", ")[0])
                if book is not None:
                    found[int(r["book_id"])] = book
                    break
    users, books = [], []
    with open(root / "goodbooks/ratings.csv", newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            book = found.get(int(r["book_id"]))
            if book is not None and int(r["rating"]) >= 4:
                users.append(int(r["user_id"]))
                books.append(book)
    return _pairs(users, books)


def _lines(path: Path) -> Iterator[str]:
    with gzip.open(path, "rt", encoding="utf-8") as f:
        yield from f


def _liked_rows(interactions: Path, out: Path) -> None:
    """Write "reader book" for each rating of 4 or 5. awk does 229 million rows in minutes; the loop is for machines without it."""
    with open(out, "w") as f:
        if shutil.which("awk"):
            subprocess.run(["awk", "-F,", "NR > 1 && $4 >= 4 {print $1, $2}", str(interactions)], stdout=f, check=True)
            return
        with open(interactions) as rows:
            next(rows)
            for row in rows:
                user, book, _, rating, _ = row.split(",")
                if int(rating) >= 4:
                    f.write(f"{user} {book}\n")


def goodreads(root: Path, cat: Catalogue) -> Pairs:
    """The UCSD Book Graph: 229 million shelf entries. Editions are folded into their work before matching."""
    base = root / "goodreads"
    names = {}
    for line in _lines(base / "goodreads_book_authors.json.gz"):
        a = json.loads(line)
        names[a["author_id"]] = a["name"]
    work_book: dict[int, int] = {}
    edition_work: dict[int, int] = {}
    for line in _lines(base / "goodreads_books.json.gz"):
        b = json.loads(line)
        edition = int(b["book_id"])
        work = int(b["work_id"] or 0) or -edition
        edition_work[edition] = work
        if work in work_book or not b["authors"]:
            continue
        book = cat.match(
            _bare(b.get("title_without_series") or b.get("title", "")), names.get(b["authors"][0]["author_id"], "")
        )
        if book is not None:
            work_book[work] = book
    with open(base / "book_id_map.csv", newline="", encoding="utf-8") as f:
        rows = [(int(r["book_id_csv"]), int(r["book_id"])) for r in csv.DictReader(f)]
    lookup = np.full(max(c for c, _ in rows) + 1, -1, dtype=np.int64)
    for code, edition in rows:
        lookup[code] = work_book.get(edition_work.get(edition, 0), -1)
    # awk drops the 70% of rows that are not a rating of 4 or 5 far faster than Python can
    liked = base / "liked.txt"
    if not liked.exists():
        _liked_rows(base / "goodreads_interactions.csv", liked.with_suffix(".part"))
        liked.with_suffix(".part").rename(liked)
    data = np.fromfile(liked, dtype=np.int64, sep=" ").reshape(-1, 2)
    book = lookup[data[:, 1]]
    keep = book >= 0
    return data[keep, 0], book[keep]


def amazon(root: Path, cat: Catalogue) -> Pairs:
    found = {}
    for line in _lines(root / "amazon/meta_Books.jsonl.gz"):
        m = json.loads(line)
        author = (m.get("author") or {}).get("name")
        if author and m.get("title"):
            book = cat.match(_bare(m["title"]), author)
            if book is not None:
                found[m["parent_asin"]] = book
    readers: dict[str, int] = {}
    users, books = [], []
    with gzip.open(root / "amazon/Books.csv.gz", "rt", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            book = found.get(r["parent_asin"])
            if book is not None and float(r["rating"]) >= 4:
                users.append(readers.setdefault(r["user_id"], len(readers)))
                books.append(book)
    return _pairs(users, books)


def bookcrossing(root: Path, cat: Catalogue) -> Pairs:
    """2004, ratings out of 10 (0 means read, not rated); liked is 7 or more."""
    users, books = [], []
    with zipfile.ZipFile(root / "bookcrossing/BX-CSV-Dump.zip") as z:

        def rows(name: str) -> Iterator[list[str]]:
            with z.open(name) as raw:
                text = io.TextIOWrapper(raw, encoding="latin-1", newline="")
                reader = csv.reader(text, delimiter=";", escapechar="\\")
                next(reader)
                yield from reader

        found = {}
        for r in rows("BX-Books.csv"):
            if len(r) > 2:
                book = cat.match(_bare(r[1]), r[2])
                if book is not None:
                    found[r[0]] = book
        for r in rows("BX-Book-Ratings.csv"):
            if len(r) == 3 and r[1] in found and int(r[2]) >= 7:
                users.append(int(r[0]))
                books.append(found[r[1]])
    return _pairs(users, books)


def librarything(root: Path, cat: Catalogue, openlibrary: Path) -> Pairs:
    """Reviews name books only by LibraryThing work number; Open Library's editions dump says which work each number is."""
    ratings = []
    pattern = re.compile(r"^reviews\[\('(\d+)', '((?:[^'\\]|\\.)*)'\)\]")
    stars = re.compile(r"'stars': ([0-9.]+)")
    # read from the archive as fetched: the reviews are one large member of it
    with tarfile.open(root / "librarything/lthing_data.tar.gz", "r:gz") as tar:
        member = next((m for m in tar if m.name.endswith("reviews.txt")), None)
        data = tar.extractfile(member) if member else None
        if data is None:
            raise FileNotFoundError("lthing_data.tar.gz holds no reviews.txt")
        for line in io.TextIOWrapper(data, encoding="utf-8", errors="replace"):
            head, score = pattern.match(line), stars.search(line)
            if head and score and float(score[1]) >= 4:
                ratings.append((head[1], head[2]))
    wanted = {work for work, _ in ratings}
    mapping = root / "librarything/openlibrary-works.json"
    if not mapping.exists():
        ids = re.compile(r'"librarything": \["(\d+)"')
        work_of = re.compile(r'"works": \[\{"key": "(/works/OL\d+W)"')
        out: dict[str, str] = {}
        for line in _lines(openlibrary / "dumps/editions.txt.gz"):
            if '"librarything"' not in line:
                continue
            number, work = ids.search(line), work_of.search(line)
            if number and work and number[1] in wanted:
                out.setdefault(number[1], work[1])
        part = mapping.with_suffix(".part")
        part.write_text(json.dumps(out))
        part.replace(mapping)
    db = sqlite3.connect(f"file:{openlibrary / 'identify.sqlite'}?mode=ro", uri=True)
    found = {}
    for number, key in json.loads(mapping.read_text()).items():
        row = db.execute("select title from works where key = ?", (key,)).fetchone()
        if not row:
            continue
        for (author,) in db.execute(
            "select a.name from work_authors w join authors a on a.key = w.author where w.work = ?", (key,)
        ):
            book = cat.match(row[0], author)
            if book is not None:
                found[number] = book
                break
    readers: dict[str, int] = {}
    users, books = [], []
    for work, user in ratings:
        if work in found:
            users.append(readers.setdefault(user, len(readers)))
            books.append(found[work])
    return _pairs(users, books)


SOURCES = {"goodreads": goodreads, "amazon": amazon, "goodbooks": goodbooks, "bookcrossing": bookcrossing}
