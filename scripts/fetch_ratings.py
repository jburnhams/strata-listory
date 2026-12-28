#!/usr/bin/env python3
"""Fetch the public book-rating sets used by recommendations into <directory> (resumable). Sources and terms: docs/recommendations.md."""

import argparse
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

UCSD = "https://mcauleylab.ucsd.edu/public_datasets/"
GOODBOOKS = "https://raw.githubusercontent.com/zygmuntz/goodbooks-10k/master/"
FILES = {
    **{f"goodbooks/{n}": GOODBOOKS + n for n in ("books.csv", "ratings.csv", "to_read.csv")},
    **{
        f"goodreads/{n}": UCSD + "gdrive/goodreads/" + n
        for n in (
            "goodreads_interactions.csv",
            "book_id_map.csv",
            "goodreads_books.json.gz",
            "goodreads_book_works.json.gz",
            "goodreads_book_authors.json.gz",
        )
    },
    "amazon/Books.csv.gz": UCSD + "data/amazon_2023/benchmark/0core/rating_only/Books.csv.gz",
    "amazon/meta_Books.jsonl.gz": UCSD + "data/amazon_2023/raw/meta_categories/meta_Books.jsonl.gz",
    "librarything/lthing_data.tar.gz": UCSD + "data/librarything/lthing_data.tar.gz",
    "bookcrossing/BX-CSV-Dump.zip": "https://web.archive.org/web/2023id_/http://www2.informatik.uni-freiburg.de/~cziegler/BX/BX-CSV-Dump.zip",  # the authors' server is gone
}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=Path(__file__).resolve().parent.parent / "data/ratings")
    root = parser.parse_args().directory

    def fetch(item: tuple[str, str]) -> str:
        name, url = item
        target = root / name
        if target.exists():
            return f"have {name}"
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(target.name + ".part")
        code = subprocess.run(["curl", "-fsSL", "--retry", "5", "-C", "-", "-o", str(partial), url]).returncode
        if code:
            return f"FAILED {name} (curl {code})"
        partial.rename(target)
        return f"got {name}"

    failed = 0
    with ThreadPoolExecutor(4) as pool:
        for line in pool.map(fetch, FILES.items()):
            print(line, flush=True)
            failed += line.startswith("FAILED")
    if failed:
        raise SystemExit(f"{failed} downloads failed; run again to carry on")


if __name__ == "__main__":
    main()
