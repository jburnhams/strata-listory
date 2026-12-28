"""`/api/recommend`: the marks, the shelf to rate, catalogue search and the suggestions. Ranking is `rank`; the index is built offline."""

from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app import settings
from app.identify.textkeys import people, person_key
from app.recommend import audiblesims, marks, rank
from app.store.api import get_session

router = APIRouter(prefix="/api/recommend")
_fetching = threading.Lock()


def folder() -> Path:
    return Path(os.fspath(settings.data_dir())) / "recommend"


def index() -> sqlite3.Connection:
    path = folder() / "recs.sqlite"
    if not path.exists():
        raise HTTPException(503, "the recommendation index has not been built: run scripts/build_recommendations.py")
    return rank.connect(str(path))


def on_shelf(s: Session, db: sqlite3.Connection) -> tuple[set[rank.Key], set[int]]:
    """The library's books as keys (its own and the index's) and as index ids."""
    entries = marks.shelf(s)
    keys = {key for key, _, _ in entries}
    ids = set()
    for title, author in {(t, a) for _, t, a in entries}:
        found = rank.find(db, title, person_key(next(iter(people(author)), author)))
        if found is not None:
            ids.add(found)
            row = db.execute("select title_key, author_key from book where id = ?", (found,)).fetchone()
            keys.add((row[0], row[1]))
    return keys, ids


def sims_store() -> audiblesims.Sims:
    return audiblesims.Sims(folder() / "sims.sqlite")


class MarkIn(BaseModel):
    subject: Literal["book", "author"]
    title_key: str = ""
    author_key: str
    mark: Literal["favourite", "read", "like", "okay", "dislike", "not_interested", "want"]
    on: bool = True
    title: str = ""
    author: str = ""
    asin: str = ""
    id: int | None = None  # the mark being removed, as listed


def _marks(s: Session) -> list[dict]:
    return [
        dict(
            id=m.id,
            subject=m.subject,
            title_key=m.title_key,
            author_key=m.author_key,
            mark=m.mark,
            title=m.title,
            author=m.author,
            asin=m.asin,
        )
        for m in marks.active(s)
    ]


@router.get("/marks")
def get_marks(s: Session = Depends(get_session)) -> list[dict]:
    return _marks(s)


def _fetch_sims(store: audiblesims.Sims, asin: str, region: str) -> None:
    with _fetching:
        try:
            store.fetch(asin, region)
        except Exception as e:  # Audible being away only costs this route until the next mark
            print(f"recommend: no Audible list for {asin}: {e}", flush=True)


@router.post("/marks")
def post_mark(body: MarkIn, s: Session = Depends(get_session)) -> list[dict]:
    if not body.author_key or (body.subject == "book") != bool(body.title_key):
        raise HTTPException(400, "a book needs its title and author keys, an author only the author key")
    marks.set_mark(s, **body.model_dump(exclude={"id"}), row_id=body.id)
    # The Audible list is an extra: a missing index never fails a mark that is already saved. It is asked for the book
    # the index holds under these keys, whatever ASIN was sent, and kept where the data directory is now.
    positive = body.mark in ("favourite", "read", "like", "want")
    if body.on and body.subject == "book" and positive and (folder() / "recs.sqlite").exists():
        db = index()
        row = db.execute(
            "select asin, region from book where title_key = ? and author_key = ?", (body.title_key, body.author_key)
        ).fetchone()
        db.close()
        if row:
            threading.Thread(target=_fetch_sims, args=(sims_store(), row[0], row[1]), daemon=True).start()
    return _marks(s)


@router.get("/suggestions")
def suggestions(
    style: Literal["explore", "obvious"] = "explore", limit: int = 60, s: Session = Depends(get_session)
) -> dict:
    db = index()
    rows = marks.active(s)
    mine = [rank.Mark(m.subject, m.title_key, m.author_key, m.mark) for m in rows]
    owned, _ = on_shelf(s, db)
    store = sims_store()
    sims: dict[int, list[int]] = {}
    for m in mine:
        if m.subject == "book":
            row = db.execute(
                "select id, asin, region from book where title_key = ? and author_key = ?", (m.title_key, m.author_key)
            ).fetchone()
            kept = store.stored(row[1], row[2]) if row else None
            if row and kept:
                sims[row[0]] = audiblesims.resolve(db, kept, m.author_key)
    known = {m.author_key for m in mine} | {key[1] for key in owned}
    books = rank.suggest(db, mine, sims, known, owned, style, min(max(limit, 1), 200))
    db.close()
    seeds = sum(1 for m in mine if m.mark in ("favourite", "like", "want"))
    return dict(books=books, seeds=seeds)


@router.get("/shelf")
def shelf_to_rate(limit: int = 40, s: Session = Depends(get_session)) -> dict:
    """Books in the library with no mark yet, the widely read first: the quickest way to say what you like."""
    db = index()
    marked = {(m.title_key, m.author_key) for m in marks.active(s) if m.subject == "book"}
    ids: dict[int, int] = {}
    for i in on_shelf(s, db)[1]:
        row = db.execute("select title_key, author_key, likers + ratings from book where id = ?", (i,)).fetchone()
        if (row[0], row[1]) not in marked:
            ids[i] = row[2]
    waiting = sorted(ids, key=lambda i: -ids[i])
    out = [rank.card(db, i) for i in waiting[: min(max(limit, 1), 200)]]
    db.close()
    return dict(books=out, total=len(waiting))


@router.get("/to-get")
def to_get(s: Session = Depends(get_session)) -> list[dict]:
    """The books marked to get that the library does not hold yet, the latest first."""
    with closing(index()) as db:
        owned = on_shelf(s, db)[0]
        out = []
        for m in marks.active(s):
            key = (m.title_key, m.author_key)
            if m.subject == "book" and m.mark == "want" and key not in owned:
                found = rank.book_id(db, key)
                if found is not None:
                    out.append(rank.card(db, found))
        return out


def _by_known_authors(
    db: sqlite3.Connection, wanted: dict[str, str], have: set[rank.Key], per_author: int
) -> list[dict]:
    out = []
    for key, name in wanted.items():
        books = [b for b in rank.by_author(db, key) if (b["title_key"], b["author_key"]) not in have]
        if books:
            # the most widely read stay, shown in series order
            keep = {b["id"] for b in sorted(books, key=lambda b: -b["ratings"])[: min(max(per_author, 1), 100)]}
            name = name or books[0]["authors"][0]
            out.append(dict(author_key=key, name=name, total=len(books), books=[b for b in books if b["id"] in keep]))
    return out


def _known_authors(rows: list) -> dict[str, str]:
    """Each starred author, and each with a book ticked or liked, the starred first."""
    wanted: dict[str, str] = {}
    for m in sorted(rows, key=lambda m: m.subject != "author"):
        if (m.subject == "author" and m.mark == "favourite") or (
            m.subject == "book" and m.mark in ("favourite", "like", "read", "okay")
        ):
            wanted.setdefault(m.author_key, m.author)
    return wanted


@router.get("/to-get/authors")
def to_get_by_authors(per_author: int = 50, s: Session = Depends(get_session)) -> list[dict]:
    """What the authors known from marks or from the library wrote that the library does not hold. Books marked to get
    stay, so they show as on the list; ones already judged or turned down do not."""
    with closing(index()) as db:
        rows = marks.active(s)
        owned = on_shelf(s, db)[0]
        wanted = _known_authors(rows)
        disliked = {m.author_key for m in rows if m.mark == "dislike"}
        for _, author in sorted(owned):
            if author not in disliked:
                wanted.setdefault(author, "")
        judged = {(m.title_key, m.author_key) for m in rows if m.subject == "book" and m.mark != "want"}
        return _by_known_authors(db, wanted, owned | judged, per_author)


@router.get("/author")
def author_books(author_key: str) -> list[dict]:
    db = index()
    books = rank.by_author(db, author_key)
    db.close()
    return books


@router.get("/missed")
def missed(per_author: int = 8, s: Session = Depends(get_session)) -> list[dict]:
    """For each known author: what of theirs is neither marked nor on the shelf."""
    with closing(index()) as db:
        rows = marks.active(s)
        have = {(m.title_key, m.author_key) for m in rows if m.subject == "book"} | on_shelf(s, db)[0]
        return _by_known_authors(db, _known_authors(rows), have, per_author)


@router.get("/search")
def search(q: str = "") -> dict:
    db = index()
    found = rank.search(db, q)
    db.close()
    return found
