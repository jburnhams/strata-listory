# Listening history and recommendations

Two screens:

- **Tick off**: what you have probably read. Widely read books near your marks, then what you have not ticked by your authors, search (star an author, open their list, tick), your shelf, and the history.
- **Discover**: something new. Only authors you have not marked or own, one book each, popularity held against a book and no theme taking the page over.
- **To get**: books tapped "To get" (they leave Discover and drop off again once the library holds them), and what your known authors wrote that you do not own.

Marks are favourite, read, like, okay, dislike, want to read and not interested.

## Parts

- Marks: `listory.taste_mark`. A change closes the old row, so it is a history.
- Index: `data/recommend/recs.sqlite`, built offline; the server reads only this.
- Audible's "listeners also chose" list: asked for when a book is favourited, liked or wanted, kept in `data/recommend/sims.sqlite`.
- Ranking: `src/app/recommend/rank.py` (weights at the top; first guesses until there are enough ratings to test them).

## Building the index

```bash
python scripts/fetch_ratings.py                    # about 13 GB into data/ratings, resumable
uv run --group model python scripts/build_recommendations.py
```

A full build takes some hours and can be stopped and run again: it carries on where it stopped, starting the unfinished parts again by itself if the catalogue or its inputs have changed (delete `data/recommend/work/` and `recs.building` to force that, for example after fetching new rating sets). Needs the Audible index, the Open Library dumps and identify index (for LibraryThing), and the strata-models service (embeddings, role `text-embed`; kept in `data/recommend/vectors.sqlite`). The `meta` table of `recs.sqlite` records how many likes each set contributed.

## Rating sources

All are matched to Audible books by title and first author. None is redistributed: downloads and everything built from them stay in `data/`.

| Set | What it is | Terms |
| --- | --- | --- |
| [UCSD Goodreads Book Graph](https://cseweb.ucsd.edu/~jmcauley/datasets/goodreads.html) | 229M shelf entries, late 2017 | "academic use only", no redistribution or commercial use; used privately here by the owner's decision (2026-12-28) |
| [Amazon Reviews 2023, Books](https://amazon-reviews-2023.github.io/) | 29.5M ratings to 2023 | none stated |
| [goodbooks-10k](https://github.com/zygmuntz/goodbooks-10k) | 6M ratings | CC BY-SA 4.0 |
| [Book-Crossing](https://grouplens.org/datasets/book-crossing/) | 1.1M ratings, 2004 (from the web archive's copy) | none stated |
| [LibraryThing](https://cseweb.ucsd.edu/~jmcauley/datasets.html) | about 1M reviews; books are numbered, named through Open Library | none stated |

Hardcover is not used for this: its terms on other readers' data could not be read.
