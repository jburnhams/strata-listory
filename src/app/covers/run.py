"""The cover job: which listens need a search, what each is known to be, the search itself, and storing what it found."""

import glob
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session
from strata_python.links import Links

from app import settings
from app.covers import fit, imaging, net, sources
from app.linkage.query import input_minutes
from app.store import listens as L
from app.store.models import (
    CoverCandidate,
    CoverImage,
    CoverRun,
    Listen,
    ListenChoice,
    ListenEvent,
    ListenPart,
    PartFilegroupMember,
    PartFileLocation,
    Work,
    WorkIdentifier,
)

FIELD = "cover"
KINDS = (
    "book",
    "radio_series",
    "radio_show",
    "play",
)  # a listen of any of these gets a cover search; the radio kinds ask the sources that know programmes


def folder() -> str:
    p = os.path.join(settings.data_dir(), "covers")
    os.makedirs(p, exist_ok=True)
    return p


def image_path(img: CoverImage) -> str:
    return os.path.join(folder(), img.sha256[:2], img.sha256 + img.ext)


# Pictures reach the page by signed links (strata_python.links), served from disk with no database: the Covers and
# Library pages show dozens at once, and a route that looked each one up held a connection of the shared Postgres per
# picture (the reels People tab ran it out of connections that way, 2026-11-28). A picture is named by its content's
# hash, so its link is good for ever. Thumbnails are one size, THUMB pixels wide, made on the first request (`fill`).
THUMB = 480
_THUMB_PATH = re.compile(r"covers/thumbs/([0-9a-f]{64})-(\d+)\.jpg")
_links: dict[str, Links] = {}


def links() -> Links:
    """The signer for files under the data folder (its key in `<data_dir>/links.key`), one per data folder."""
    root = settings.data_dir()
    if root not in _links:
        _links[root] = Links(root)
    return _links[root]


def full_link(img: CoverImage) -> str:
    return links().url(f"covers/{img.sha256[:2]}/{img.sha256}{img.ext}")


def thumb_link(sha256: str) -> str:
    return links().url(f"covers/thumbs/{sha256}-{THUMB}.jpg")


def fill(path: str) -> bytes | None:
    """A thumbnail a link names that is not on disk yet: scaled from the stored picture by ffmpeg, or the picture itself
    when ffmpeg is missing or fails (the page sizes it). None (404) for anything else."""
    m = _THUMB_PATH.fullmatch(path)
    if m is None:
        return None
    sha, w = m[1], max(32, min(int(m[2]), 1200))
    original = next(iter(glob.glob(os.path.join(folder(), sha[:2], glob.escape(sha) + ".*"))), None)
    if original is None:
        return None
    if ffmpeg := shutil.which("ffmpeg"):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "thumb.jpg")
            r = subprocess.run(
                [
                    ffmpeg,
                    "-v",
                    "error",
                    "-y",
                    "-i",
                    original,
                    "-vf",
                    f"scale={w}:-2",
                    "-frames:v",
                    "1",
                    "-q:v",
                    "4",
                    out,
                ],
                capture_output=True,
                timeout=60,
            )
            if r.returncode == 0 and os.path.isfile(out):
                with open(out, "rb") as f:
                    return f.read()
    with open(original, "rb") as f:
        return f.read()


def changed_at(s: Session, listen_id: int) -> datetime | None:
    """The newest change to the listen, not counting a cover choice (choosing a cover must not make the listen look changed)."""
    cover_choice = (ListenEvent.action.in_(("choose", "unchoose"))) & (
        (func.coalesce(ListenEvent.after["field"].astext, "") == FIELD)  # coalesce: a null is not "not equal" in SQL
        | (func.coalesce(ListenEvent.before["field"].astext, "") == FIELD)
    )
    return s.scalar(select(func.max(ListenEvent.at)).where(ListenEvent.listen_id == listen_id, ~cover_choice))


def accepted_work(s: Session, listen_id: int) -> tuple[Work, ListenPart] | None:
    p = s.scalars(
        select(ListenPart)
        .where(
            ListenPart.listen_id == listen_id,
            ListenPart.role.in_(("match", "candidate")),
            ListenPart.state == "accepted",
            ListenPart.unlinked_at.is_(None),
            ListenPart.work_id.is_not(None),
        )
        .order_by(ListenPart.ordinal)
    ).first()
    return (s.get(Work, p.work_id), p) if p and p.work_id else None


def pending(
    s: Session, *, listen_ids: list[int] | None = None, force: bool = False, limit: int | None = None
) -> list[int]:
    """Ids of book and radio listens with an accepted or confirmed work and no chosen cover whose newest cover search is older than their newest change (or has none). `force` includes those already searched."""
    q = (
        select(Listen.id)
        .where(Listen.kind.in_(KINDS), Listen.merged_into_id.is_(None), Listen.retired_at.is_(None))
        .order_by(Listen.id)
    )
    if listen_ids:
        q = q.where(Listen.id.in_(listen_ids))
    out = []
    for lid in s.scalars(q):
        if not accepted_work(s, lid):
            continue
        if s.scalar(
            select(ListenChoice.id).where(
                ListenChoice.listen_id == lid, ListenChoice.field == FIELD, ListenChoice.unchosen_at.is_(None)
            )
        ):
            continue
        last = s.scalars(
            select(CoverRun)
            .where(CoverRun.listen_id == lid, CoverRun.finished_at.is_not(None))
            .order_by(CoverRun.id.desc())
        ).first()
        now_changed = changed_at(s, lid)
        if (
            last
            and not force
            and (now_changed is None or last.listen_changed_at is None or now_changed <= last.listen_changed_at)
        ):
            continue
        out.append(lid)
        if limit and len(out) >= limit:
            break
    return out


def unsearched(s: Session) -> list[int]:
    """Ids of book and radio listens with an accepted work, no chosen cover and no cover search at all yet: the ones whose match was accepted (by the model or by a person) since the last sweep. One query; a listen that changed since its search is left to `pending`."""
    accepted = (
        select(ListenPart.id)
        .where(
            ListenPart.listen_id == Listen.id,
            ListenPart.role.in_(("match", "candidate")),
            ListenPart.state == "accepted",
            ListenPart.unlinked_at.is_(None),
            ListenPart.work_id.is_not(None),
        )
        .exists()
    )
    chosen = (
        select(ListenChoice.id)
        .where(ListenChoice.listen_id == Listen.id, ListenChoice.field == FIELD, ListenChoice.unchosen_at.is_(None))
        .exists()
    )
    searched = select(CoverRun.id).where(CoverRun.listen_id == Listen.id).exists()
    return list(
        s.scalars(
            select(Listen.id)
            .where(
                Listen.kind.in_(KINDS),
                Listen.merged_into_id.is_(None),
                Listen.retired_at.is_(None),
                accepted,
                ~chosen,
                ~searched,
            )
            .order_by(Listen.id)
        )
    )


def sweep(jobs, s: Session) -> int:
    """Queue a search for every listen `unsearched` finds (a listen already queued is not queued twice); returns how many were new to the queue's eye."""
    ids = unsearched(s)
    for lid in ids:
        jobs.submit("covers", "search", listen_id=lid)
    return len(ids)


def sweep_forever(jobs, stop, every: float) -> None:
    """Sweep now and then until `stop` is set, so a listen whose match is accepted by any path (the model's own acceptance, a person's, a rebuild) gets its cover search without anyone pressing a button. Errors (no database yet) wait for the next round."""
    from app.store.api import _engine

    while not stop.is_set():
        try:
            with Session(_engine()) as s:
                sweep(jobs, s)
        except Exception:
            pass
        stop.wait(every)


def search_job(listen_id: int) -> dict:
    """What a queued `covers`/`search` job does: search one listen on its own session and commit, so the Covers page shows the result as soon as the job ends."""
    from app.store.api import _engine

    with Session(_engine()) as s:
        listen = s.get(Listen, listen_id)
        if listen is None:
            raise ValueError(f"no listen {listen_id}")
        run = search(s, listen)
        s.commit()
        return dict(
            listen_id=listen_id,
            label=listen.label,
            run_id=run.id,
            covers=len(distinct(s, run.id)),
            sources={x["source"]: x["status"] for x in run.sources},
        )


def enqueue(
    jobs, s: Session, *, listen_ids: list[int] | None = None, force: bool = False, limit: int | None = None
) -> list[int]:
    """Put one `covers`/`search` job on the durable queue for each listen `pending` names (the given ones are searched again; `force` includes every listen). A listen already queued or running is not queued twice. Returns the listen ids."""
    todo = pending(s, listen_ids=listen_ids, force=force or bool(listen_ids), limit=limit)
    for lid in todo:
        jobs.submit("covers", "search", retry=True, listen_id=lid)
    return todo


def first_file(s: Session, group_id: int) -> int | None:
    """The first file in listening order of a group, looking down through its discs and folders."""
    for m in s.scalars(
        select(PartFilegroupMember)
        .where(PartFilegroupMember.group_id == group_id)
        .order_by(PartFilegroupMember.ordinal)
    ):
        if m.file_id:
            return m.file_id
        if m.child_group_id and (found := first_file(s, m.child_group_id)):
            return found
    return None


def context(s: Session, listen: Listen) -> sources.Context:
    """What the listen is known to be: the identifiers of its accepted work and the folder and files it was made from."""
    ctx = sources.Context(title=listen.label, radio=listen.kind != "book")
    found = accepted_work(s, listen.id)
    if found:
        work, part = found
        ctx.title = work.title or listen.label
        ids: dict[str, list[str]] = {}
        for i in s.scalars(select(WorkIdentifier).where(WorkIdentifier.work_id == work.id).order_by(WorkIdentifier.id)):
            ids.setdefault(i.scheme, []).append(i.value)
        ctx.asins = ids.get("asin", [])
        ctx.isbns = ids.get("isbn", [])
        ctx.bbc_pids = ids.get("bbc_pid", [])
        ctx.wikidata = [q for q in ids.get("wikidata", []) if q.startswith("Q")]
        ctx.ol_works = ids.get("ol_work", []) + [k for k in ids.get("work", []) if "/works/" in k]
        ctx.author = ", ".join((part.detail or {}).get("authors") or [])
    inp = s.scalars(
        select(ListenPart)
        .where(ListenPart.listen_id == listen.id, ListenPart.role == "input", ListenPart.unlinked_at.is_(None))
        .order_by(ListenPart.ordinal)
    ).first()
    if inp:
        ctx.folder = (inp.detail or {}).get("path") or ""
        if inp.filegroup_id:
            fid = first_file(s, inp.filegroup_id)
            if fid:
                ctx.files = list(
                    s.scalars(
                        select(PartFileLocation.path).where(
                            PartFileLocation.file_id == fid, PartFileLocation.gone_at.is_(None)
                        )
                    )
                )
    return ctx


def store_image(s: Session, data: bytes) -> CoverImage | None:
    """Save a picture under its content hash (once) and return its row; None when it is not a usable picture (not JPEG/PNG/WebP, a placeholder, or too small)."""
    ext = imaging.kind(data)
    dims = imaging.size(data) if ext else None
    if not ext or len(data) < imaging.MIN_BYTES or not dims or min(dims) < imaging.MIN_SIDE:
        return None
    trimmed = imaging.trim_padding(
        data
    )  # a book on a plain square canvas is stored as the book: its shape and size are what count when pictures are ranked and merged
    if trimmed:
        data, dims = trimmed, imaging.size(trimmed) or dims
    sha = hashlib.sha256(data).hexdigest()
    img = s.scalars(select(CoverImage).where(CoverImage.sha256 == sha)).first()
    if img:
        return img
    img = CoverImage(sha256=sha, ext=ext, width=dims[0], height=dims[1], size=len(data), dhash=imaging.dhash(data))
    path = image_path(img)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    s.add(img)
    s.flush()
    return img


def retrimmed(s: Session, img: CoverImage) -> CoverImage:
    """A picture downloaded before plain bands were cut off, as it would be stored now (the same row when it has none): searching again reuses a known address's picture without downloading it, and must not keep the padded one."""
    try:
        with open(image_path(img), "rb") as f:
            data = f.read()
    except OSError:
        return img
    return store_image(s, data) or img


def search(s: Session, listen: Listen, *, run_sources=None) -> CoverRun:
    """Search every source for the listen, download what they offer and record the outcome (every source's status, and a candidate for each picture). `run_sources` replaces the source list (tests)."""
    ctx = context(s, listen)
    listen_id, changed = listen.id, changed_at(s, listen.id)
    # No transaction is held across the network (the sources' searches, each picture's download): the shared Postgres
    # ends a session left idle in a transaction for 2 min (strata-python's pool), and a held one starves other apps.
    # So the searches run first with the reads ended, and the run is committed before each download; until its
    # `finished_at` is set every reader skips it.
    s.commit()
    found: list[tuple[list, dict]] = []
    for name, fn in sources.SOURCES if run_sources is None else run_sources:
        try:
            found.append(fn(ctx))
        except Exception as e:  # a source's bug must not stop the others
            found.append(([], dict(source=name, status="error", detail=f"{type(e).__name__}: {e}", count=0)))
    run = CoverRun(listen_id=listen_id, listen_changed_at=changed, sources=[])
    s.add(run)
    s.flush()
    statuses, seen, recorded = (
        [],
        {},
        set(),
    )  # seen: where each address or picture was first met -> its image, so a second source offering the same one keeps its candidate without a second download
    for items, status in found:
        kept, failed = 0, []
        for it in items:
            key = it.url or f"{it.source}:{it.ref}"
            if (it.source, key) in recorded:
                continue
            recorded.add((it.source, key))
            data, img = it.data, seen.get(key)
            if img is None and data is None and it.url:
                known = s.scalars(
                    select(CoverCandidate).where(CoverCandidate.url == it.url).order_by(CoverCandidate.id.desc())
                ).first()
                img = s.get(CoverImage, known.image_id) if known else None
                if img is not None:
                    img = retrimmed(s, img)
                if img is None:
                    s.commit()  # before the download (see above)
                    r = net.get(it.url)
                    if r.status == 404:
                        failed.append(f"{it.ref}: no picture there")
                        continue
                    if not r.ok:
                        failed.append(f"{it.ref}: {r.error or r.status}")
                        continue
                    data = r.body
            if img is None:
                img = store_image(s, data or b"")
                if img is None:
                    failed.append(f"{it.ref}: not a usable picture")
                    continue
            seen[key] = img
            s.add(
                CoverCandidate(run_id=run.id, image_id=img.id, source=it.source, ref=it.ref, label=it.label, url=it.url)
            )
            kept += 1
        if items and not kept:
            status = dict(status, status="none", detail="; ".join(failed[:4]) or status.get("detail", ""), count=0)
        elif failed:
            status = dict(status, count=kept, detail="; ".join([status.get("detail", "")] + failed[:3]).strip("; "))
        else:
            status = dict(status, count=kept) if status["status"] == "found" else status
        statuses.append(status)
    run.sources = statuses
    run.finished_at = datetime.now(UTC).replace(tzinfo=None)
    s.flush()
    return run


def distinct(s: Session, run_id: int) -> list[dict]:
    """The run's pictures with near-duplicates merged (same hash, or a few bits apart and the same shape): one entry per distinct cover, largest first, each with every source that offered it."""
    rows = s.execute(
        select(CoverCandidate, CoverImage)
        .join(CoverImage, CoverImage.id == CoverCandidate.image_id)
        .where(CoverCandidate.run_id == run_id)
        .order_by(CoverCandidate.id)
    ).all()
    groups: list[dict] = []
    for c, img in rows:
        for g in groups:
            if g["image"].id == img.id or (
                imaging.distance(g["image"].dhash, img.dhash) <= 4
                and abs(g["image"].width / g["image"].height - img.width / img.height) < 0.03
            ):
                g["sources"].append(_entry(c, img))
                if img.width * img.height > g["image"].width * g["image"].height:
                    g["image"] = img  # the largest of the near-duplicates stands for the group
                break
        else:
            groups.append(dict(image=img, sources=[_entry(c, img)]))
    groups.sort(key=lambda g: -(g["image"].width * g["image"].height))
    return groups


def _entry(c: CoverCandidate, img: CoverImage) -> dict:
    return dict(
        source=c.source,
        ref=c.ref,
        label=c.label,
        url=c.url,
        image_id=img.id,
        width=img.width,
        height=img.height,
        bytes=img.size,
        src=full_link(img),
        thumb=thumb_link(img.sha256),
    )


def target(s: Session, listen: Listen) -> fit.Target:
    """What the ranking compares the pictures to: the listen's kind and runtime, its identified title and the recordings of the work with their lengths (from the accepted match's detail)."""
    t = fit.Target(kind="book" if listen.kind == "book" else "radio", title=listen.label)
    found = accepted_work(s, listen.id)
    if found:
        work, part = found
        d = part.detail or {}
        t.title = work.title or t.title
        t.recording = d.get("recording") or ""
        t.recordings = {
            r["asin"]: float(r["minutes"]) for r in d.get("recordings") or [] if r.get("asin") and r.get("minutes")
        }
    inputs = [
        p.detail or {}
        for p in s.scalars(
            select(ListenPart)
            .where(ListenPart.listen_id == listen.id, ListenPart.role == "input", ListenPart.unlinked_at.is_(None))
            .order_by(ListenPart.ordinal)
        )
    ]
    # numbered parts add up to one recording's length, alternative copies stand on their own (the first is preferred)
    mins = input_minutes(inputs)
    t.minutes = mins[0] if mins else 0.0
    return t


def ranked(s: Session, listen: Listen, run_id: int, params: fit.Params | None = None) -> list[fit.Scored]:
    """The run's distinct pictures best fit first (`params`: what was learned from earlier choices; the saved ones by default)."""
    return fit.rank(distinct(s, run_id), target(s, listen), fit.load() if params is None else params)


def latest_run(s: Session, listen_id: int) -> CoverRun | None:
    return s.scalars(
        select(CoverRun)
        .where(CoverRun.listen_id == listen_id, CoverRun.finished_at.is_not(None))
        .order_by(CoverRun.id.desc())
    ).first()


def learn(s: Session) -> fit.Params:
    """Fit the ranking's weights on the covers a person has chosen: each active choice of a listen whose latest search offered at least two pictures is an example (the chosen picture against the others), accepting the suggestion at half weight. Saves and returns the parameters."""
    examples, counts = [], dict(chosen=0, accepted=0)
    for c in s.scalars(
        select(ListenChoice).where(
            ListenChoice.field == FIELD, ListenChoice.unchosen_at.is_(None), ListenChoice.chosen_by == "user"
        )
    ):
        image_id = (c.value or {}).get("image_id")
        listen, run = s.get(Listen, c.listen_id), latest_run(s, c.listen_id)
        if listen is None or run is None or image_id is None:
            continue
        groups = distinct(s, run.id)
        at = next((i for i, g in enumerate(groups) if any(x["image_id"] == image_id for x in g["sources"])), None)
        if at is None or len(groups) < 2:
            continue
        accepted = (c.value or {}).get("via") == "accept"
        counts["accepted" if accepted else "chosen"] += 1
        examples.append(
            ([fit.signals(g, target(s, listen)) for g in groups], at, fit.ACCEPT_WEIGHT if accepted else 1.0)
        )
    params = fit.fit_params(examples, counts)
    fit.save(params)
    return params


def choose(s: Session, listen: Listen, image: CoverImage | None, *, actor_ref: str = "web", via: str = "pick") -> None:
    """Save the preferred cover (the listen's `cover` choice), or clear it. `via` is `accept` when the person took the suggested best fit as it was and `pick` for any other choice (it weighs differently when the ranking learns)."""
    if image is None:
        old = s.scalars(
            select(ListenChoice).where(
                ListenChoice.listen_id == listen.id, ListenChoice.field == FIELD, ListenChoice.unchosen_at.is_(None)
            )
        ).first()
        if old:
            old.unchosen_at = datetime.now(UTC).replace(tzinfo=None)
            L._event(s, listen, "unchoose", "user", actor_ref=actor_ref, before={"field": FIELD, "value": old.value})
        return
    L.choose(
        s,
        listen,
        FIELD,
        dict(image_id=image.id, sha256=image.sha256, width=image.width, height=image.height, via=via),
        actor_kind="user",
        actor_ref=actor_ref,
        reason="cover chosen",
    )
