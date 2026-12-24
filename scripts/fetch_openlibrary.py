#!/usr/bin/env python3
"""Fetch a dated official Open Library snapshot with resumable transfers and checksums."""

import argparse
import hashlib
import json
import subprocess
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

KINDS = (
    "authors",
    "works",
    "ratings",
    "redirects",
    "deletes",
    "editions",
)  # what the identification index uses; wikidata, lists, covers and reading-log are skipped


def latest_snapshot():
    query = urllib.parse.urlencode(
        {"q": "identifier:ol_dump_*", "fl[]": "identifier", "sort[]": "identifier desc", "rows": 1, "output": "json"}
    )
    with urllib.request.urlopen("https://archive.org/advancedsearch.php?" + query, timeout=60) as response:
        return json.load(response)["response"]["docs"][0]["identifier"].removeprefix("ol_dump_")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", help="monthly snapshot date, e.g. 2026-10-31, or 'latest'")
    parser.add_argument(
        "--directory", type=Path, default=Path(__file__).resolve().parent.parent / "data/openlibrary/dumps"
    )
    args = parser.parse_args()
    if args.snapshot == "latest":
        args.snapshot = latest_snapshot()
        print("latest snapshot", args.snapshot, flush=True)
    if len(args.snapshot) != 10 or any(c not in "0123456789-" for c in args.snapshot):
        parser.error("expected YYYY-MM-DD snapshot date")
    identifier = "ol_dump_" + args.snapshot
    with urllib.request.urlopen("https://archive.org/metadata/" + identifier, timeout=60) as response:
        metadata = json.load(response)
    files = {f["name"]: f for f in metadata["files"]}
    args.directory.mkdir(parents=True, exist_ok=True)
    (args.directory / "snapshot.json").write_text(
        json.dumps(dict(identifier=identifier, files=metadata["files"]), indent=2)
    )

    def fetch(kind):
        name = f"ol_dump_{kind}_{args.snapshot}.txt.gz"
        info = files[name]
        target = args.directory / f"{kind}.txt.gz"
        partial = target.with_suffix(target.suffix + ".part")
        url = f"https://archive.org/download/{identifier}/{name}"

        def matches(path):
            if path.stat().st_size != int(info["size"]):
                return False
            digest = hashlib.sha1()
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b""):
                    digest.update(chunk)
            return digest.hexdigest() == info["sha1"]

        # archive.org replaces a snapshot's files now and then (a half-made dump published first): an earlier copy is fetched again
        verified = target.exists() and matches(target)
        if target.exists() and not verified:
            print(f"{kind}: the file has changed since it was downloaded, fetching it again", flush=True)
            target.unlink()
        # a partial download already as long as the file cannot be resumed: keep it only if it is the file
        if partial.exists() and partial.stat().st_size >= int(info["size"]) and not matches(partial):
            partial.unlink()
        if not verified:
            if not (partial.exists() and partial.stat().st_size == int(info["size"])):
                print(f"{kind}: downloading {info['size']} bytes", flush=True)
                subprocess.run(
                    [
                        "curl",
                        "--fail",
                        "--location",
                        "--silent",
                        "--show-error",
                        "--retry",
                        "8",
                        "--retry-delay",
                        "5",
                        "--connect-timeout",
                        "30",
                        "--continue-at",
                        "-",
                        "--output",
                        str(partial),
                        url,
                    ],
                    check=True,
                )
            if not matches(partial):
                partial.unlink()  # a resumed download of a file since replaced would never match
                raise ValueError(f"{kind}: size/checksum mismatch; removed, so the next run downloads it afresh")
            partial.replace(target)
        (args.directory / f"{kind}.download.json").write_text(
            json.dumps(
                dict(url_effective=url, bytes=int(info["size"]), sha1=info["sha1"], snapshot=args.snapshot), indent=2
            )
        )
        print(f"{kind}: checksum verified", flush=True)

    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(fetch, KINDS))


if __name__ == "__main__":
    main()
