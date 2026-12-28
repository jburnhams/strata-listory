"""Offline build of data/recommend/recs.sqlite, the only file the server reads: every candidate book, its neighbours by what readers
liked together and by what its description says, the same for authors, and a theme for each book. `scripts/build_recommendations.py`.

Neighbours never share an author: the point is to find books a reader would not have found by following the writers they know.

A full build takes some hours, so it can be stopped and run again: what each set liked is kept in data/recommend/work/, the index is
committed a block at a time in recs.building, and each step carries on from where it stopped. Delete both to start afresh."""

from __future__ import annotations

import hashlib
import html
import json
import re
import sqlite3
import sys
import zlib
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import numpy as np
from scipy import sparse

from app.recommend import sources
from app.recommend.catalogue import Catalogue, load, ro

MIN_LIKERS = 15  # readers who liked a book before it can have "also liked" neighbours
MIN_RATINGS = 10  # Audible ratings before a book nobody in the sets liked is still suggested from its description
KEEP = 100  # neighbours kept per book and author
SHRINK = 10.0  # co-likes at which a similarity counts half: two readers in common is not evidence
THEMES = 60

SCHEMA = """
create table book (id integer primary key, asin text, region text, title text, title_key text, author_key text, authors text,
  series text, series_pos text, rating real, ratings integer, likers integer, theme integer);
create table also (book integer, other integer, score real, shared integer);
create table alike (book integer, other integer, score real);
create table author (key text primary key, name text, likers integer);
create table author_also (author text, other text, score real, shared integer);
create table theme (id integer primary key, name text);
create table meta (key text primary key, value text);
"""


def say(*a: object) -> None:
    print(*a, flush=True)


def liked_matrix(pairs: list[tuple[np.ndarray, np.ndarray]], items: int) -> sparse.csr_matrix:
    """Readers by items, 1 where liked. Each set's readers are its own; a reader with one liked book says nothing about pairs."""
    users, books, offset = [], [], 0
    for u, b in pairs:
        if len(u):
            _, dense = np.unique(u, return_inverse=True)
            users.append(dense + offset)
            books.append(b)
            offset += int(dense.max()) + 1
    if not users:
        return sparse.csr_matrix((0, items), dtype=np.float32)
    m = sparse.csr_matrix(
        (np.ones(sum(map(len, users)), dtype=np.float32), (np.concatenate(users), np.concatenate(books))),
        (offset, items),
    )
    m.sum_duplicates()
    m.data[:] = 1
    return m[np.diff(m.indptr) >= 2]


def neighbours(
    m: sparse.csr_matrix, group: np.ndarray, rows: np.ndarray, chunk: int = 2000
) -> Iterator[tuple[int, int, float, int]]:
    """For each item in `rows`, the KEEP closest others outside its group. Cosine of the reader sets, each reader weighted down by
    how much they like (someone who likes thousands of books links everything), and shrunk where few readers are shared."""
    sizes = np.diff(m.indptr)
    weight = sparse.diags((1 / np.sqrt(np.log2(2 + sizes))).astype(np.float32))
    w = (weight @ m).tocsc()
    raw = m.tocsc()
    norm = np.sqrt(np.asarray(w.multiply(w).sum(axis=0)).ravel())
    for start in range(0, len(rows), chunk):
        part = rows[start : start + chunk]
        dots = (w[:, part].T @ w).tocsr()
        shared = (raw[:, part].T @ raw).tocsr()
        dots.sort_indices()
        shared.sort_indices()  # same non-zero pattern: both are positive wherever any reader is shared
        for k, item in enumerate(part):
            a, b = dots.indptr[k], dots.indptr[k + 1]
            others, value, count = (
                dots.indices[a:b],
                dots.data[a:b],
                shared.data[shared.indptr[k] : shared.indptr[k + 1]],
            )
            keep = (count >= 3) & (group[others] != group[item])
            others, value, count = others[keep], value[keep], count[keep]
            score = value / (norm[item] * norm[others]) * count / (count + SHRINK)
            for i in np.argsort(-score)[:KEEP]:
                yield int(item), int(others[i]), round(float(score[i]), 5), int(count[i])


def clean(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub("<[^>]+>", " ", text or ""))).strip()


def describe(audible_dir: Path, cat: Catalogue, ids: list[int]) -> tuple[list[str], list[list[str]]]:
    """The text each book is embedded from, its genres, and its average rating (set on the book)."""
    raw = ro(audible_dir / "audible.sqlite")
    texts, genres = [], []
    for n, i in enumerate(ids):
        book = cat.books[i]
        row = raw.execute("select raw from product where asin = ? and region = ?", (book.asin, book.region)).fetchone()
        j: dict[str, Any] = {}
        if row and row[0]:
            j = json.loads(zlib.decompress(row[0]) if isinstance(row[0], bytes) else row[0])
        dist = (j.get("rating") or {}).get("overall_distribution") or {}
        book.rating = float(dist.get("average_rating") or 0)
        book.ratings = int(dist.get("num_ratings") or book.ratings or 0)
        g = sorted({s["name"] for ladder in j.get("category_ladders") or [] for s in ladder["ladder"]})
        genres.append(g)
        summary = clean(j.get("publisher_summary") or j.get("merchandising_summary") or "")[:1500]
        texts.append(
            f"{book.title} by {', '.join(book.authors)}. Series: {book.series}. Genres: {', '.join(g)}. {summary}"
        )
        if n % 20000 == 0:
            say(f"  described {n}/{len(ids)}")
    return texts, genres


def closest(
    v: np.ndarray, group: np.ndarray, rows: np.ndarray | None = None, chunk: int = 1000
) -> Iterator[tuple[int, int, float]]:
    """For each of `rows` of `v` (all of them by default), the KEEP nearest rows outside its group."""
    keep = min(KEEP, len(v) - 1)
    rows = np.arange(len(v)) if rows is None else rows
    for start in range(0, len(rows), chunk):
        part = rows[start : start + chunk]
        for item, row in zip(part, v[part] @ v.T, strict=True):
            row[group == group[item]] = -1
            top = np.argpartition(-row, keep - 1)[:keep]
            for j in top[np.argsort(-row[top])]:
                if row[j] <= -1:
                    break  # only its own author is left
                yield int(item), int(j), round(float(row[j]), 4)


def themes(v: np.ndarray, genres: list[list[str]], seed: int = 1) -> tuple[np.ndarray, list[str]]:
    """k-means on the centred embeddings; a theme is named by the genres most particular to it."""
    x = v - v.mean(0)
    x /= np.linalg.norm(x, axis=1, keepdims=True)
    rng = np.random.default_rng(seed)
    k = min(THEMES, len(x))
    centres = x[rng.choice(len(x), k, replace=False)]
    for _ in range(25):
        label = (x @ centres.T).argmax(1)
        centres = np.array([x[label == j].mean(0) if (label == j).any() else centres[j] for j in range(k)])
        centres /= np.linalg.norm(centres, axis=1, keepdims=True)
    everywhere = Counter(g for gs in genres for g in gs)
    names = []
    for j in range(k):
        here = Counter(g for i in np.flatnonzero(label == j) for g in genres[i])
        size = max(int((label == j).sum()), 1)
        ranked = sorted(here, key=lambda g: -(here[g] / size) * (here[g] / everywhere[g]) ** 0.5)
        names.append(", ".join(ranked[:2]) or "Other")
    return label, names


Embed = Callable[[list[str]], np.ndarray]


def digest(*parts: str | bytes) -> str:
    h = hashlib.sha256()
    for part in parts:
        h.update(part.encode() if isinstance(part, str) else part)
        h.update(b"\0")
    return h.hexdigest()[:16]


def start(tmp: Path, inputs: str) -> None:
    """Keep the unfinished index only if it was made from the same inputs: its rows and positions name books by number."""
    if not tmp.exists():
        return
    with closing(sqlite3.connect(tmp)) as db:
        try:
            row = db.execute("select value from meta where key = 'inputs'").fetchone()
        except sqlite3.DatabaseError:
            row = None
    if not row or row[0] != inputs:
        say("the inputs changed since the unfinished index was made: starting it again")
        tmp.unlink()


def read_set(
    cache: Path, name: str, read: Callable[[], tuple[np.ndarray, np.ndarray]], books: str
) -> tuple[np.ndarray, np.ndarray]:
    """One set's (reader, book) pairs, from the last run when the catalogue numbers the same books the same way (`books`)."""
    path = cache / f"likes-{name}-{books}.npz"
    if path.exists():
        kept = np.load(path)
        return kept["users"], kept["books"]
    users, liked = read()
    cache.mkdir(parents=True, exist_ok=True)
    for old in cache.glob(f"likes-{name}-*.npz"):
        old.unlink()
    part = path.with_suffix(".part.npz")
    np.savez(part, users=users, books=liked)
    part.replace(path)
    return users, liked


def in_blocks(
    db: sqlite3.Connection,
    step: str,
    rows: np.ndarray,
    block: int,
    sql: str,
    make: Callable[[np.ndarray], Iterator[Any]],
) -> None:
    """Insert what `make` yields for each block of `rows`, committing the block with the position reached, so a rerun resumes."""
    row = db.execute("select value from meta where key = ?", (step,)).fetchone()
    for start in range(int(row[0]) if row else 0, len(rows), block):
        part = rows[start : start + block]
        with db:
            db.executemany(sql, make(part))
            db.execute("insert or replace into meta values (?, ?)", (step, str(start + len(part))))
        say(f"  {step} {start + len(part)}/{len(rows)}")


def build(data: Path, out: Path, embed: Embed) -> None:
    say("catalogue")
    cat = load(data / "audible")
    say(f"  {len(cat.books)} books")
    ratings = data / "ratings"
    pairs = []
    stats: dict[str, Any] = {}
    readers = {**sources.SOURCES, "librarything": lambda r, c: sources.librarything(r, c, data / "openlibrary")}
    numbering = digest(*(f"{b.asin}\t{b.title_key}\t{b.author_key}" for b in cat.books))
    for name, read in readers.items():
        say(name)
        u, b = read_set(out.parent / "work", name, lambda: read(ratings, cat), numbering)
        pairs.append((u, b))
        stats[name] = dict(likes=int(len(u)), readers=int(len(np.unique(u))), books=int(len(np.unique(b))))
        say(f"  {stats[name]}")
    m = liked_matrix(pairs, len(cat.books))
    likers = np.asarray(m.sum(axis=0)).ravel().astype(int)
    ids = [b.id for b in cat.books if likers[b.id] >= MIN_LIKERS or b.ratings >= MIN_RATINGS]
    say(f"candidates {len(ids)}")
    texts, genres = describe(data / "audible", cat, ids)
    author_names = {}
    for b in cat.books:
        author_names.setdefault(b.author_key, b.authors[0])
    author_ids = {key: n for n, key in enumerate(author_names)}
    author_of = np.array([author_ids[b.author_key] for b in cat.books])

    tmp = out.with_suffix(".building")
    out.parent.mkdir(parents=True, exist_ok=True)
    inputs = digest(numbering, np.array(ids).tobytes(), likers.tobytes(), *texts)
    start(tmp, inputs)
    # Closed even when a step fails, or Windows will not let a later run rename the file.
    with closing(sqlite3.connect(tmp)) as db:
        db.executescript(SCHEMA.replace("create table ", "create table if not exists "))
        db.execute("insert or replace into meta values ('inputs', ?)", (inputs,))
        db.commit()
        kept = set(ids)
        say("also liked")
        rows = np.array([i for i in ids if likers[i] >= MIN_LIKERS])
        in_blocks(
            db,
            "also",
            rows,
            2000,
            "insert into also values (?,?,?,?)",
            lambda part: (r for r in neighbours(m, author_of, part) if r[1] in kept),
        )
        say("authors also liked")
        by_author = sparse.csr_matrix(
            (np.ones(len(cat.books), dtype=np.float32), (np.arange(len(cat.books)), author_of)),
            (len(cat.books), len(author_ids)),
        )
        a = (m @ by_author).tocsr()
        a.data[:] = 1
        author_likers = np.asarray(a.sum(axis=0)).ravel().astype(int)
        keys = list(author_ids)
        rows = np.flatnonzero(author_likers >= MIN_LIKERS)
        every = np.arange(len(keys))

        def authors(part: np.ndarray) -> Iterator[tuple[str, str, float, int]]:
            return ((keys[i], keys[j], score, n) for i, j, score, n in neighbours(a, every, part))

        in_blocks(db, "author_also", rows, 2000, "insert into author_also values (?,?,?,?)", authors)
        db.executemany(
            "insert or replace into author values (?,?,?)",
            ((k, author_names[k], int(author_likers[n])) for k, n in author_ids.items()),
        )
        db.commit()

        say("embedding")
        v = embed(texts).astype(np.float32)
        v /= np.linalg.norm(v, axis=1, keepdims=True)
        say("alike")
        group = author_of[np.array(ids)]

        def similar(part: np.ndarray) -> Iterator[tuple[int, int, float]]:
            return ((ids[i], ids[j], score) for i, j, score in closest(v, group, part))

        in_blocks(db, "alike", np.arange(len(ids)), 1000, "insert into alike values (?,?,?)", similar)
        label, names = themes(v, genres)
        db.execute("delete from theme")
        db.execute("delete from book")
        db.executemany("insert into theme values (?,?)", enumerate(names))
        db.executemany(
            "insert into book values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                (b.id, b.asin, b.region, b.title, b.title_key, b.author_key, json.dumps(b.authors, ensure_ascii=False), b.series, b.series_pos,
                 round(b.rating, 3), b.ratings, int(likers[b.id]), int(label[n]))
                for n, b in enumerate(cat.books[i] for i in ids)
            ),
        )  # fmt: skip
        db.execute("insert or replace into meta values ('sources', ?)", (json.dumps(stats),))
        db.executescript(
            "create index if not exists also_book on also(book); create index if not exists alike_book on alike(book); create index if not exists author_also_author on author_also(author);"
            "create index if not exists book_key on book(title_key, author_key); create index if not exists book_author on book(author_key); create index if not exists book_asin on book(asin);"
            "create virtual table if not exists search using fts5(title, authors, series, content='book', content_rowid='id', tokenize='unicode61 remove_diacritics 2');"
            "insert into search(search) values ('rebuild');"
        )
        db.commit()
    tmp.replace(out)
    say(f"wrote {out}")


if __name__ == "__main__":
    sys.exit("run scripts/build_recommendations.py")
