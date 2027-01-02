"""`/api/recommend`: the marks, the shelf to rate, catalogue search and the suggestions. Ranking is `rank`; the index is built offline."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import settings
from app.identify.textkeys import title_key, title_main
from app.recommend import audiblesims, marks, rank, reviews
from app.store.api import get_session
from app.store.models import EnrichmentResult, EnrichmentRun

router = APIRouter(prefix="/api/recommend")
_fetching = threading.Lock()


def folder() -> Path:
    return Path(os.fspath(settings.data_dir())) / "recommend"


def index() -> sqlite3.Connection:
    path = folder() / "recs.sqlite"
    if not path.exists():
        raise HTTPException(503, "the recommendation index has not been built: run scripts/build_recommendations.py")
    return rank.connect(str(path))


@dataclass(frozen=True)
class ShelfIndex:
    keys: set[rank.Key]
    ids: set[int]
    authors: set[str]
    groups: list[list[tuple[int, rank.Key, int]]]


def _books_by_asins(db: sqlite3.Connection, asins: tuple[str, ...]) -> list[sqlite3.Row]:
    if not asins:
        return []
    placeholders = ",".join("?" for _ in asins)
    return db.execute(
        f"select id, title, title_key, author_key, authors, likers + ratings as weight from book where asin in ({placeholders})",
        asins,
    ).fetchall()


def _book_row_by_id(db: sqlite3.Connection, book_id: int) -> sqlite3.Row | None:
    return db.execute(
        "select id, title, title_key, author_key, authors, likers + ratings as weight from book where id = ?",
        (book_id,),
    ).fetchone()


def _match_shelf_item(
    item: marks.ShelfItem,
    work_rows: Sequence[sqlite3.Row],
    direct_rows: Sequence[sqlite3.Row],
    find_row: Callable[[str, str], sqlite3.Row | None],
) -> tuple[list[sqlite3.Row], list[str], list[str], bool]:
    """Match one shelf item against `recs.sqlite` via direct ASINs, title×author pairs, and guarded work ASINs."""
    uniq_mains = {title_main(r["title"]) for r in work_rows}
    uniq_keys = {r["title_key"] for r in work_rows}
    # Broad Open Library umbrella works (e.g. "Rumpole") carry many unrelated books' ASINs.
    is_umbrella = len(uniq_mains) > 1 or len(uniq_keys) > 2

    titles_source = item.own_titles if (is_umbrella and item.own_titles) else (item.own_titles + item.work_titles)
    all_titles = list(dict.fromkeys(tv for t in titles_source for tv in marks.title_variants(t)))
    own_exact_keys = {title_key(tv) for t in item.own_titles for tv in marks.title_variants(t) if title_key(tv)}
    author_keys = list(dict.fromkeys(ak for a in item.authors for ak in marks.author_keys(a)))

    # Union all three matchers so separate UK/US editions of one listen are all matched.
    matched_rows: list[sqlite3.Row] = []
    seen_ids: set[int] = set()

    def add_row(row: sqlite3.Row) -> None:
        if row["id"] not in seen_ids:
            seen_ids.add(row["id"])
            matched_rows.append(row)

    for row in direct_rows:
        add_row(row)
    for t in all_titles:
        for ak in author_keys:
            row = find_row(t, ak)
            if row is not None:
                add_row(row)
    for row in work_rows:
        if not is_umbrella or row["title_key"] in own_exact_keys:
            add_row(row)
    return matched_rows, all_titles, author_keys, is_umbrella


def on_shelf(s: Session, db: sqlite3.Connection, *, kinds: tuple[str, ...] = ("book",)) -> ShelfIndex:
    """The library's listens matched against `recs.sqlite` by direct ASIN, every title×author pair, and guarded work ASINs."""
    keys: set[rank.Key] = set()
    ids: set[int] = set()
    authors: set[str] = set()
    groups: list[list[tuple[int, rank.Key, int]]] = []

    def find_row(title: str, ak: str) -> sqlite3.Row | None:
        found = rank.find(db, title, ak)
        return _book_row_by_id(db, found) if found is not None else None

    for item in marks.shelf(s, kinds=kinds):
        matched_rows, all_titles, author_keys, _ = _match_shelf_item(
            item,
            _books_by_asins(db, item.work_asins),
            _books_by_asins(db, item.direct_asins),
            find_row,
        )
        if matched_rows:
            group: list[tuple[int, rank.Key, int]] = []
            for row in matched_rows:
                row_key = (row["title_key"], row["author_key"])
                ids.add(row["id"])
                keys.add(row_key)
                group.append((row["id"], row_key, int(row["weight"] or 0)))
                for t in all_titles:
                    for tk in (title_key(t), title_main(t)):
                        if tk:
                            keys.add((tk, row["author_key"]))
                if item.kind == "book":
                    for name in json.loads(row["authors"] or "[]"):
                        if marks.is_author_name(name):
                            for ak in marks.author_keys(name):
                                authors.add(ak)
                    if marks.is_author_name(row["author_key"]):
                        authors.add(row["author_key"])
            groups.append(group)
        elif all_titles and author_keys:
            primary_t, primary_ak = all_titles[0], author_keys[0]
            for tk in (title_key(primary_t), title_main(primary_t)):
                if tk:
                    keys.add((tk, primary_ak))
            if item.kind == "book" and marks.is_author_name(primary_ak):
                authors.add(primary_ak)
    return ShelfIndex(keys=keys, ids=ids, authors=authors, groups=groups)


def _load_sims(db: sqlite3.Connection, mine: list[rank.Mark]) -> dict[int, list[int]]:
    needed: dict[tuple[str, str], list[tuple[int, str]]] = defaultdict(list)
    for m in mine:
        if m.subject == "book":
            row = db.execute(
                "select id, asin, region from book where title_key = ? and author_key = ?", (m.title_key, m.author_key)
            ).fetchone()
            if row:
                needed[(row[1], row[2])].append((int(row[0]), m.author_key))
    if not needed:
        return {}
    stored = sims_store().stored_many(needed)
    sims: dict[int, list[int]] = {}
    for pair, items in stored.items():
        for bid, author_key in needed[pair]:
            sims[bid] = audiblesims.resolve(db, items, author_key)
    return sims


_score_cache: tuple[tuple[Any, ...], dict[int, float]] | None = None


@dataclass(frozen=True)
class ListenTaste:
    marks: tuple[str, ...] = ()
    author_favourite: bool = False
    rec_score: float | None = None
    popularity: int = 0


def _enrichment_popularity(s: Session, listen_ids: list[int]) -> dict[int, int]:
    if not listen_ids:
        return {}
    newest = (
        select(func.max(EnrichmentRun.id))
        .where(EnrichmentRun.listen_id.in_(listen_ids), EnrichmentRun.finished_at.is_not(None))
        .group_by(EnrichmentRun.listen_id)
    )
    rows = s.execute(
        select(EnrichmentRun.listen_id, func.max(EnrichmentResult.ratings_count))
        .join(EnrichmentResult, EnrichmentResult.run_id == EnrichmentRun.id)
        .where(EnrichmentRun.id.in_(newest), EnrichmentResult.ratings_count.is_not(None))
        .group_by(EnrichmentRun.listen_id)
    ).all()
    return {int(lid): int(count) for lid, count in rows if count}


def library_taste(s: Session, listen_ids: Iterable[int], *, include_scores: bool = True) -> dict[int, ListenTaste]:
    """Marks, favourite-author flag, recommendation score, and popularity for a set of library listens."""
    lids = list(dict.fromkeys(listen_ids))
    if not lids:
        return {}
    active_rows = marks.active(s)
    book_marks_by_key: dict[rank.Key, set[str]] = defaultdict(set)
    book_marks_by_asin: dict[str, set[str]] = defaultdict(set)
    fav_authors: set[str] = set()
    for m in active_rows:
        if m.subject == "author" and m.mark == "favourite":
            fav_authors.add(m.author_key)
        elif m.subject == "book":
            book_marks_by_key[(m.title_key, m.author_key)].add(m.mark)
            if m.asin:
                book_marks_by_asin[m.asin].add(m.mark)

    items = marks.shelf(s, kinds=(), listen_ids=lids)
    matched_by_lid: dict[int, list[sqlite3.Row]] = {}
    meta_by_lid: dict[int, tuple[list[str], list[str], bool]] = {}
    scores_by_bid: dict[int, float] = {}

    if items and (folder() / "recs.sqlite").exists():
        with closing(index()) as db:
            all_asins = list({a for it in items for a in (*it.direct_asins, *it.work_asins)})
            all_aks = list({ak for it in items for a in it.authors for ak in marks.author_keys(a)})
            by_asin: dict[str, list[sqlite3.Row]] = defaultdict(list)
            by_key: dict[rank.Key, sqlite3.Row] = {}
            by_author_main: dict[tuple[str, str], sqlite3.Row] = {}
            cols = "id, asin, title, title_key, author_key, authors, likers + ratings as weight"
            for start in range(0, len(all_asins), 500):
                chunk = all_asins[start : start + 500]
                placeholders = ",".join("?" for _ in chunk)
                for row in db.execute(f"select {cols} from book where asin in ({placeholders})", chunk):
                    by_asin[row["asin"]].append(row)
            for start in range(0, len(all_aks), 500):
                chunk = all_aks[start : start + 500]
                placeholders = ",".join("?" for _ in chunk)
                for row in db.execute(
                    f"select {cols} from book where author_key in ({placeholders}) order by likers + ratings desc",
                    chunk,
                ):
                    by_key.setdefault((row["title_key"], row["author_key"]), row)
                    by_author_main.setdefault((row["author_key"], title_main(row["title"])), row)

            def find_cached(title: str, ak: str) -> sqlite3.Row | None:
                full = title_key(title)
                row = by_key.get((full, ak))
                if row is None and full == title_main(title):
                    row = by_author_main.get((ak, full))
                return row

            all_matched_ids: set[int] = set()
            for item in items:
                mrows, all_titles, aks, is_umbrella = _match_shelf_item(
                    item,
                    [r for a in item.work_asins for r in by_asin.get(a, ())],
                    [r for a in item.direct_asins for r in by_asin.get(a, ())],
                    find_cached,
                )
                meta_by_lid[item.listen_id] = (all_titles, aks, is_umbrella)
                matched_by_lid[item.listen_id] = mrows
                all_matched_ids.update(int(row["id"]) for row in mrows)

            if include_scores and active_rows and all_matched_ids:
                global _score_cache
                recs_path = folder() / "recs.sqlite"
                sims_path = sims_store().path
                cache_key = (
                    str(recs_path),
                    recs_path.stat().st_mtime_ns,
                    sims_path.stat().st_mtime_ns if sims_path.exists() else 0,
                    tuple((m.subject, m.title_key, m.author_key, m.mark) for m in active_rows),
                    frozenset(all_matched_ids),
                )
                if _score_cache is not None and _score_cache[0] == cache_key:
                    scores_by_bid = _score_cache[1]
                else:
                    mine = [rank.Mark(m.subject, m.title_key, m.author_key, m.mark) for m in active_rows]
                    scores_by_bid = rank.score_for_books(db, mine, _load_sims(db, mine), all_matched_ids)
                    _score_cache = (cache_key, scores_by_bid)
    else:
        for item in items:
            all_titles = list(
                dict.fromkeys(tv for t in (item.own_titles + item.work_titles) for tv in marks.title_variants(t))
            )
            aks = list(dict.fromkeys(ak for a in item.authors for ak in marks.author_keys(a)))
            meta_by_lid[item.listen_id] = (all_titles, aks, False)

    item_by_lid = {it.listen_id: it for it in items}
    raw_out: dict[int, tuple[tuple[str, ...], bool, float | None, int]] = {}
    need_enr: list[int] = []
    for lid in lids:
        item = item_by_lid.get(lid)
        if item is None:
            raw_out[lid] = ((), False, None, 0)
            need_enr.append(lid)
            continue
        all_titles, aks, is_umbrella = meta_by_lid[lid]
        mrows = matched_by_lid.get(lid, ())
        found_marks: set[str] = set()
        author_fav = any(ak in fav_authors for ak in aks)
        for row in mrows:
            found_marks |= book_marks_by_key.get((row["title_key"], row["author_key"]), set())
            if row["author_key"] in fav_authors:
                author_fav = True
            for name in json.loads(row["authors"] or "[]"):
                if marks.is_author_name(name) and any(ak in fav_authors for ak in marks.author_keys(name)):
                    author_fav = True
        for t in all_titles:
            tk = title_key(t)
            if tk:
                for ak in aks:
                    found_marks |= book_marks_by_key.get((tk, ak), set())
        for a in item.direct_asins:
            found_marks |= book_marks_by_asin.get(a, set())
        if not is_umbrella:
            for a in item.work_asins:
                found_marks |= book_marks_by_asin.get(a, set())
        popularity = max((int(row["weight"] or 0) for row in mrows), default=0)
        rec_score = max(
            (scores_by_bid[int(row["id"])] for row in mrows if int(row["id"]) in scores_by_bid), default=None
        )
        if popularity == 0:
            need_enr.append(lid)
        raw_out[lid] = (tuple(sorted(found_marks)), author_fav, rec_score, popularity)

    enr_pop = _enrichment_popularity(s, need_enr)
    return {
        lid: ListenTaste(
            marks=ms,
            author_favourite=af,
            rec_score=rs,
            popularity=pop or enr_pop.get(lid, 0),
        )
        for lid, (ms, af, rs, pop) in raw_out.items()
    }


def audible_db() -> sqlite3.Connection | None:
    path = Path(os.fspath(settings.data_dir())) / "audible" / "audible.sqlite"
    if not path.exists():
        return None
    return rank.connect(str(path))


def sims_store() -> audiblesims.Sims:
    return audiblesims.Sims(folder() / "sims.sqlite")


def reviews_store() -> reviews.Reviews:
    return reviews.Reviews(folder() / "reviews.sqlite")


class MarkIn(BaseModel):
    subject: Literal["book", "author"]
    title_key: str = ""
    author_key: str
    mark: Literal["favourite", "read", "like", "okay", "dislike", "not_interested", "want", "potential"]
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
    shelf = on_shelf(s, db, kinds=marks.SHELF_OWNED_KINDS)
    sims = _load_sims(db, mine)
    known = {m.author_key for m in mine} | shelf.authors
    books = rank.suggest(db, mine, sims, known, shelf.keys, style, min(max(limit, 1), 200))
    db.close()
    seeds = sum(1 for m in mine if m.mark in ("favourite", "like", "want"))
    return dict(books=books, seeds=seeds)


@router.get("/shelf")
def shelf_to_rate(limit: int = 40, s: Session = Depends(get_session)) -> dict:
    """Books in the library with no mark yet, the widely read first: the quickest way to say what you like."""
    db = index()
    marked = {(m.title_key, m.author_key) for m in marks.active(s) if m.subject == "book"}
    shelf = on_shelf(s, db)
    ids: dict[int, int] = {}
    for group in shelf.groups:
        if any(key in marked for _, key, _ in group):
            continue
        best_id, _, best_weight = max(group, key=lambda x: x[2])
        ids[best_id] = max(ids.get(best_id, -1), best_weight)
    waiting = sorted(ids, key=lambda i: -ids[i])
    out = [rank.card(db, i) for i in waiting[: min(max(limit, 1), 200)]]
    db.close()
    return dict(books=out, total=len(waiting))


def _resolve_card(
    db: sqlite3.Connection, title_key: str, author_key: str, title: str = "", asin: str = ""
) -> tuple[dict, int] | None:
    """Look up a book in `recs.sqlite` by `(title_key, author_key)`, then `title`, then `asin`. Returns `(card, sort_weight)`."""
    found = rank.book_id(db, (title_key, author_key))
    if found is None and title and author_key:
        found = rank.find(db, title, author_key)
    if found is None and asin:
        row = db.execute("select id from book where asin = ?", (asin,)).fetchone()
        found = row[0] if row else None
    if found is None:
        return None
    row = db.execute("select likers + ratings from book where id = ?", (found,)).fetchone()
    return rank.card(db, found), int(row[0] or 0) if row else 0


def _marked_books(s: Session, mark_name: str) -> list[dict]:
    """Books with the given active mark, enriched from `recs.sqlite` where available, widely read first then by title."""
    rows = [m for m in marks.active(s) if m.subject == "book" and m.mark == mark_name]
    if not rows:
        return []
    recs_path = folder() / "recs.sqlite"
    db = index() if recs_path.exists() else None
    out: list[tuple[int, str, dict]] = []
    try:
        for m in rows:
            resolved = _resolve_card(db, m.title_key, m.author_key, m.title, m.asin) if db is not None else None
            if resolved is not None:
                card, weight = resolved
                # Keep the TasteMark keys so UI toggles always hit this exact row.
                card["title_key"] = m.title_key
                card["author_key"] = m.author_key
            else:
                card = dict(
                    id=-m.id,
                    asin=m.asin,
                    region="uk",
                    title=m.title or m.title_key,
                    title_key=m.title_key,
                    author_key=m.author_key,
                    authors=[m.author] if m.author else [],
                    series="",
                    series_pos="",
                    rating=0.0,
                    ratings=0,
                    theme="",
                )
                weight = 0
            out.append((weight, str(card["title"]).lower(), card))
    finally:
        if db is not None:
            db.close()
    out.sort(key=lambda x: (-x[0], x[1]))
    return [item[2] for item in out]


@router.get("/potential")
def potential(s: Session = Depends(get_session)) -> list[dict]:
    """Books marked potential (zero weight, not listened), widely read first then by title."""
    return _marked_books(s, "potential")


@router.get("/want")
def want(s: Session = Depends(get_session)) -> list[dict]:
    """Books marked want (to get / queued to listen to), widely read first then by title."""
    return _marked_books(s, "want")


@router.get("/book")
def book_detail(
    title_key: str,
    author_key: str,
    asin: str = "",
    s: Session = Depends(get_session),
) -> dict:
    """Book details for expanding a row in Tick off: cover, synopsis, Audible metadata, and any local audio copies."""
    card: dict | None = None
    if (folder() / "recs.sqlite").exists():
        with closing(index()) as db:
            resolved = _resolve_card(db, title_key, author_key, asin=asin)
            if resolved is not None:
                card = resolved[0]
    resolved_asin = (card or {}).get("asin") or asin
    region = (card or {}).get("region") or ""
    alt_title_keys = {title_main(card["title"])} if card and card.get("title") else set()
    owned = marks.book_copies(s, title_key, author_key, asin=resolved_asin, alt_title_keys=alt_title_keys)
    if not resolved_asin and owned["fallback_asins"]:
        resolved_asin = owned["fallback_asins"][0]
    aud_detail: dict | None = None
    if resolved_asin:
        aud = audible_db()
        if aud is not None:
            with closing(aud):
                aud_detail = rank.audible_detail(aud, resolved_asin, region)
    tm_row = None
    if card is None and not owned["copies"]:
        tm_row = next(
            (
                m
                for m in marks.active(s)
                if m.subject == "book" and m.title_key == title_key and m.author_key == author_key
            ),
            None,
        )
    fallback_title = (
        (card or {}).get("title")
        or (tm_row.title if tm_row else "")
        or (owned["copies"][0]["label"] if owned["copies"] else title_key)
    )
    fallback_authors = (card or {}).get("authors") or ([tm_row.author] if tm_row and tm_row.author else [])
    cover_url = owned["cover_url"] or (aud_detail["cover_url"] if aud_detail else "")
    if aud_detail and aud_detail["synopsis"]:
        synopsis = aud_detail["synopsis"]
        synopsis_source = "Audible"
    else:
        synopsis = owned["synopsis"]
        synopsis_source = owned["synopsis_source"]
    return dict(
        title=fallback_title,
        subtitle=aud_detail["subtitle"] if aud_detail else "",
        authors=fallback_authors,
        narrators=aud_detail["narrators"] if aud_detail else [],
        series=(card or {}).get("series") or "",
        series_pos=(card or {}).get("series_pos") or "",
        release_date=aud_detail["release_date"] if aud_detail else "",
        publisher=aud_detail["publisher"] if aud_detail else "",
        runtime_minutes=aud_detail["runtime_minutes"] if aud_detail else None,
        rating=(card or {}).get("rating") or 0.0,
        ratings=(card or {}).get("ratings") or 0,
        theme=(card or {}).get("theme") or "",
        asin=resolved_asin,
        region=(aud_detail or {}).get("region") or region or "uk",
        cover_url=cover_url,
        synopsis=synopsis,
        synopsis_source=synopsis_source,
        copies=owned["copies"],
    )


@router.get("/book/reviews")
def book_reviews(
    title_key: str,
    author_key: str,
    asin: str = "",
    s: Session = Depends(get_session),
) -> dict:
    """Community reviews (Hardcover and Audible) for a book, cached on disk in `reviews.sqlite`."""
    store = reviews_store()
    cached = store.stored(title_key, author_key)
    if cached is not None:
        return dict(reviews=cached)
    card: dict | None = None
    if (folder() / "recs.sqlite").exists():
        with closing(index()) as db:
            resolved = _resolve_card(db, title_key, author_key, asin=asin)
            if resolved is not None:
                card = resolved[0]
    resolved_asin = (card or {}).get("asin") or asin
    region = (card or {}).get("region") or ""
    alt_title_keys = {title_main(card["title"])} if card and card.get("title") else set()
    owned = marks.book_copies(s, title_key, author_key, asin=resolved_asin, alt_title_keys=alt_title_keys)
    if owned["reviews"]:
        return dict(reviews=owned["reviews"][: reviews.MAX_REVIEWS])
    if not resolved_asin and owned["fallback_asins"]:
        resolved_asin = owned["fallback_asins"][0]
    title = (card or {}).get("title") or (owned["copies"][0]["label"] if owned["copies"] else title_key)
    author = ((card or {}).get("authors") or [""])[0]
    return dict(
        reviews=store.fetch(title_key, author_key, title=title, author=author, asin=resolved_asin, region=region)
    )


@router.get("/to-get")
def to_get(s: Session = Depends(get_session)) -> list[dict]:
    """The books marked to get that the library does not hold yet, the latest first."""
    with closing(index()) as db:
        owned = on_shelf(s, db, kinds=marks.SHELF_OWNED_KINDS).keys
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
        shelf = on_shelf(s, db, kinds=marks.SHELF_OWNED_KINDS)
        wanted = _known_authors(rows)
        disliked = {m.author_key for m in rows if m.mark == "dislike"}
        for author in sorted(shelf.authors):
            if author not in disliked:
                wanted.setdefault(author, "")
        judged = {(m.title_key, m.author_key) for m in rows if m.subject == "book" and m.mark != "want"}
        return _by_known_authors(db, wanted, shelf.keys | judged, per_author)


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
        have = {(m.title_key, m.author_key) for m in rows if m.subject == "book"} | on_shelf(
            s, db, kinds=marks.SHELF_OWNED_KINDS
        ).keys
        return _by_known_authors(db, _known_authors(rows), have, per_author)


@router.get("/search")
def search(q: str = "") -> dict:
    db = index()
    found = rank.search(db, q)
    db.close()
    return found
