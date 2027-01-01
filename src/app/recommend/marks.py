"""Reading and changing `listory.taste_mark`, and what the shelf (the listens in the library) holds."""

from __future__ import annotations

import os
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.identify.textkeys import people, person_key, title_key, title_main
from app.store.models import (
    Listen,
    ListenChoice,
    ListenPart,
    PartFile,
    PartFileLocation,
    Person,
    TasteMark,
    Work,
    WorkCredit,
    WorkIdentifier,
)

_READ_BY = re.compile(r"[,\-\s]+read by.*$", re.I)
_MAX_DETAIL_FILES = 200
SHELF_OWNED_KINDS: tuple[str, ...] = ("book", "play", "radio_series", "radio_show")
_ROLE_SUFFIX = re.compile(
    r"\s*[-–—]\s*(?:translator|narrator|introduction|foreword|afterword|editor|illustrator|adapter|adaptation|abridger|contributor|bbc radio)\b.*$",
    re.I,
)
_PARENS_TAIL = re.compile(r"\s*\([^)]*\)\s*$")
_NON_AUTHOR = re.compile(
    r"\b(?:translator|narrator|editor|introduction|foreword|afterword|illustrator|adapter|adaptation|abridger|full cast|various|unknown|anonymous|uncredited|album artist|bbc radio|the great courses)\b",
    re.I,
)


@dataclass(frozen=True)
class ShelfItem:
    kind: str = "book"
    own_titles: tuple[str, ...] = ()
    work_titles: tuple[str, ...] = ()
    authors: tuple[str, ...] = ()
    direct_asins: tuple[str, ...] = ()
    work_asins: tuple[str, ...] = ()
    listen_id: int = 0


def _unique(items: Iterable[str]) -> tuple[str, ...]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in items:
        text = raw.strip()
        if text and text not in seen:
            seen.add(text)
            out.append(text)
    return tuple(out)


def author_keys(raw: str) -> list[str]:
    """All normalised author keys from a credit string, stripping trailing role suffixes."""
    cleaned = _ROLE_SUFFIX.sub("", _READ_BY.sub("", raw or "")).strip()
    if not cleaned:
        return []
    out: list[str] = []
    for p in people(cleaned):
        key = person_key(p)
        if key and key not in out:
            out.append(key)
    return out


def title_variants(raw: str) -> list[str]:
    """A title as stored, plus with a trailing parenthetical tag stripped when distinct."""
    text = (raw or "").strip()
    if not text:
        return []
    out = [text]
    stripped = _PARENS_TAIL.sub("", text).strip()
    if stripped and stripped not in out:
        out.append(stripped)
    return out


def is_author_name(name: str) -> bool:
    """False for role-tagged credits (translators, editors, narrators) and placeholder/group labels."""
    return bool(name and not _NON_AUTHOR.search(name))


def active(s: Session) -> list[TasteMark]:
    return list(
        s.scalars(select(TasteMark).where(TasteMark.removed_at.is_(None)).order_by(TasteMark.created_at.desc()))
    )


def set_mark(
    s: Session,
    *,
    subject: str,
    title_key: str,
    author_key: str,
    mark: str,
    on: bool = True,
    title: str = "",
    author: str = "",
    asin: str = "",
    row_id: int | None = None,
) -> None:
    """Add or remove one mark. A favourite stands beside a verdict; a new verdict replaces the old one. A removal that
    names the row it saw (`row_id`) leaves a newer one alone."""
    if s.get_bind().dialect.name == "postgresql":  # two clicks at once on one book or author take turns
        s.execute(select(func.pg_advisory_xact_lock(func.hashtext(f"taste:{subject}:{title_key}:{author_key}"))))
    now = datetime.now(UTC).replace(tzinfo=None)
    query = select(TasteMark).where(
        TasteMark.removed_at.is_(None),
        TasteMark.subject == subject,
        TasteMark.title_key == title_key,
        TasteMark.author_key == author_key,
    )
    have = False
    for row in s.scalars(query):
        if (row.mark == "favourite") != (mark == "favourite"):
            continue
        if on and row.mark == mark:
            have = True
        elif on or (row.mark == mark and row_id in (None, row.id)):
            row.removed_at = now
    s.flush()
    if on and not have:
        s.add(
            TasteMark(
                subject=subject,
                title_key=title_key,
                author_key=author_key,
                mark=mark,
                title=title,
                author=author,
                asin=asin,
            )
        )
    s.commit()


def shelf(
    s: Session,
    *,
    kinds: tuple[str, ...] = ("book",),
    listen_ids: Iterable[int] | None = None,
) -> list[ShelfItem]:
    """Active listens with every title, author credit, direct ASIN, and accepted work ASIN kept for matching."""
    stmt = select(Listen).where(
        Listen.retired_at.is_(None),
        Listen.merged_into_id.is_(None),
    )
    if kinds:
        stmt = stmt.where(Listen.kind.in_(kinds))
    if listen_ids is not None:
        lid_list = list(listen_ids)
        if not lid_list:
            return []
        stmt = stmt.where(Listen.id.in_(lid_list))
    listens = list(s.scalars(stmt))
    if not listens:
        return []
    lids = [l.id for l in listens]

    choices: dict[int, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for lid, field, value in s.execute(
        select(ListenChoice.listen_id, ListenChoice.field, ListenChoice.value).where(
            ListenChoice.listen_id.in_(lids),
            ListenChoice.unchosen_at.is_(None),
            ListenChoice.field.in_(("title", "author", "asin")),
        )
    ):
        if value not in (None, ""):
            choices[lid][field].append(str(value))

    parts: dict[int, list[tuple[int | None, dict[str, Any]]]] = defaultdict(list)
    for lid, work_id, detail in s.execute(
        select(ListenPart.listen_id, ListenPart.work_id, ListenPart.detail).where(
            ListenPart.listen_id.in_(lids),
            ListenPart.role.in_(("candidate", "match")),
            ListenPart.state == "accepted",
            ListenPart.unlinked_at.is_(None),
        )
    ):
        parts[lid].append((work_id, detail or {}))

    work_ids = {wid for plist in parts.values() for wid, _ in plist if wid is not None}
    work_titles_by_id: dict[int, str] = {}
    work_authors_by_id: dict[int, list[str]] = defaultdict(list)
    work_asins_by_id: dict[int, list[str]] = defaultdict(list)
    if work_ids:
        for wid, wtitle in s.execute(select(Work.id, Work.title).where(Work.id.in_(work_ids))):
            if wtitle:
                work_titles_by_id[wid] = wtitle
        for wid, pname in s.execute(
            select(WorkCredit.work_id, Person.name)
            .join(Person, Person.id == WorkCredit.person_id)
            .where(WorkCredit.work_id.in_(work_ids), WorkCredit.role == "author")
            .order_by(WorkCredit.position)
        ):
            if pname:
                work_authors_by_id[wid].append(pname)
        for wid, val in s.execute(
            select(WorkIdentifier.work_id, WorkIdentifier.value).where(
                WorkIdentifier.work_id.in_(work_ids),
                WorkIdentifier.scheme == "asin",
            )
        ):
            if val:
                work_asins_by_id[wid].append(val)

    items: list[ShelfItem] = []
    for l in listens:
        ch = choices[l.id]
        own_titles = list(ch.get("title", ()))
        if l.label:
            own_titles.append(l.label)
        work_titles: list[str] = []
        # WorkCredit leads so canonical author ordering precedes raw ID3 tags like "Audio5" / "Album Artist".
        authors: list[str] = []
        direct_asins = list(ch.get("asin", ()))
        work_asins: list[str] = []
        for wid, detail in parts.get(l.id, ()):
            if wid is not None:
                if wtitle := work_titles_by_id.get(wid):
                    work_titles.append(wtitle)
                authors.extend(work_authors_by_id.get(wid, ()))
                work_asins.extend(work_asins_by_id.get(wid, ()))
            if dtitle := detail.get("title"):
                work_titles.append(str(dtitle))
            for a in detail.get("authors") or ():
                if a:
                    authors.append(str(a))
            for key in ("recording", "asin"):
                val = detail.get(key)
                if isinstance(val, str) and val:
                    direct_asins.append(val)
        authors.extend(ch.get("author", ()))
        item = ShelfItem(
            kind=l.kind,
            own_titles=_unique(own_titles),
            work_titles=_unique(work_titles),
            authors=_unique(authors),
            direct_asins=_unique(direct_asins),
            work_asins=_unique(work_asins),
            listen_id=l.id,
        )
        if item.own_titles or item.work_titles or item.direct_asins or item.work_asins:
            items.append(item)
    return items


def _pick_location(paths: list[str]) -> str:
    if not paths:
        return ""
    return next((p for p in paths if "/audio-local/" in p), paths[0])


def book_copies(
    s: Session,
    title_key_val: str,
    author_key_val: str,
    *,
    asin: str = "",
    alt_title_keys: set[str] | None = None,
) -> dict[str, Any]:
    """Local cover, enrichment synopsis, and original audio files/length for active book listens matching a book."""
    from app.enrichment import run as enrichment_run
    from app.store import config

    live_rows = list(
        s.scalars(
            select(Listen).where(
                Listen.kind == "book",
                Listen.retired_at.is_(None),
                Listen.merged_into_id.is_(None),
            )
        )
    )
    if not live_rows:
        return dict(cover_url="", synopsis="", synopsis_source="", reviews=[], copies=[], fallback_asins=[])
    by_id = {l.id: l for l in live_rows}
    live_ids = list(by_id)

    titles: dict[int, list[str]] = defaultdict(list)
    authors: dict[int, list[str]] = defaultdict(list)
    asins_by_lid: dict[int, list[str]] = defaultdict(list)
    for l in live_rows:
        if l.label:
            titles[l.id].append(l.label)

    for lid, field, value in s.execute(
        select(ListenChoice.listen_id, ListenChoice.field, ListenChoice.value).where(
            ListenChoice.listen_id.in_(live_ids),
            ListenChoice.unchosen_at.is_(None),
            ListenChoice.field.in_(("title", "author", "asin")),
        )
    ):
        if value in (None, ""):
            continue
        text = str(value)
        if field == "title":
            titles[lid].append(text)
        elif field == "author":
            authors[lid].append(text)
        elif field == "asin":
            asins_by_lid[lid].append(text)

    work_to_lids: dict[int, set[int]] = defaultdict(set)
    for lid, work_id, detail in s.execute(
        select(ListenPart.listen_id, ListenPart.work_id, ListenPart.detail).where(
            ListenPart.listen_id.in_(live_ids),
            ListenPart.role.in_(("candidate", "match")),
            ListenPart.state == "accepted",
            ListenPart.unlinked_at.is_(None),
        )
    ):
        if work_id is not None:
            work_to_lids[work_id].add(lid)
        if detail:
            if detail.get("title"):
                titles[lid].append(str(detail["title"]))
            if detail.get("authors"):
                for a in detail["authors"]:
                    if a:
                        authors[lid].append(str(a))

    if work_to_lids:
        wids = list(work_to_lids)
        for wid, wtitle in s.execute(select(Work.id, Work.title).where(Work.id.in_(wids))):
            if wtitle:
                for lid in work_to_lids[wid]:
                    titles[lid].append(wtitle)
        for wid, pname in s.execute(
            select(WorkCredit.work_id, Person.name)
            .join(Person, Person.id == WorkCredit.person_id)
            .where(WorkCredit.work_id.in_(wids), WorkCredit.role == "author")
            .order_by(WorkCredit.position)
        ):
            if pname:
                for lid in work_to_lids[wid]:
                    authors[lid].append(pname)
        for wid, val in s.execute(
            select(WorkIdentifier.work_id, WorkIdentifier.value).where(
                WorkIdentifier.work_id.in_(wids),
                WorkIdentifier.scheme == "asin",
            )
        ):
            if val:
                for lid in work_to_lids[wid]:
                    asins_by_lid[lid].append(val)

    want_titles = {k for k in ({title_key_val} | (alt_title_keys or set())) if k}
    matched_ids: list[int] = []
    for lid in live_ids:
        asin_match = bool(asin and asin in asins_by_lid.get(lid, ()))
        key_match = False
        if not asin_match and want_titles and author_key_val:
            ak_set = {k for a in authors.get(lid, ()) for k in author_keys(a)}
            if author_key_val in ak_set:
                tk_set = {
                    k
                    for t in titles.get(lid, ())
                    for tv in title_variants(t)
                    for k in (title_key(tv), title_main(tv))
                    if k
                }
                key_match = bool(want_titles & tk_set)
        if asin_match or key_match:
            matched_ids.append(lid)

    if not matched_ids:
        return dict(cover_url="", synopsis="", synopsis_source="", reviews=[], copies=[], fallback_asins=[])

    matched_ids.sort(key=lambda lid: (by_id[lid].status == "processed", lid), reverse=True)

    fallback_asins: list[str] = []
    for lid in matched_ids:
        for a in asins_by_lid.get(lid, ()):
            if a and a not in fallback_asins:
                fallback_asins.append(a)

    cover_url = ""
    cover_rows = {
        c.listen_id: c.value
        for c in s.scalars(
            select(ListenChoice).where(
                ListenChoice.listen_id.in_(matched_ids),
                ListenChoice.field == "cover",
                ListenChoice.unchosen_at.is_(None),
            )
        )
    }
    for lid in matched_ids:
        cov = config._cover(cover_rows.get(lid))
        if isinstance(cov, dict) and cov.get("thumb"):
            cover_url = str(cov["thumb"])
            break

    synopsis = ""
    synopsis_source = ""
    enr_reviews: list[dict[str, Any]] = []
    summaries = enrichment_run.summary_for_listens(s, matched_ids)
    for lid in matched_ids:
        enr = summaries.get(lid) or {}
        if not enr_reviews and enr.get("reviews"):
            enr_reviews = list(enr["reviews"])
        if not synopsis:
            if enr.get("summary"):
                synopsis = str(enr["summary"])
                synopsis_source = "Summary"
            else:
                syns = enr.get("synopses") or []
                if syns and syns[0].get("text"):
                    synopsis = str(syns[0]["text"])
                    synopsis_source = str(syns[0].get("label") or syns[0].get("source") or "")
        if synopsis and enr_reviews:
            break

    inputs_by_lid: dict[int, list[ListenPart]] = defaultdict(list)
    for p in s.scalars(
        select(ListenPart)
        .where(
            ListenPart.listen_id.in_(matched_ids),
            ListenPart.role == "input",
            ListenPart.unlinked_at.is_(None),
        )
        .order_by(ListenPart.listen_id, ListenPart.ordinal)
    ):
        inputs_by_lid[p.listen_id].append(p)

    selected_by_lid: dict[int, list[ListenPart]] = {}
    file_ids_by_lid: dict[int, list[int]] = {}
    all_file_ids: set[int] = set()
    for lid in matched_ids:
        ins = inputs_by_lid.get(lid, [])
        parts = [p for p in ins if (p.detail or {}).get("relation") == "part"]
        selected = parts if parts else ([ins[0]] if ins else [])
        selected_by_lid[lid] = selected
        seen_fids: set[int] = set()
        ordered: list[int] = []
        for p in selected:
            items: list[tuple[int, str | None]] = (
                config._group_files(s, p.filegroup_id)
                if p.filegroup_id is not None
                else ([(p.file_id, None)] if p.file_id is not None else [])
            )
            for fid, _ in items:
                if fid not in seen_fids:
                    seen_fids.add(fid)
                    ordered.append(fid)
        file_ids_by_lid[lid] = ordered
        all_file_ids.update(ordered)

    pf_by_id: dict[int, PartFile] = {}
    locs_by_fid: dict[int, list[str]] = defaultdict(list)
    if all_file_ids:
        for pf in s.scalars(select(PartFile).where(PartFile.id.in_(all_file_ids))):
            pf_by_id[pf.id] = pf
        for fid, path in s.execute(
            select(PartFileLocation.file_id, PartFileLocation.path)
            .where(PartFileLocation.file_id.in_(all_file_ids), PartFileLocation.gone_at.is_(None))
            .order_by(PartFileLocation.path)
        ):
            locs_by_fid[fid].append(path)

    copies: list[dict[str, Any]] = []
    for lid in matched_ids:
        l = by_id[lid]
        selected = selected_by_lid[lid]
        ordered = file_ids_by_lid[lid]
        pfs = [pf_by_id[fid] for fid in ordered if fid in pf_by_id]
        detail_files = sum(int((p.detail or {}).get("files") or 0) for p in selected)
        detail_minutes = sum(float((p.detail or {}).get("minutes") or 0) for p in selected)
        file_count = len(ordered) if ordered else detail_files
        duration_seconds = sum(float(pf.duration_s or 0.0) for pf in pfs)
        if duration_seconds <= 0 and detail_minutes > 0:
            duration_seconds = detail_minutes * 60.0
        total_bytes = sum(int(pf.size) for pf in pfs)
        files_out: list[dict[str, Any]] = []
        first_path = ""
        for fid in ordered[:_MAX_DETAIL_FILES]:
            pf = pf_by_id.get(fid)
            if pf is None:
                continue
            path = _pick_location(locs_by_fid.get(fid, []))
            if not first_path and path:
                first_path = path
            files_out.append(
                dict(
                    name=os.path.basename(path) if path else f"file-{fid}",
                    path=path,
                    bytes=int(pf.size),
                    duration_s=pf.duration_s,
                    codec=pf.codec or "",
                )
            )
        folder = str((selected[0].detail or {}).get("path") or "") if selected else ""
        if not folder and first_path:
            folder = os.path.dirname(first_path)
        group_id = selected[0].filegroup_id if selected else None
        copies.append(
            dict(
                listen_id=l.id,
                label=l.label,
                status=l.status,
                minutes=round(duration_seconds / 60.0),
                duration_seconds=round(duration_seconds),
                total_bytes=total_bytes,
                file_count=file_count,
                group_id=group_id,
                folder=folder,
                files=files_out,
                files_truncated=len(ordered) > _MAX_DETAIL_FILES,
            )
        )

    return dict(
        cover_url=cover_url,
        synopsis=synopsis,
        synopsis_source=synopsis_source,
        reviews=enr_reviews,
        copies=copies,
        fallback_asins=fallback_asins,
    )
