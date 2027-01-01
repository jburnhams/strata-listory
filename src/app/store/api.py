"""Read-only API over the listory schema's filegroups (the Files page). Mounted by the server only when omarchy-db is installed and the database answers; otherwise /api/filegroups says 503 and the rest of the app is unaffected."""

from __future__ import annotations

import os
from collections import defaultdict
from functools import lru_cache
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
from sqlalchemy import Float, func, select
from sqlalchemy import Text as sa_text
from sqlalchemy.orm import Session, aliased

from app.store import kinds_db
from app.store.models import (
    Listen,
    ListenChoice,
    ListenEvent,
    ListenKind,
    ListenPart,
    PartFile,
    PartFilegroup,
    PartFilegroupMember,
    PartFileLocation,
    Run,
    Work,
)

router = APIRouter(prefix="/api/filegroups")


@lru_cache(maxsize=1)
def _engine():
    from strata_python.db import connect

    return connect("listory")


def get_session():
    try:
        eng = _engine()
    except Exception as e:
        raise HTTPException(503, f"the listory database is not available ({e})")
    with Session(eng) as s:
        yield s


def _group(g: PartFilegroup) -> dict:
    return dict(
        id=g.id,
        kind=g.kind,
        label=g.label,
        path=g.path,
        file_count=g.file_count,
        total_bytes=g.total_bytes,
        group_count=g.group_count,
    )


def latest_root(s: Session) -> PartFilegroup | None:
    return s.scalars(
        select(PartFilegroup)
        .join(Run, Run.id == PartFilegroup.run_id)
        .where(PartFilegroup.kind == "root", Run.outcome == "done")
        .order_by(Run.started_at.desc(), PartFilegroup.id.desc())
    ).first()


@router.get("")
def roots(s: Session = Depends(get_session)):
    """The newest grouping's root group (or null before the first scan)."""
    g = latest_root(s)
    return dict(
        root=_group(g) if g else None,
        groupings=s.scalar(
            select(func.count()).select_from(Run).where(Run.kind == "group_folders", Run.outcome == "done")
        ),
    )


@router.get("/search")
def search(q: str, limit: int = 50, s: Session = Depends(get_session)):
    """Case-insensitive 'contains' search (every word must match) over the newest grouping: groups by name and folder path, files by path. Each file hit names the group that holds it, so the page can jump there."""
    words = q.split()
    if not words or sum(map(len, words)) < 2:
        raise HTTPException(422, "type at least two characters")
    root = latest_root(s)
    if root is None:
        return dict(groups=[], files=[], more=dict(groups=0, files=0))
    limit = max(1, min(limit, 200))
    gtext = func.concat(PartFilegroup.label, " ", func.coalesce(PartFilegroup.path, ""))
    gfilter = [
        PartFilegroup.run_id == root.run_id,
        PartFilegroup.kind != "root",
        *[gtext.icontains(w, autoescape=True) for w in words],
    ]
    groups = list(
        s.scalars(
            select(PartFilegroup)
            .where(*gfilter)
            .order_by(func.length(PartFilegroup.path), PartFilegroup.label)
            .limit(limit)
        )
    )
    gtotal = s.scalar(select(func.count()).select_from(PartFilegroup).where(*gfilter))
    ffilter = [
        PartFilegroup.run_id == root.run_id,
        PartFileLocation.gone_at.is_(None),
        *[PartFileLocation.path.icontains(w, autoescape=True) for w in words],
    ]
    base = (
        select(PartFileLocation.file_id, PartFileLocation.path, PartFilegroup.id, PartFilegroup.label)
        .select_from(PartFilegroupMember)
        .join(PartFilegroup, PartFilegroup.id == PartFilegroupMember.group_id)
        .join(PartFileLocation, PartFileLocation.file_id == PartFilegroupMember.file_id)
        .where(*ffilter, func.regexp_replace(PartFileLocation.path, "/[^/]*$", "") == PartFilegroup.path)
    )
    rows = s.execute(base.order_by(PartFileLocation.path).limit(limit)).all()
    ftotal = s.scalar(select(func.count()).select_from(base.subquery()))
    return dict(
        groups=[_group(g) for g in groups],
        files=[
            dict(id=fid, name=os.path.basename(path), path=path, group_id=gid, group_label=gl)
            for fid, path, gid, gl in rows
        ],
        more=dict(groups=max(0, gtotal - len(groups)), files=max(0, ftotal - len(rows))),
    )


@router.get("/{group_id}")
def group(group_id: int, s: Session = Depends(get_session)):
    g = s.get(PartFilegroup, group_id)
    if g is None:
        raise HTTPException(404, "no such group")
    members = list(
        s.scalars(
            select(PartFilegroupMember)
            .where(PartFilegroupMember.group_id == g.id)
            .order_by(PartFilegroupMember.ordinal)
        )
    )
    kids = {
        c.id: c
        for c in s.scalars(
            select(PartFilegroup).where(PartFilegroup.id.in_([m.child_group_id for m in members if m.child_group_id]))
        )
    }
    files = {
        f.id: f for f in s.scalars(select(PartFile).where(PartFile.id.in_([m.file_id for m in members if m.file_id])))
    }
    paths: dict[int, str] = {}
    for fid, path in s.execute(
        select(PartFileLocation.file_id, PartFileLocation.path)
        .where(PartFileLocation.file_id.in_(files), PartFileLocation.gone_at.is_(None))
        .order_by(PartFileLocation.id.desc())
    ):
        if fid not in paths or os.path.dirname(path) == g.path:
            paths[fid] = path  # the same content can live at several paths: prefer the one in this group's folder
    ancestors, cur, seen = [], g, {g.id}
    while True:
        parent = s.scalars(
            select(PartFilegroup)
            .join(PartFilegroupMember, PartFilegroupMember.group_id == PartFilegroup.id)
            .where(PartFilegroupMember.child_group_id == cur.id, PartFilegroup.run_id == g.run_id)
        ).first()
        if parent is None or parent.id in seen:
            break
        ancestors.insert(0, dict(id=parent.id, label=parent.label, kind=parent.kind))
        seen.add(parent.id)
        cur = parent
    return dict(
        group=_group(g),
        ancestors=ancestors,
        children=[dict(_group(kids[m.child_group_id]), ordinal=m.ordinal) for m in members if m.child_group_id],
        files=[
            dict(
                id=m.file_id,
                ordinal=m.ordinal,
                name=os.path.basename(paths.get(m.file_id, "")) or f"file {m.file_id}",
                path=paths.get(m.file_id),
                size=files[m.file_id].size,
                duration_s=files[m.file_id].duration_s,
                codec=files[m.file_id].codec,
                tags=_tags(files[m.file_id]),
                probe_error=files[m.file_id].probe_error,
            )
            for m in members
            if m.file_id
        ],
    )


def _tags(f: PartFile) -> dict:
    """The embedded tags (container first, then the audio stream's), lower-cased keys."""
    p = f.probe or {}
    out = {}
    for src in [*(st.get("tags") or {} for st in p.get("streams", [])), (p.get("format") or {}).get("tags") or {}]:
        out.update({k.lower(): v for k, v in src.items()})
    return out


@router.get("/files/{file_id}")
def file(file_id: int, s: Session = Depends(get_session)):
    """Everything known about one file: hash, all places it has been seen, and the complete ffprobe output."""
    f = s.get(PartFile, file_id)
    if f is None:
        raise HTTPException(404, "no such file")
    locs = s.execute(
        select(PartFileLocation.path, PartFileLocation.gone_at)
        .where(PartFileLocation.file_id == f.id)
        .order_by(PartFileLocation.id)
    ).all()
    return dict(
        id=f.id,
        sha256=f.sha256.hex(),
        size=f.size,
        duration_s=f.duration_s,
        codec=f.codec,
        channels=f.channels,
        sample_rate=f.sample_rate,
        bit_rate=f.bit_rate,
        probe=f.probe,
        probe_error=f.probe_error,
        locations=[dict(path=p, gone=g is not None) for p, g in locs],
    )


listens_router = APIRouter(prefix="/api/listens")


def _listen_row(l: Listen, p: ListenPart | None) -> dict:
    d = (p.detail or {}) if p else {}
    return dict(
        id=l.id,
        label=l.label,
        kind=l.kind,
        status=l.status,
        files=d.get("files", 0),
        bytes=d.get("bytes", 0),
        minutes=d.get("minutes", 0),
        group_id=p.filegroup_id if p else None,
        path=d.get("path"),
        reason=d.get("reason"),
    )


def _match_clause(match: str):
    """SQL condition on a listen for the match filter of the listens list (see `list_listens`)."""
    mp = aliased(
        ListenPart
    )  # not ListenPart itself: the list query already joins it, and the subquery would correlate to it
    accepted_part = select(mp.id).where(
        mp.listen_id == Listen.id, mp.role.in_(("match", "candidate")), mp.state == "accepted", mp.unlinked_at.is_(None)
    )
    confirmed = accepted_part.where(
        select(ListenEvent.id)
        .where(
            ListenEvent.listen_part_id == mp.id,
            ListenEvent.actor_kind == "user",
            ListenEvent.action == "accept",
        )
        .exists()
    ).exists()
    if match == "confirmed":
        return confirmed
    if match == "accepted":
        return accepted_part.exists() & ~confirmed
    if match == "unmatched":
        return ~accepted_part.exists()
    if match == "nocandidates":  # the model proposed nothing at all (not even a candidate waiting for a person)
        return (
            ~select(mp.id)
            .where(
                mp.listen_id == Listen.id,
                mp.role.in_(("match", "candidate")),
                mp.state != "rejected",
                mp.unlinked_at.is_(None),
            )
            .exists()
        )
    return accepted_part.exists()  # matched: accepted by the model or confirmed by a person


@listens_router.get("")
def list_listens(
    q: str = "",
    kind: str = "",
    status: str = "",
    match: str = "",
    limit: int = 100,
    offset: int = 0,
    s: Session = Depends(get_session),
):
    """Listens (ordered by label), filtered by words in the label or folder path, kind, status and match: `matched` (the model accepted a work or a person confirmed one), `confirmed` (a person did), `accepted` (the model did, no person yet), `unmatched` (no work accepted yet), `nocandidates` (no work proposed at all); empty = no filter."""
    limit = max(1, min(limit, 500))
    stmt = (
        select(Listen, ListenPart)
        .outerjoin(
            ListenPart,
            (ListenPart.listen_id == Listen.id)
            & (ListenPart.role == "input")
            & (ListenPart.ordinal == 1)
            & ListenPart.unlinked_at.is_(None),
        )
        .where(Listen.merged_into_id.is_(None))
    )
    if kind and kind not in ("review", "not-book"):
        stmt = stmt.where(Listen.kind == kind)
    if status:
        stmt = stmt.where(Listen.status == status)
    if match:
        stmt = stmt.where(_match_clause(match))
    if kind == "review":
        stmt = stmt.where(
            select(ListenKind.listen_id).where(ListenKind.listen_id == Listen.id, ListenKind.band == "review").exists()
        )
    elif kind == "not-book":
        stmt = stmt.where(Listen.kind != "book")
    for w in q.split():  # a word may be in the title, the folder path or any chosen value (author, narrator, year...)
        chosen = (
            select(ListenChoice.id)
            .where(
                ListenChoice.listen_id == Listen.id,
                ListenChoice.unchosen_at.is_(None),
                func.cast(ListenChoice.value, sa_text).icontains(w, autoescape=True),
            )
            .exists()
        )
        stmt = stmt.where(
            func.concat(Listen.label, " ", func.coalesce(ListenPart.detail["path"].astext, "")).icontains(
                w, autoescape=True
            )
            | chosen
        )
    total = s.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = s.execute(stmt.order_by(func.lower(Listen.label), Listen.id).limit(limit).offset(offset)).all()
    kinds = dict(
        s.execute(select(Listen.kind, func.count()).where(Listen.merged_into_id.is_(None)).group_by(Listen.kind)).all()
    )
    is_part = (
        ListenPart.detail["relation"].astext == "part"
    )  # numbered parts run one after the other; every other input is an alternative copy
    part_min = ListenPart.detail["minutes"].astext.cast(Float)
    part_files = ListenPart.detail["files"].astext.cast(Float)
    count_rows = s.execute(
        select(
            ListenPart.listen_id,
            func.count(),
            func.count().filter(is_part),
            func.coalesce(func.sum(part_min).filter(is_part), 0),
            func.coalesce(func.sum(part_files).filter(is_part), 0),
        )
        .where(
            ListenPart.listen_id.in_([l.id for l, _ in rows]),
            ListenPart.role == "input",
            ListenPart.unlinked_at.is_(None),
        )
        .group_by(ListenPart.listen_id)
    ).all()
    counts = {lid: (n, k) for lid, n, k, _, _ in count_rows}
    totals = {
        lid: (float(m), float(fl)) for lid, _, _, m, fl in count_rows
    }  # parts together run as long as all of them (`_listen_row` shows the first input alone)
    chosen: dict[int, dict] = defaultdict(dict)
    for lid, field, value in s.execute(
        select(ListenChoice.listen_id, ListenChoice.field, ListenChoice.value).where(
            ListenChoice.listen_id.in_([l.id for l, _ in rows]), ListenChoice.unchosen_at.is_(None)
        )
    ):
        chosen[lid][field] = value
    infos = kinds_db.kind_infos(s, [l.id for l, _ in rows])
    review = (
        s.scalar(
            select(func.count())
            .select_from(ListenKind)
            .join(Listen, Listen.id == ListenKind.listen_id)
            .where(Listen.merged_into_id.is_(None), ListenKind.band == "review")
        )
        or 0
    )
    return dict(
        total=total,
        kinds=kinds,
        review=review,
        not_book=sum(n for k, n in kinds.items() if k != "book"),
        rows=[
            dict(
                _listen_row(l, p),
                **(
                    dict(minutes=round(totals[l.id][0]), files=round(totals[l.id][1]))
                    if counts.get(l.id, (1, 0))[1]
                    else {}
                ),
                kind_info=infos.get(l.id),
                copies=max(counts.get(l.id, (1, 0))[0] - counts.get(l.id, (1, 0))[1], 1),
                parts=counts.get(l.id, (1, 0))[1],
                author=chosen[l.id].get("author"),
                narrator=chosen[l.id].get("narrator"),
                year=chosen[l.id].get("year"),
            )
            for l, p in rows
        ],
    )


class KindChoice(BaseModel):
    kind: str


@listens_router.post("/{listen_id}/kind")
def set_listen_kind(listen_id: int, body: KindChoice, s: Session = Depends(get_session)):
    """A person's call on what a listen is (book, radio series, radio programme, play, other); the classifier never changes it afterwards."""
    try:
        row = kinds_db.set_kind(s, listen_id, body.kind, actor_ref="web")
    except LookupError:
        raise HTTPException(404, "no such listen")
    except ValueError as e:
        raise HTTPException(400, str(e))
    s.commit()
    retraining = kinds_db.start_learning(
        lambda: Session(_engine())
    )  # every answer is a label: refit the weights in the background
    from app.linkage import service as linkage_service

    try:
        reidentified = (
            linkage_service.reidentify_listen(lambda: Session(_engine()), listen_id) is not None
        )  # the kind decides which sources supply candidates, so the match is worked out again before the page refetches (one listen: fast)
    except Exception:
        reidentified = False  # the kind is saved either way; `listens-identify` fixes the match in bulk
    return dict(
        ok=True,
        retraining=retraining,
        reidentified=reidentified,
        kind_info=kinds_db.kind_infos(s, [listen_id]).get(listen_id),
    )


def _full_config(s: Session, l: Listen, jobs=None) -> dict:
    from app.store import config

    out = config.config(s, l)
    inputs = [
        dict(
            part_id=p.id,
            group_id=p.filegroup_id,
            path=(p.detail or {}).get("path"),
            files=(p.detail or {}).get("files", 0),
            minutes=(p.detail or {}).get("minutes", 0),
            relation=(p.detail or {}).get("relation") or "copy",
        )
        for p in s.scalars(
            select(ListenPart)
            .where(ListenPart.listen_id == l.id, ListenPart.role == "input", ListenPart.unlinked_at.is_(None))
            .order_by(ListenPart.ordinal)
        )
    ]
    parts = [i for i in inputs if i["relation"] == "part"]
    minutes = round(sum(i["minutes"] or 0 for i in parts)) if parts else (inputs[0]["minutes"] if inputs else 0)
    files = round(sum(i["files"] or 0 for i in parts)) if parts else (inputs[0]["files"] if inputs else 0)
    return dict(
        out,
        inputs=inputs,
        minutes=minutes,
        files=files,
        path=inputs[0]["path"] if inputs else None,
        group_id=inputs[0]["group_id"] if inputs else None,
        output=config.output_status(s, l, jobs=jobs),
        source_warnings=config.source_warnings(s, l),
    )


@listens_router.get("/library")
def list_library(
    request: Request,
    q: str = "",
    kind: str = "",
    missing: str = "",
    mark: str = "",
    sort: str = "title",
    limit: int = 10,
    offset: int = 0,
    s: Session = Depends(get_session),
):
    """Listens with a confirmed match and a chosen cover, paginated with search, kind, mark and metadata filters, and sorting, each with its full metadata configuration table."""
    jobs = getattr(request.app.state, "jobs", None)
    limit = max(1, min(limit, 50))
    offset = max(0, offset)
    cover_choices = {
        c.listen_id: c
        for c in s.scalars(
            select(ListenChoice).where(ListenChoice.field == "cover", ListenChoice.unchosen_at.is_(None))
        )
        if isinstance(c.value, dict) and c.value.get("image_id") is not None
    }
    confirmed_ids = {
        lid
        for (lid,) in s.execute(
            select(Listen.id).where(
                Listen.merged_into_id.is_(None),
                Listen.retired_at.is_(None),
                _match_clause("confirmed"),
            )
        )
    }
    live = {
        l.id: l
        for l in s.scalars(
            select(Listen).where(
                Listen.id.in_(list(set(cover_choices) & confirmed_ids) or [0]),
                Listen.merged_into_id.is_(None),
                Listen.retired_at.is_(None),
            )
        )
    }
    all_ids = sorted(live)
    kinds: dict[str, int] = defaultdict(int)
    for lid in all_ids:
        kinds[live[lid].kind] += 1
    without_cover = len(confirmed_ids - set(all_ids))
    choices_by_lid: dict[int, dict[str, ListenChoice]] = defaultdict(dict)
    for c in s.scalars(
        select(ListenChoice).where(
            ListenChoice.listen_id.in_(all_ids or [0]),
            ListenChoice.field.not_in(("cover", "output")),
            ListenChoice.unchosen_at.is_(None),
        )
    ):
        choices_by_lid[c.listen_id][c.field] = c
    inputs_by_lid: dict[int, list[ListenPart]] = defaultdict(list)
    for p in s.scalars(
        select(ListenPart)
        .where(
            ListenPart.listen_id.in_(all_ids or [0]),
            ListenPart.role == "input",
            ListenPart.unlinked_at.is_(None),
        )
        .order_by(ListenPart.listen_id, ListenPart.ordinal)
    ):
        inputs_by_lid[p.listen_id].append(p)
    work_title_by_lid = dict(
        s.execute(
            select(ListenPart.listen_id, Work.title)
            .join(Work, Work.id == ListenPart.work_id)
            .where(
                ListenPart.listen_id.in_(all_ids or [0]),
                ListenPart.role.in_(("match", "candidate")),
                ListenPart.state == "accepted",
                ListenPart.unlinked_at.is_(None),
            )
        ).all()
    )

    def _minutes(lid: int) -> float:
        ins = inputs_by_lid.get(lid, [])
        parts = [p for p in ins if (p.detail or {}).get("relation") == "part"]
        if parts:
            return sum(float((p.detail or {}).get("minutes") or 0) for p in parts)
        return float((ins[0].detail or {}).get("minutes") or 0) if ins else 0.0

    def _path(lid: int) -> str:
        ins = inputs_by_lid.get(lid, [])
        return str((ins[0].detail or {}).get("path") or "") if ins else ""

    def _val(lid: int, field: str) -> Any:
        c = choices_by_lid[lid].get(field)
        return c.value if c else None

    words = q.lower().split()
    from app.recommend import api as rec_api

    taste_by_lid = rec_api.library_taste(s, all_ids)
    mark_counts: dict[str, int] = defaultdict(int)
    for lid in all_ids:
        t = taste_by_lid.get(lid, rec_api.ListenTaste())
        for m in t.marks:
            mark_counts[m] += 1
        if t.author_favourite and "favourite" not in t.marks:
            mark_counts["favourite"] += 1
        if not t.marks:
            mark_counts["unmarked"] += 1

    filtered: list[int] = []
    for lid in all_ids:
        l = live[lid]
        if kind and l.kind != kind:
            continue
        t = taste_by_lid.get(lid, rec_api.ListenTaste())
        if mark == "favourite" and "favourite" not in t.marks and not t.author_favourite:
            continue
        if mark == "unmarked" and t.marks:
            continue
        if mark and mark not in ("favourite", "unmarked") and mark not in t.marks:
            continue
        ch = choices_by_lid[lid]
        if missing == "missing" and all(
            _val(lid, f) not in (None, "") for f in ("title", "author", "narrator", "year")
        ):
            continue
        if missing == "narrator" and _val(lid, "narrator") not in (None, ""):
            continue
        if missing == "year" and _val(lid, "year") not in (None, ""):
            continue
        if missing == "edited" and not any(c.chosen_by == "user" for c in ch.values()):
            continue
        if missing == "unedited" and any(c.chosen_by == "user" for c in ch.values()):
            continue
        if words:
            haystack = " ".join(
                [l.label, _path(lid), work_title_by_lid.get(lid, ""), str(lid), *(str(c.value) for c in ch.values())]
            ).lower()
            if not all(w in haystack for w in words):
                continue
        filtered.append(lid)

    def _title(lid: int) -> str:
        return str(_val(lid, "title") or live[lid].label or "").lower()

    def _author(lid: int) -> str:
        return str(_val(lid, "author") or "").lower()

    def _year(lid: int) -> int | None:
        v = _val(lid, "year")
        return int(v) if isinstance(v, int) or (isinstance(v, str) and v.isdigit()) else None

    if sort == "title-desc":
        filtered.sort(key=lambda lid: (_title(lid), lid), reverse=True)
    elif sort == "author":
        filtered.sort(key=lambda lid: (_author(lid) == "", _author(lid), _title(lid), lid))
    elif sort == "year-desc":
        filtered.sort(key=lambda lid: (_year(lid) is None, -(_year(lid) or 0), _title(lid), lid))
    elif sort == "year-asc":
        filtered.sort(key=lambda lid: (_year(lid) is None, _year(lid) or 0, _title(lid), lid))
    elif sort == "length-desc":
        filtered.sort(key=lambda lid: (-_minutes(lid), _title(lid), lid))
    elif sort == "length-asc":
        filtered.sort(key=lambda lid: (_minutes(lid), _title(lid), lid))
    elif sort == "recommended":
        filtered.sort(
            key=lambda lid: (
                taste_by_lid[lid].rec_score is None,
                -(taste_by_lid[lid].rec_score or 0.0),
                -taste_by_lid[lid].popularity,
                _title(lid),
                lid,
            )
        )
    elif sort == "popular":
        filtered.sort(
            key=lambda lid: (taste_by_lid[lid].popularity == 0, -taste_by_lid[lid].popularity, _title(lid), lid)
        )
    elif sort == "recent":
        filtered.sort(key=lambda lid: (cover_choices[lid].chosen_at, lid), reverse=True)
    elif sort == "oldest":
        filtered.sort(key=lambda lid: (cover_choices[lid].chosen_at, lid))
    elif sort in ("file-recent", "file-oldest"):
        from app.store import config as store_config

        mtimes = store_config.listen_mtimes(s, filtered)
        if sort == "file-recent":
            filtered.sort(key=lambda lid: (mtimes.get(lid) is None, -(mtimes.get(lid) or 0.0), _title(lid), lid))
        else:
            filtered.sort(key=lambda lid: (mtimes.get(lid) is None, mtimes.get(lid) or 0.0, _title(lid), lid))
    else:
        filtered.sort(key=lambda lid: (_title(lid), lid))

    page_ids = filtered[offset : offset + limit]
    from app.enrichment import run as enrichment_run

    enrichments = enrichment_run.summary_for_listens(s, page_ids, jobs=jobs)
    return dict(
        total=len(filtered),
        all_total=len(all_ids),
        without_cover=without_cover,
        kinds=dict(kinds),
        marks=dict(mark_counts),
        offset=offset,
        limit=limit,
        rows=[
            dict(
                _full_config(s, live[lid], jobs=jobs),
                enrichment=enrichments[lid],
                taste=dict(
                    marks=list(taste_by_lid[lid].marks),
                    author_favourite=taste_by_lid[lid].author_favourite,
                    rec_score=taste_by_lid[lid].rec_score,
                    popularity=taste_by_lid[lid].popularity,
                ),
            )
            for lid in page_ids
        ],
    )


@listens_router.get("/{listen_id}/config")
def get_listen_config(
    listen_id: int,
    request: Request,
    s: Session = Depends(get_session),
):
    """The listen's output configuration: each field with every source's value and the one chosen (`store.config`), the chosen cover, and the files it is made from."""
    l = s.get(Listen, listen_id)
    if l is None:
        raise HTTPException(404, "no such listen")
    jobs = getattr(request.app.state, "jobs", None)
    from app.enrichment import run as enrichment_run

    return dict(
        _full_config(s, l, jobs=jobs),
        enrichment=enrichment_run.summary_for_listens(s, [listen_id], jobs=jobs)[listen_id],
    )


class FieldChoice(BaseModel):
    value: str | int | None = None
    source: str = ""


class FieldsChoice(BaseModel):
    values: dict[str, str | int | None]
    source: str = ""


class ExportChoice(BaseModel):
    noise_reduction: bool = False


@listens_router.post("/{listen_id}/config")
def choose_listen_fields(
    listen_id: int,
    b: FieldsChoice,
    request: Request,
    s: Session = Depends(get_session),
):
    """Apply several field choices at once (such as clicking a source column on the Library page)."""
    from app.store import config

    l = s.get(Listen, listen_id)
    if l is None:
        raise HTTPException(404, "no such listen")
    try:
        config.choose_fields(s, l, b.values, source=b.source)
    except ValueError as e:
        raise HTTPException(400, str(e))
    s.commit()
    jobs = getattr(request.app.state, "jobs", None)
    return _full_config(s, l, jobs=jobs)


@listens_router.post("/{listen_id}/config/{field}")
def choose_listen_field(
    listen_id: int,
    field: str,
    b: FieldChoice,
    request: Request,
    s: Session = Depends(get_session),
):
    """A person's pick for one field: a source's value or a typed one; empty clears it."""
    from app.store import config

    l = s.get(Listen, listen_id)
    if l is None:
        raise HTTPException(404, "no such listen")
    try:
        config.choose_field(s, l, field, b.value, source=b.source)
    except ValueError as e:
        raise HTTPException(400, str(e))
    s.commit()
    jobs = getattr(request.app.state, "jobs", None)
    return _full_config(s, l, jobs=jobs)


@listens_router.post("/{listen_id}/export")
def export_listen_endpoint(
    listen_id: int,
    b: ExportChoice,
    request: Request,
    s: Session = Depends(get_session),
):
    """Run the output pipeline (MP3 files, selected metadata + cover, optional noise reduction) for a listen."""
    from app import sources
    from app.process import probe
    from app.store import config

    l = s.get(Listen, listen_id)
    if l is None:
        raise HTTPException(404, "no such listen")
    meta = config.selected_metadata(s, l)
    try:
        sources.require_identity(meta["title"], meta["author"])
    except ValueError as e:
        raise HTTPException(400, str(e))
    _, paths = config.input_paths(s, l)
    if not paths:
        raise HTTPException(400, "no source audio files are available on disk for this listen")
    jobs = getattr(request.app.state, "jobs", None)
    if jobs is not None and getattr(jobs, "threads", None):
        jobs.submit("listens", "export", retry=True, listen_id=listen_id, noise_reduction=b.noise_reduction)
        return JSONResponse(_full_config(s, l, jobs=jobs), status_code=202)
    try:
        config.export_listen(s, l, noise_reduction=b.noise_reduction)
    except (ValueError, probe.ToolError, OSError) as e:
        raise HTTPException(400, str(e))
    s.commit()
    return _full_config(s, l, jobs=jobs)


@listens_router.get("/{listen_id}/output")
def get_listen_output(
    listen_id: int,
    request: Request,
    s: Session = Depends(get_session),
):
    """The exported output summary and chapter list for a listen."""
    from app.store import config

    l = s.get(Listen, listen_id)
    if l is None:
        raise HTTPException(404, "no such listen")
    jobs = getattr(request.app.state, "jobs", None)
    out = config.output_status(s, l, jobs=jobs)
    if out is None:
        raise HTTPException(404, "no exported output")
    return out


@listens_router.get("/{listen_id}/audio/{chapter}")
def get_listen_audio(listen_id: int, chapter: int, s: Session = Depends(get_session)):
    """Stream one exported MP3 chapter of a listen for the media player."""
    from app.store import config

    l = s.get(Listen, listen_id)
    if l is None:
        raise HTTPException(404, "no such listen")
    out = config.output_status(s, l)
    if not out or not out.get("out_dir"):
        raise HTTPException(404, "no exported output")
    folder = os.path.realpath(str(out["out_dir"]))
    chapters = out.get("chapters") or []
    if chapter < 0 or chapter >= len(chapters):
        raise HTTPException(404, "no such chapter")
    name = chapters[chapter].get("file", "")
    path = os.path.realpath(os.path.join(folder, name))
    if not name or os.path.dirname(path) != folder or not name.lower().endswith(".mp3") or not os.path.isfile(path):
        raise HTTPException(404, "chapter unavailable")
    return FileResponse(path, media_type="audio/mpeg")


@listens_router.get("/{listen_id}")
def get_listen(listen_id: int, s: Session = Depends(get_session)):
    l = s.get(Listen, listen_id)
    if l is None:
        raise HTTPException(404, "no such listen")
    parts = list(
        s.scalars(
            select(ListenPart)
            .where(ListenPart.listen_id == l.id)
            .order_by(ListenPart.role, ListenPart.ordinal, ListenPart.id)
        )
    )
    events = list(s.scalars(select(ListenEvent).where(ListenEvent.listen_id == l.id).order_by(ListenEvent.id)))
    primary = next((p for p in parts if p.role == "input" and p.unlinked_at is None), None)
    runs = [
        x.detail or {}
        for x in parts
        if x.role == "input" and x.unlinked_at is None and (x.detail or {}).get("relation") == "part"
    ]
    return dict(
        listen=dict(
            _listen_row(l, primary),
            **(
                dict(
                    minutes=round(sum(d.get("minutes") or 0 for d in runs)),
                    files=sum(d.get("files") or 0 for d in runs),
                )
                if runs
                else {}
            ),
        ),
        merged_into=l.merged_into_id,
        parts=[
            dict(
                id=p.id,
                role=p.role,
                state=p.state,
                ordinal=p.ordinal,
                filegroup_id=p.filegroup_id,
                file_id=p.file_id,
                record_id=p.record_id,
                work_id=p.work_id,
                linked_by=p.linked_by,
                linked_at=p.linked_at.isoformat(),
                unlinked=p.unlinked_at is not None,
                detail=p.detail,
            )
            for p in parts
        ],
        events=[
            dict(
                id=e.id,
                action=e.action,
                actor_kind=e.actor_kind,
                actor_ref=e.actor_ref,
                reason=e.reason,
                before=e.before,
                after=e.after,
                at=e.at.isoformat(),
            )
            for e in events
        ],
    )
