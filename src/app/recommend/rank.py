"""Suggestions from marks, read from recs.sqlite alone.

Each marked book or author adds to the books near it: by what readers liked together, by Audible's "listeners also chose", by what the
descriptions say, and through authors readers like together. Each route's numbers are scaled to that seed's strongest, so a bestseller
with thousands of readers does not outvote a quiet favourite. Audible's rating then nudges the total. Exploring leaves out every author
already known (marked, or on the shelf): the aim there is what you would not have found yourself."""

from __future__ import annotations

import html
import json
import re
import sqlite3
import zlib
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.identify.textkeys import fold, title_key, title_main

# how much each mark says, as a seed; not_interested mostly hides the book, and counts a little against its like
MARK_WEIGHT = {
    "favourite": 1.5,
    "like": 1.0,
    "want": 0.4,
    "read": 0.3,
    "okay": 0.2,
    "dislike": -1.0,
    "not_interested": -0.15,
    "potential": 0.0,
}
ROUTE_WEIGHT = {"also": 1.0, "audible": 0.8, "alike": 0.4}
# "readers of that author like this one" names the famous neighbours: most of what has been read, little of what is new
AUTHOR_WEIGHT = dict(obvious=0.6, explore=0.15)
ALIKE_FLOOR = 0.55  # cosine below this is what any two English blurbs share
PRIOR_RATING, PRIOR_COUNT = 4.3, 50
# The two screens rank the same evidence differently: "obvious" is what has probably been read (known authors, the widely read first),
# "explore" is what would not be found alone (new authors, popularity held against a book, no theme taking the page over).
STYLE_POPULARITY = dict(obvious=0.25, explore=-0.2)
PER_AUTHOR = dict(obvious=3, explore=1)
THEME_CAP = 6


@dataclass(frozen=True)
class Mark:
    subject: str
    title_key: str
    author_key: str
    mark: str


Key = tuple[str, str]


def connect(path: str) -> sqlite3.Connection:
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False)
    db.row_factory = sqlite3.Row
    return db


def book_id(db: sqlite3.Connection, key: Key) -> int | None:
    row = db.execute("select id from book where title_key = ? and author_key = ?", key).fetchone()
    return row[0] if row else None


def find(db: sqlite3.Connection, title: str, author_key: str) -> int | None:
    """The indexed book for a title as a library names it: the same full title, or, when this one has no subtitle, that
    author's most read book with it before a subtitle. A title with a subtitle of its own is never taken for another's."""
    full = title_key(title)
    found = book_id(db, (full, author_key))
    if found is not None or full != title_main(title):
        return found
    sql = "select id, title from book where author_key = ? order by likers + ratings desc"
    return next((r[0] for r in db.execute(sql, (author_key,)) if title_main(r[1]) == full), None)


def card(db: sqlite3.Connection, i: int) -> dict[str, Any]:
    r = db.execute(
        "select b.*, t.name theme_name from book b left join theme t on t.id = b.theme where b.id = ?", (i,)
    ).fetchone()
    return dict(
        id=r["id"], asin=r["asin"], region=r["region"], title=r["title"], title_key=r["title_key"],
        author_key=r["author_key"], authors=json.loads(r["authors"]), series=r["series"], series_pos=r["series_pos"],
        rating=r["rating"], ratings=r["ratings"], theme=r["theme_name"] or "",
    )  # fmt: skip


def _scaled(rows: Sequence[tuple[Any, float]], floor: float = 0.0) -> list[tuple[Any, float]]:
    top = max((s for _, s in rows), default=0.0)
    return [(k, max(s - floor, 0.0) / (top - floor)) for k, s in rows] if top > floor else []


def quality(rating: float, ratings: int) -> float:
    """A factor around 1: the average rating, pulled to the usual 4.3 until enough people have rated."""
    q = (rating * ratings + PRIOR_RATING * PRIOR_COUNT) / (ratings + PRIOR_COUNT) if rating else PRIOR_RATING
    return min(max(1 + (q - PRIOR_RATING) * 0.8, 0.5), 1.3)


def _accumulate_scores(
    db: sqlite3.Connection,
    marks: Sequence[Mark],
    sims: Mapping[int, Sequence[int]],
    style: str,
) -> tuple[dict[int, float], dict[int, dict[tuple[str, str], float]], set[Key]]:
    score: dict[int, float] = defaultdict(float)
    why: dict[int, dict[tuple[str, str], float]] = defaultdict(lambda: defaultdict(float))
    author_score: dict[str, float] = defaultdict(float)
    author_why: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    marked: set[Key] = set()

    def add(i: int, amount: float, seed: str, route: str) -> None:
        score[i] += amount
        if amount > 0:
            why[i][(seed, route)] += amount

    def authors_like(author_key: str, weight: float, seed: str) -> None:
        rows = [
            (r[0], r[1]) for r in db.execute("select other, score from author_also where author = ?", (author_key,))
        ]
        for other, s in _scaled(rows):
            author_score[other] += weight * s
            if weight > 0:
                author_why[other][seed] += weight * s

    for m in marks:
        weight = MARK_WEIGHT.get(m.mark, 0.0)
        if m.subject == "author":
            row = db.execute("select name from author where key = ?", (m.author_key,)).fetchone()
            authors_like(m.author_key, weight, row[0] if row else m.author_key)
            continue
        marked.add((m.title_key, m.author_key))
        seed = book_id(db, (m.title_key, m.author_key))
        if not weight or seed is None:
            continue
        title = db.execute("select title from book where id = ?", (seed,)).fetchone()[0]
        for table, route, floor in (("also", "also", 0.0), ("alike", "alike", ALIKE_FLOOR)):
            rows = [(r[0], r[1]) for r in db.execute(f"select other, score from {table} where book = ?", (seed,))]
            for other, s in _scaled(rows, floor):
                add(other, weight * ROUTE_WEIGHT[route] * s, title, route)
        listed = sims.get(seed, ())
        for n, other in enumerate(listed):
            add(other, weight * ROUTE_WEIGHT["audible"] * (1 - n / len(listed)), title, "audible")
        authors_like(m.author_key, weight * 0.5, title)

    for author, s in sorted(author_score.items(), key=lambda x: -x[1])[:150]:
        if s <= 0:
            continue
        rows = db.execute(
            "select id from book where author_key = ? order by likers desc, ratings desc limit 3", (author,)
        )
        best = max(author_why[author], key=author_why[author].__getitem__, default="")
        for n, row in enumerate(rows):
            add(row[0], AUTHOR_WEIGHT[style] * s / (1 + n), best, "author")

    return score, why, marked


def score_for_books(
    db: sqlite3.Connection,
    marks: Sequence[Mark],
    sims: Mapping[int, Sequence[int]],
    book_ids: Iterable[int],
) -> dict[int, float]:
    """Personalized recommendation score for specific indexed books (used to sort the Library)."""
    target_ids = list(dict.fromkeys(book_ids))
    if not target_ids or not marks:
        return {}
    score, _, _ = _accumulate_scores(db, marks, sims, "obvious")
    # Author affinity boosts other books by the same author without letting a book self-boost via its own mark.
    own_author: dict[str, float] = defaultdict(float)
    seed_author_contrib: dict[int, float] = defaultdict(float)
    rejected_ids: set[int] = set()
    for m in marks:
        if m.subject == "book" and m.mark in ("dislike", "not_interested"):
            seed = book_id(db, (m.title_key, m.author_key))
            if seed is not None:
                rejected_ids.add(seed)
            continue
        weight = MARK_WEIGHT.get(m.mark, 0.0)
        if weight <= 0:
            continue
        if m.subject == "author":
            own_author[m.author_key] += weight
        elif m.mark not in ("want", "not_interested"):
            contrib = weight * 0.5
            own_author[m.author_key] += contrib
            seed = book_id(db, (m.title_key, m.author_key))
            if seed is not None:
                seed_author_contrib[seed] += contrib
    out: dict[int, float] = {}
    for start in range(0, len(target_ids), 500):
        chunk = target_ids[start : start + 500]
        placeholders = ",".join("?" for _ in chunk)
        for r in db.execute(
            f"select id, author_key, rating, ratings from book where id in ({placeholders})",
            chunk,
        ):
            bid = int(r["id"])
            if bid in rejected_ids:
                continue
            author_bonus = max(own_author.get(r["author_key"], 0.0) - seed_author_contrib.get(bid, 0.0), 0.0) * 0.3
            combined = score.get(bid, 0.0) + author_bonus
            if combined > 0:
                out[bid] = round(combined * quality(r["rating"], r["ratings"]), 3)
    return out


def suggest(
    db: sqlite3.Connection,
    marks: Sequence[Mark],
    sims: Mapping[int, Sequence[int]],
    known_authors: set[str],
    owned: set[Key],
    style: str = "explore",
    limit: int = 60,
) -> list[dict[str, Any]]:
    """`sims` is Audible's list per marked book id (best first). Returns cards with `score` and `because` (the seeds behind it)."""
    score, why, marked = _accumulate_scores(db, marks, sims, style)

    ranked: list[tuple[float, int]] = []
    for i, s in score.items():
        if s > 0:
            r = db.execute("select rating, ratings, likers from book where id = ?", (i,)).fetchone()
            if r:
                popularity = (10 + r[1] + r[2]) ** STYLE_POPULARITY[style]
                ranked.append((s * quality(r[0], r[1]) * popularity, i))
    ranked.sort(reverse=True)

    out: list[dict[str, Any]] = []
    used: dict[str, int] = defaultdict(int)
    themes: dict[str, int] = defaultdict(int)
    for total, i in ranked:
        book = card(db, i)
        key = (book["title_key"], book["author_key"])
        if key in marked or key in owned or used[book["author_key"]] >= PER_AUTHOR[style]:
            continue
        if style == "explore" and (book["author_key"] in known_authors or themes[book["theme"]] >= THEME_CAP):
            continue
        used[book["author_key"]] += 1
        themes[book["theme"]] += 1
        seeds: dict[str, set[str]] = defaultdict(set)
        for (seed, route), _ in sorted(why[i].items(), key=lambda x: -x[1])[:4]:
            seeds[seed].add(route)
        book["score"] = round(total, 3)
        book["because"] = [dict(seed=k, routes=sorted(v)) for k, v in list(seeds.items())[:2]]
        first = series_start_book(db, book)
        book["start_with"] = str(first["title"]) if first else ""
        book["start_with_book"] = first
        out.append(book)
        if len(out) >= limit:
            break
    return out


def series_start_book(db: sqlite3.Connection, book: Mapping[str, Any]) -> dict[str, Any] | None:
    """The first book of the series as a full card, when the suggestion is a later one."""
    if not book["series"] or str(book["series_pos"]) in ("", "1"):
        return None
    row = db.execute(
        "select id from book where author_key = ? and series = ? and series_pos = '1' "
        "order by likers + ratings desc limit 1",
        (book["author_key"], book["series"]),
    ).fetchone()
    return card(db, row[0]) if row else None


def series_start(db: sqlite3.Connection, book: Mapping[str, Any]) -> str:
    """The first book of the series, when the suggestion is a later one."""
    first = series_start_book(db, book)
    return str(first["title"]) if first else ""


def by_author(db: sqlite3.Connection, author_key: str, limit: int = 200) -> list[dict[str, Any]]:
    """An author's books for ticking off: each series together and in order, series and single books ranked by how widely read."""
    rows = db.execute(
        "select id, series, series_pos, likers + ratings weight from book where author_key = ? order by weight desc limit ?",
        (author_key, limit),
    ).fetchall()
    top: dict[str, int] = {}
    for r in rows:
        if r["series"]:
            top[r["series"]] = max(top.get(r["series"], 0), r["weight"])

    def order(r: sqlite3.Row) -> tuple[int, str, float]:
        try:
            pos = float(str(r["series_pos"]).split("-")[0])
        except ValueError:
            pos = float("inf")
        return -top.get(r["series"], r["weight"]), r["series"] or "", pos

    return [card(db, r["id"]) for r in sorted(rows, key=order)]


def _clean_html(text: str | None) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub("<[^>]+>", " ", text or ""))).strip()


def audible_detail(db: sqlite3.Connection, asin: str, region: str = "") -> dict[str, Any] | None:
    """Cover URL, synopsis, narrators, runtime, release date, and publisher from `audible.sqlite` for one ASIN."""
    if not asin:
        return None
    row = None
    if region:
        row = db.execute("select * from product where asin = ? and region = ?", (asin, region)).fetchone()
    if row is None:
        row = db.execute("select * from product where asin = ? order by region = 'uk' desc limit 1", (asin,)).fetchone()
    if row is None:
        return None
    cols = set(row.keys())
    raw_val = row["raw"] if "raw" in cols else None
    raw: dict[str, Any] = {}
    if raw_val:
        raw = json.loads(zlib.decompress(raw_val) if isinstance(raw_val, bytes) else raw_val)
    imgs = raw.get("product_images") or {}
    cover_url = ""
    if isinstance(imgs, dict) and imgs:
        if imgs.get("500"):
            cover_url = str(imgs["500"])
        else:
            numeric = [(int(k), str(v)) for k, v in imgs.items() if str(k).isdigit() and v]
            cover_url = max(numeric)[1] if numeric else next((str(v) for v in imgs.values() if v), "")
    synopsis = _clean_html(raw.get("publisher_summary") or raw.get("merchandising_summary") or "")
    narrators = [
        str(n["name"]) if isinstance(n, dict) else str(n)
        for n in (raw.get("narrators") or [])
        if (isinstance(n, dict) and n.get("name")) or (isinstance(n, str) and n)
    ]
    rt = raw.get("runtime_length_min") or (row["runtime_min"] if "runtime_min" in cols else None)
    row_sub = row["subtitle"] if "subtitle" in cols else ""
    row_rel = row["release_date"] if "release_date" in cols else ""
    row_pub = row["publisher"] if "publisher" in cols else ""
    row_reg = row["region"] if "region" in cols else ""
    return dict(
        cover_url=cover_url,
        synopsis=synopsis,
        subtitle=str(raw.get("subtitle") or row_sub or ""),
        narrators=narrators,
        runtime_minutes=int(rt) if rt else None,
        release_date=str(raw.get("release_date") or row_rel or ""),
        publisher=str(raw.get("publisher_name") or row_pub or ""),
        region=str(row_reg or region or "uk"),
    )


def search(db: sqlite3.Connection, q: str, limit: int = 20) -> dict[str, list[dict[str, Any]]]:
    """Books and authors whose words start with every word typed."""
    words = [w for w in "".join(c if c.isalnum() else " " for c in q).split() if w]
    if not words or not fold(q):
        return dict(books=[], authors=[])
    match = " ".join(f'"{w}"*' for w in words)
    ids = [r[0] for r in db.execute(
        "select s.rowid from search s join book b on b.id = s.rowid where search match ? order by b.likers + b.ratings desc limit ?",
        (match, limit),
    )]  # fmt: skip
    authors = db.execute(
        "select key, name from author where "
        + " and ".join("key like ?" for _ in fold(q))
        + " order by likers desc limit 8",
        [f"%{w}%" for w in fold(q)],
    )
    return dict(books=[card(db, i) for i in ids], authors=[dict(author_key=r[0], name=r[1]) for r in authors])
