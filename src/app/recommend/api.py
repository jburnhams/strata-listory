"""`/api/recommend`: the marks, the shelf to rate, catalogue search and the suggestions. Ranking is `rank`; the index is built offline."""

from __future__ import annotations

import os
import sqlite3
import threading
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app import settings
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


def _marks(s: Session) -> list[dict]:
    return [
        dict(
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


def _fetch_sims(asin: str, region: str) -> None:
    with _fetching:
        try:
            sims_store().fetch(asin, region)
        except Exception as e:  # Audible being away only costs this route until the next mark
            print(f"recommend: no Audible list for {asin}: {e}", flush=True)


@router.post("/marks")
def post_mark(body: MarkIn, s: Session = Depends(get_session)) -> list[dict]:
    if not body.author_key or (body.subject == "book") != bool(body.title_key):
        raise HTTPException(400, "a book needs its title and author keys, an author only the author key")
    marks.set_mark(s, **body.model_dump())
    if body.on and body.asin and body.mark in ("favourite", "read", "like", "want"):
        db = index()
        row = db.execute("select region from book where asin = ?", (body.asin,)).fetchone()
        db.close()
        if row:
            threading.Thread(target=_fetch_sims, args=(body.asin, row[0]), daemon=True).start()
    return _marks(s)


@router.get("/suggestions")
def suggestions(
    style: Literal["explore", "obvious"] = "explore", limit: int = 60, s: Session = Depends(get_session)
) -> dict:
    db = index()
    rows = marks.active(s)
    mine = [rank.Mark(m.subject, m.title_key, m.author_key, m.mark) for m in rows]
    shelf = marks.shelf(s)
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
    known = {m.author_key for m in mine} | {key[1] for key, _, _ in shelf}
    books = rank.suggest(db, mine, sims, known, {k for k, _, _ in shelf}, style, min(max(limit, 1), 200))
    db.close()
    seeds = sum(1 for m in mine if m.mark in ("favourite", "like", "want"))
    return dict(books=books, seeds=seeds)


@router.get("/shelf")
def shelf_to_rate(limit: int = 40, s: Session = Depends(get_session)) -> dict:
    """Books in the library with no mark yet, the widely read first: the quickest way to say what you like."""
    db = index()
    marked = {(m.title_key, m.author_key) for m in marks.active(s) if m.subject == "book"}
    ids: dict[int, int] = {}
    done = set()
    for key, _, _ in marks.shelf(s):
        row = db.execute("select id, likers + ratings from book where title_key = ? and author_key = ?", key).fetchone()
        if row:
            (done.add(row[0]) if key in marked else ids.__setitem__(row[0], row[1]))
    waiting = sorted((i for i in ids if i not in done), key=lambda i: -ids[i])
    out = [rank.card(db, i) for i in waiting[: min(max(limit, 1), 200)]]
    db.close()
    return dict(books=out, total=len(waiting))


@router.get("/author")
def author_books(author_key: str) -> list[dict]:
    db = index()
    books = rank.by_author(db, author_key)
    db.close()
    return books


@router.get("/missed")
def missed(per_author: int = 8, s: Session = Depends(get_session)) -> list[dict]:
    """For each starred author, and each with a book ticked or liked: what of theirs is neither marked nor on the shelf."""
    db = index()
    rows = marks.active(s)
    have = {(m.title_key, m.author_key) for m in rows if m.subject == "book"} | {key for key, _, _ in marks.shelf(s)}
    wanted: dict[str, str] = {}
    for m in sorted(rows, key=lambda m: m.subject != "author"):  # starred authors first
        if (m.subject == "author" and m.mark == "favourite") or (
            m.subject == "book" and m.mark in ("favourite", "like", "read", "okay")
        ):
            wanted.setdefault(m.author_key, m.author)
    out = []
    for key, name in wanted.items():
        books = [b for b in rank.by_author(db, key) if (b["title_key"], b["author_key"]) not in have]
        if books:
            # the most widely read stay, shown in series order
            keep = {b["id"] for b in sorted(books, key=lambda b: -b["ratings"])[: min(max(per_author, 1), 100)]}
            out.append(dict(author_key=key, name=name, total=len(books), books=[b for b in books if b["id"] in keep]))
    db.close()
    return out


@router.get("/search")
def search(q: str = "") -> dict:
    db = index()
    found = rank.search(db, q)
    db.close()
    return found
