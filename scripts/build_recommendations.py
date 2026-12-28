#!/usr/bin/env python3
"""Build <data>/recommend/recs.sqlite from the Audible index, the Open Library dumps and the rating sets (scripts/fetch_ratings.py).

Embeddings come from the strata-models service (role text-embed) and are kept, so a rebuild only embeds text it has not seen.
Needs the model group: uv run --group model python scripts/build_recommendations.py"""

import argparse
import hashlib
import json
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from app.recommend.build import build, say

BATCH = 32


def embedder(cache: Path, url: str, model: str):
    db = sqlite3.connect(cache, timeout=600)
    db.execute("pragma journal_mode=wal")
    db.execute("create table if not exists vector (hash text primary key, v blob)")

    def call(path: str, body: dict | None = None):
        request = urllib.request.Request(
            url + path, None if body is None else json.dumps(body).encode(), {"Content-Type": "application/json"}
        )
        for attempt in range(30):
            try:
                with urllib.request.urlopen(request, timeout=120) as r:
                    return json.load(r)
            except OSError:
                if body is not None or attempt == 29:
                    raise  # never post twice; a read can be asked again (the service restarts now and then)
                time.sleep(10)

    def embed(texts: list[str]) -> np.ndarray:
        keys = [hashlib.sha256(f"{model}\0{t}".encode()).hexdigest() for t in texts]
        have = {k for (k,) in db.execute("select hash from vector")}
        todo = [i for i, k in enumerate(keys) if k not in have]
        say(f"  {len(todo)} texts to embed")
        for start in range(0, len(todo), 100 * BATCH):
            window = todo[start : start + 100 * BATCH]
            groups = [window[n : n + BATCH] for n in range(0, len(window), BATCH)]
            jobs = call("/api/jobs/bulk", dict(role="text-embed", model=model, app="strata-listory", priority="low",
                                               items=[dict(texts=[texts[i] for i in g]) for g in groups]))["ids"]  # fmt: skip
            for group, job in zip(groups, jobs, strict=True):
                while (row := call(f"/api/jobs/{job}?wait=30"))["status"] in ("queued", "running"):
                    pass
                if row["status"] != "done":
                    raise RuntimeError(f"embedding job {job} {row['status']}: {row.get('error')}")
                db.executemany(
                    "insert or replace into vector values (?,?)",
                    (
                        (keys[i], np.asarray(v, dtype=np.float16).tobytes())
                        for i, v in zip(group, row["result"]["vectors"], strict=True)
                    ),
                )
                db.commit()  # at once: a write left open while waiting on the next job would lock out another run
            say(f"  embedded {start + len(window)}/{len(todo)}")
        return np.stack(
            [
                np.frombuffer(db.execute("select v from vector where hash = ?", (k,)).fetchone()[0], dtype=np.float16)
                for k in keys
            ]
        )

    return embed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=ROOT / "data")
    parser.add_argument("--models", default="http://127.0.0.1:8366")
    parser.add_argument("--model", default="bge-m3")
    args = parser.parse_args()
    out = args.data / "recommend"
    out.mkdir(parents=True, exist_ok=True)
    build(args.data, out / "recs.sqlite", embedder(out / "vectors.sqlite", args.models, args.model))


if __name__ == "__main__":
    main()
