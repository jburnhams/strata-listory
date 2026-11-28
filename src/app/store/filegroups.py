"""Step 1 and 2 of the pipeline, rerunnable from nothing: scan a library folder into `part_file` (+ where each was seen), then group what was found by folder into `part_filegroup` trees.

`scan_files` only hashes files whose size or mtime changed since the last scan. `group_by_folder` is deterministic and makes a new grouping run each time (old groups are left alone: they are immutable). Later steps (disc / book inference) add groups on top of these, never edit them."""

from __future__ import annotations

import os
import re
import secrets
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session
from strata_python import media
from strata_python.files import sha256

from app.store.models import PartFile, PartFilegroup, PartFilegroupMember, PartFileLocation, Run

AUDIO = {".mp3", ".m4b", ".m4a", ".aac", ".ogg", ".opus", ".flac", ".wma"}
CHUNK = 8 * 1024 * 1024


def is_audio(name: str) -> bool:
    return os.path.splitext(name)[1].lower() in AUDIO and not name.startswith(".")


def natural_key(name: str) -> list:
    """'Track 2' sorts before 'Track 10'."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name)]


def sha256_of(path: str) -> bytes:
    return sha256(path)


def probe_file(path: str) -> dict:
    """The complete ffprobe description of a file: container format with every tag, all streams, chapters. A file ffprobe cannot read, or no ffprobe, is a RuntimeError (`media.MediaError`) saying why."""
    return media.probe(path, timeout=120).raw


def _num(v, cast=float):
    try:
        return cast(v)
    except (TypeError, ValueError):
        return None


def apply_probe(f: PartFile, info: dict) -> None:
    """Store the whole probe on the file and copy the queryable parts into columns."""
    audio = next((st for st in info.get("streams", []) if st.get("codec_type") == "audio"), {})
    fmt = info.get("format", {})
    f.probe, f.probe_error = info, None
    f.duration_s, f.codec = _num(fmt.get("duration")) or _num(audio.get("duration")), audio.get("codec_name")
    f.channels, f.sample_rate, f.bit_rate = (
        _num(audio.get("channels"), int),
        _num(audio.get("sample_rate"), int),
        _num(fmt.get("bit_rate"), int) or _num(audio.get("bit_rate"), int),
    )


def probe_missing(s: Session, ids: dict[str, int], *, workers: int = 4) -> int:
    """ffprobe every file in `ids` that has not been probed (and did not already fail); returns how many were probed. Each distinct content is probed once, from the first path that has it."""
    todo: dict[int, str] = {}
    for p, i in ids.items():
        todo.setdefault(i, p)
    need = {
        f.id: f
        for f in s.scalars(
            select(PartFile).where(PartFile.id.in_(todo), PartFile.probe.is_(None), PartFile.probe_error.is_(None))
        )
    }

    # ffprobe runs outside any transaction: the reads above would otherwise hold a connection idle in a transaction
    # until the first commit below, and the shared Postgres ends one left so for 2 min. Setting the rows' fields starts
    # no transaction; each commit below writes the ones done so far.
    s.commit()

    def run(i):
        try:
            return i, probe_file(todo[i]), None
        except Exception as e:
            return i, None, str(e)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for n, (i, info, err) in enumerate(pool.map(run, list(need)), 1):
            if info is not None:
                apply_probe(need[i], info)
            else:
                need[i].probe_error = err
            if n % 200 == 0:
                s.commit()
    s.flush()
    return len(need)


def new_run(s: Session, kind: str, options: dict | None = None) -> Run:
    r = Run(id=secrets.token_hex(16), kind=kind, options=options)
    s.add(r)
    s.flush()
    return r


def finish_run(s: Session, run: Run, outcome: str) -> None:
    run.outcome = outcome
    run.finished_at = datetime.now(UTC)
    s.flush()


def walk_audio(root: str, *, shallow: bool = False) -> list[tuple[str, int, int]]:
    """(path, size, mtime_ns) of every audio file under root (only those directly in it when `shallow`), in a stable order."""
    out = []
    for d, dirs, files in os.walk(root):
        dirs.sort(key=natural_key)
        if shallow:
            dirs.clear()
        for n in sorted(files, key=natural_key):
            if is_audio(n):
                p = os.path.join(d, n)
                st = os.stat(p)
                out.append((p, st.st_size, st.st_mtime_ns))
    return out


def scan_files(
    s: Session,
    root: str,
    *,
    workers: int = 4,
    progress: Callable[[int, int, str], None] | None = None,
    shallow: bool = False,
) -> dict[str, int]:
    """Make sure every audio file under `root` (just the ones directly in it when `shallow`) has a PartFile and a current location. Returns {path: part_file_id}. Locations no longer on disk get `gone_at`."""
    found = walk_audio(root, shallow=shallow)
    now = datetime.now(UTC)
    known = {
        l.path: l
        for l in s.scalars(
            select(PartFileLocation).where(
                PartFileLocation.path.startswith(root.rstrip(os.sep) + os.sep, autoescape=True)
            )
        )
        if not shallow or os.path.dirname(l.path) == root.rstrip(os.sep)
    }
    todo = [
        (p, z, m)
        for p, z, m in found
        if not ((l := known.get(p)) and l.size == z and l.mtime_ns == m and l.gone_at is None)
    ]
    pending = {p for p, _, _ in todo}
    ids: dict[str, int] = {p: known[p].file_id for p, _, _ in found if p not in pending}
    live = {p for p, l in known.items() if l.gone_at is None}  # read now: the commits below expire the rows
    s.commit()  # the reads above end here, so no transaction waits on the first hash
    done = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for (p, z, m), digest in zip(todo, pool.map(lambda t: sha256_of(t[0]), todo)):
            f = s.scalars(select(PartFile).where(PartFile.sha256 == digest)).first()
            if f is None:
                f = PartFile(sha256=digest, size=z)
                s.add(f)
                s.flush()
            loc = known.get(p)
            if loc is None:
                s.add(PartFileLocation(file_id=f.id, path=p, size=z, mtime_ns=m))
            else:
                loc.file_id, loc.size, loc.mtime_ns, loc.gone_at = f.id, z, m, None
            ids[p] = f.id
            done += 1
            # each file's rows are committed before waiting on the next hash, which for a big file on a share can take
            # minutes: a transaction left idle that long is ended by the shared Postgres (strata-python's 2 min limit)
            s.commit()
            if progress:
                progress(done, len(todo), p)
    seen = set(ids)
    for p, loc in known.items():
        if p in seen:
            loc.last_seen = now
        elif p in live:
            loc.gone_at = now
    s.flush()
    return ids


def group_by_folder(
    s: Session,
    root: str,
    ids: dict[str, int],
    sizes: dict[str, int] | None = None,
    run: Run | None = None,
    top_kind: str = "root",
) -> PartFilegroup:
    """One group per folder that has audio anywhere below it: its members are its audio files then its sub-folders, both in natural name order (ordinals 1..n). The root folder's group has kind 'root'."""
    root = root.rstrip(os.sep) or os.sep
    run = run or new_run(s, "group_folders", {"root": root})
    by_dir: dict[str, list[str]] = {}
    for p in ids:
        by_dir.setdefault(os.path.dirname(p), []).append(p)
    dirs = set()
    for d in by_dir:
        while True:
            dirs.add(d)
            if d == root or len(d) <= len(root):
                break
            d = os.path.dirname(d)
    children: dict[str, list[str]] = {}
    for d in dirs:
        if d != root:
            children.setdefault(os.path.dirname(d), []).append(d)
    byte_size = {
        i: z for (i, z) in s.execute(select(PartFile.id, PartFile.size).where(PartFile.id.in_(set(ids.values()))))
    }

    def build(d: str) -> PartFilegroup:
        subs = [build(c) for c in sorted(children.get(d, []), key=lambda c: natural_key(os.path.basename(c)))]
        files = sorted(by_dir.get(d, []), key=lambda p: natural_key(os.path.basename(p)))
        g = PartFilegroup(
            run_id=run.id,
            kind=top_kind if d == root else "folder",
            label=os.path.basename(d) or d,
            path=d,
            file_count=len(files) + sum(c.file_count for c in subs),
            total_bytes=sum(byte_size[ids[p]] for p in files) + sum(c.total_bytes for c in subs),
            group_count=len(subs) + sum(c.group_count for c in subs),
        )
        s.add(g)
        s.flush()
        n = 0
        for p in files:
            n += 1
            s.add(PartFilegroupMember(group_id=g.id, ordinal=n, file_id=ids[p]))
        for c in subs:
            n += 1
            s.add(PartFilegroupMember(group_id=g.id, ordinal=n, child_group_id=c.id))
        s.flush()
        return g

    top = build(root)
    finish_run(s, run, "done")
    return top


def group_roots(s: Session, roots: list[str], ids: dict[str, int]) -> PartFilegroup:
    """One grouping run over several library roots. One root is exactly `group_by_folder`; several become folder groups under a top group of kind 'root' with no path (label 'Folders'), so everything downstream (structure, the Files page) still sees one root. `ids` holds the files of all roots."""
    roots = [r.rstrip(os.sep) or os.sep for r in roots]
    if len(roots) == 1:
        return group_by_folder(s, roots[0], ids)
    run = new_run(s, "group_folders", {"roots": roots})
    tops = []
    for r in roots:
        under = {p: i for p, i in ids.items() if p.startswith(r.rstrip(os.sep) + os.sep)}
        tops.append(group_by_folder(s, r, under, run=run, top_kind="folder"))
    top = PartFilegroup(
        run_id=run.id,
        kind="root",
        label="Folders",
        path=None,
        file_count=sum(t.file_count for t in tops),
        total_bytes=sum(t.total_bytes for t in tops),
        group_count=len(tops) + sum(t.group_count for t in tops),
    )
    s.add(top)
    s.flush()
    for n, t in enumerate(tops, 1):
        s.add(PartFilegroupMember(group_id=top.id, ordinal=n, child_group_id=t.id))
    finish_run(s, run, "done")
    return top


def active_ids(s: Session, roots: list[str]) -> dict[str, int]:
    """{path: file id} of every location under the roots that is still on disk as far as the last scans know."""
    out: dict[str, int] = {}
    for root in roots:
        prefix = root.rstrip(os.sep) + os.sep
        out.update(
            {
                p: i
                for p, i in s.execute(
                    select(PartFileLocation.path, PartFileLocation.file_id).where(
                        PartFileLocation.path.startswith(prefix, autoescape=True), PartFileLocation.gone_at.is_(None)
                    )
                )
            }
        )
    return out


def scan_units(root: str) -> list[tuple[str, bool]]:
    """The pieces a root is scanned in: the files directly in it, then each top-level subfolder (natural order). (path, shallow)."""
    subs = sorted((e.path for e in os.scandir(root) if e.is_dir(follow_symlinks=True)), key=natural_key)
    return [(root.rstrip(os.sep) or os.sep, True)] + [(p, False) for p in subs]


def scan_roots(
    s: Session,
    roots: list[str],
    *,
    only: str | None = None,
    workers: int = 4,
    progress: Callable[[int, int, str], None] | None = None,
    stage: Callable[[str, int, int], None] | None = None,
    publish_every: float = 300.0,
) -> PartFilegroup:
    """Scan library roots and make one new grouping over all of them (the Files page shows the newest grouping, so it must always cover every root). With `only`, just that root is read again; the others keep the locations already recorded, so scanning one folder never makes the rest vanish from the page.

    A root is read one top-level subfolder at a time: each is hashed, probed and committed before the next, so a stop loses at most one subfolder, and every `publish_every` seconds the grouping is published from what is recorded so far, so the Files page fills in while the scan runs."""
    run = new_run(s, "scan", {"roots": roots, "only": only})
    s.commit()
    clock = time.monotonic
    published = clock()
    for root in roots:
        if only is not None and root != only:
            continue
        units = scan_units(root)
        seen: set[str] = set()
        for n, (unit, shallow) in enumerate(units):
            if stage:
                stage(unit, n, len(units))
            ids = scan_files(s, unit, workers=workers, progress=progress, shallow=shallow)
            seen.update(ids)
            s.commit()
            probe_missing(s, ids, workers=workers)
            s.commit()
            if clock() - published >= publish_every and n + 1 < len(units):
                group_roots(s, roots, active_ids(s, roots))
                s.commit()
                published = clock()
        prefix = root.rstrip(os.sep) + os.sep
        now = datetime.now(UTC)
        for loc in s.scalars(  # a whole subfolder that is gone has no unit of its own: its locations are marked here
            select(PartFileLocation).where(
                PartFileLocation.path.startswith(prefix, autoescape=True), PartFileLocation.gone_at.is_(None)
            )
        ):
            if loc.path not in seen:
                loc.gone_at = now
        s.commit()
    if stage:
        stage("Grouping files by folder", 0, 0)
    top = group_roots(s, roots, active_ids(s, roots))
    finish_run(s, run, "done")
    s.commit()
    return top


def would_cycle(s: Session, group_id: int, child_group_id: int) -> bool:
    """True if making `child_group_id` a member of `group_id` would put a group inside itself (checked by whoever adds inferred groups)."""
    if group_id == child_group_id:
        return True
    seen, stack = set(), [child_group_id]
    while stack:
        g = stack.pop()
        if g == group_id:
            return True
        if g in seen:
            continue
        seen.add(g)
        stack += list(
            s.scalars(
                select(PartFilegroupMember.child_group_id).where(
                    PartFilegroupMember.group_id == g, PartFilegroupMember.child_group_id.is_not(None)
                )
            )
        )
    return False
