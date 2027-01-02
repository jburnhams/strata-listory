"""The recommendation build and ranking, on an invented catalogue and invented readers."""

import gzip
import io
import json
import sqlite3
import tarfile
import zipfile
from types import SimpleNamespace
from typing import cast

import numpy as np
import pytest
from sqlalchemy.orm import Session

from app.recommend import api, audiblesims, build, catalogue, marks, rank, reviews, sources

# (asin, title, author, series, position)
BOOKS = [
    ("A1", "Salt Roads", "Mara Quill", "", ""),
    ("A2", "Glass Orchard", "Ines Varga", "Orchard", "1"),
    ("A3", "Glass Harvest", "Ines Varga", "Orchard", "2"),
    ("A4", "Iron Lake", "Tomas Reed", "", ""),
    ("A5", "Paper Moon Garden", "Lena Hart", "", ""),
]


def audible(folder):
    folder.mkdir(parents=True)
    index = sqlite3.connect(folder / "index.sqlite")
    index.execute("create table book (asin, region, title, series, series_pos, ratings, language, abridged)")
    index.execute("create table credit (asin, region, role, name)")
    raw = sqlite3.connect(folder / "audible.sqlite")
    raw.execute("create table product (asin, region, raw)")
    for n, (asin, title, author, series, pos) in enumerate(BOOKS):
        index.execute(
            "insert into book values (?,?,?,?,?,?,?,?)", (asin, "uk", title, series, pos, 100 - n, "english", None)
        )
        index.execute("insert into credit values (?,?,?,?)", (asin, "uk", "Author", author))
        product = dict(
            publisher_summary=f"<p>About {title}</p>",
            category_ladders=[dict(ladder=[dict(name="Crime" if n % 2 else "Nature")])],
            rating=dict(overall_distribution=dict(average_rating=4.5, num_ratings=100)),
        )
        raw.execute("insert into product values (?,?,?)", (asin, "uk", json.dumps(product)))
    index.commit()
    raw.commit()


def gz(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt") as f:
        f.write(text)


def ratings(data):
    """Four readers who like Salt Roads and Glass Orchard, spread over every set."""
    root = data / "ratings"
    (root / "goodbooks").mkdir(parents=True)
    (root / "goodbooks/books.csv").write_text(
        'book_id,title,original_title,authors\n1,Salt Roads,,Mara Quill\n2,"Glass Orchard (Orchard, #1)",,Ines Varga\n'
    )
    rows = "".join(f"{u},{b},5\n" for u in (1, 2) for b in (1, 2))
    (root / "goodbooks/ratings.csv").write_text("user_id,book_id,rating\n" + rows)

    gr = root / "goodreads"
    gz(
        gr / "goodreads_book_authors.json.gz",
        "".join(
            json.dumps(dict(author_id=i, name=n)) + "\n"
            for i, n in (("1", "Mara Quill"), ("2", "Ines Varga"), ("3", "Tomas Reed"))
        ),
    )
    gz(
        gr / "goodreads_books.json.gz",
        "".join(
            json.dumps(dict(book_id=str(e), work_id=str(e + 100), title=t, authors=[dict(author_id=a)])) + "\n"
            for e, t, a in ((10, "Salt Roads", "1"), (20, "Glass Orchard", "2"), (40, "Iron Lake", "3"))
        ),
    )
    (gr / "book_id_map.csv").write_text("book_id_csv,book_id\n0,10\n1,20\n2,40\n")
    (gr / "goodreads_interactions.csv").write_text(
        "user_id,book_id,is_read,rating,is_reviewed\n"
        + "".join(f"{u},{b},1,5,0\n" for u in (7, 8) for b in (0, 1))
        + "9,2,1,2,0\n"
    )

    az = root / "amazon"
    gz(
        az / "meta_Books.jsonl.gz",
        "".join(
            json.dumps(dict(parent_asin=a, title=t, author=dict(name=n))) + "\n"
            for a, t, n in (("P1", "Salt Roads", "Mara Quill"), ("P4", "Iron Lake", "Tomas Reed"))
        ),
    )
    gz(az / "Books.csv.gz", "user_id,parent_asin,rating,timestamp\nx,P1,5.0,0\nx,P4,4.0,0\ny,P1,1.0,0\n")

    (root / "bookcrossing").mkdir()
    with zipfile.ZipFile(root / "bookcrossing/BX-CSV-Dump.zip", "w") as z:
        z.writestr(
            "BX-Books.csv",
            '"ISBN";"Book-Title";"Book-Author"\n"1";"Salt Roads";"Mara Quill"\n"2";"Glass Orchard";"Ines Varga"\n',
        )
        z.writestr("BX-Book-Ratings.csv", '"User-ID";"ISBN";"Book-Rating"\n"5";"1";"9"\n"5";"2";"8"\n"6";"1";"0"\n')

    lt = root / "librarything"
    lt.mkdir(parents=True)
    reviews = "reviews = {}\n" + "".join(
        f"reviews[('{w}', 'ann')] = {{'comment': 'x', 'stars': 4.5}}\n" for w in (501, 502)
    )
    with tarfile.open(lt / "lthing_data.tar.gz", "w:gz") as tar:
        member = tarfile.TarInfo("lthing_data/reviews.txt")
        member.size = len(reviews)
        tar.addfile(member, io.BytesIO(reviews.encode()))
    ol = data / "openlibrary"
    gz(
        ol / "dumps/editions.txt.gz",
        "".join(
            f'/type/edition\t{{"identifiers": {{"librarything": ["{n}"]}}, "works": [{{"key": "/works/OL{n}W"}}]}}\n'
            for n in (501, 502)
        ),
    )
    db = sqlite3.connect(ol / "identify.sqlite")
    db.executescript(
        "create table works(key, title); create table authors(key, name); create table work_authors(work, author);"
    )
    for n, title, author in ((501, "Salt Roads", "Mara Quill"), (502, "Glass Orchard", "Ines Varga")):
        db.execute("insert into works values (?,?)", (f"/works/OL{n}W", title))
        db.execute("insert into authors values (?,?)", (f"a{n}", author))
        db.execute("insert into work_authors values (?,?)", (f"/works/OL{n}W", f"a{n}"))
    db.commit()


def embed(texts):
    # Iron Lake reads like Salt Roads; the rest are unalike
    return np.array([[1, 0.1 * i, 0] if ("Salt" in t or "Iron" in t) else [0, 1, 0.1 * i] for i, t in enumerate(texts)])


@pytest.fixture
def recs(tmp_path, monkeypatch):
    audible(tmp_path / "audible")
    ratings(tmp_path)
    monkeypatch.setattr(build, "MIN_LIKERS", 2)
    monkeypatch.setattr(build, "KEEP", 3)
    monkeypatch.setattr(build, "THEMES", 2)
    monkeypatch.setattr(build, "SHRINK", 1.0)
    build.build(tmp_path, tmp_path / "recommend/recs.sqlite", embed)
    db = rank.connect(str(tmp_path / "recommend/recs.sqlite"))
    yield db
    db.close()


SALT = rank.Mark("book", "salt roads", "mara quill", "like")


def test_readers_of_one_book_are_offered_what_else_they_liked(recs):
    books = rank.suggest(recs, [SALT], {}, {"mara quill"}, set())
    assert books[0]["title"] == "Glass Orchard" and books[0]["because"][0]["seed"] == "Salt Roads"
    assert "also" in books[0]["because"][0]["routes"]
    assert "mara quill" not in {b["author_key"] for b in books}
    stats = json.loads(recs.execute("select value from meta where key = 'sources'").fetchone()[0])
    assert all(stats[name]["likes"] for name in ("goodreads", "amazon", "goodbooks", "bookcrossing", "librarything"))


def test_a_favourite_author_leads_to_others_and_marked_or_owned_books_are_left_out(recs):
    favourite = rank.Mark("author", "", "mara quill", "favourite")
    assert rank.suggest(recs, [favourite], {}, {"mara quill"}, set())[0]["author_key"] == "ines varga"
    owned = {("glass orchard", "ines varga")}
    assert all(b["title"] != "Glass Orchard" for b in rank.suggest(recs, [favourite], {}, set(), owned))
    hidden = rank.Mark("book", "glass orchard", "ines varga", "not_interested")
    assert all(b["title"] != "Glass Orchard" for b in rank.suggest(recs, [SALT, hidden], {}, set(), set()))


def test_a_dislike_counts_against_and_audibles_list_counts_for(recs):
    disliked = rank.Mark("book", "salt roads", "mara quill", "dislike")
    assert rank.suggest(recs, [disliked], {}, set(), set()) == []
    seed = rank.book_id(recs, ("salt roads", "mara quill"))
    garden = rank.book_id(recs, ("paper moon garden", "lena hart"))
    books = rank.suggest(recs, [SALT], {seed: [garden]}, set(), set())
    assert "audible" in next(b for b in books if b["id"] == garden)["because"][0]["routes"]


def test_the_obvious_screen_keeps_known_authors_and_exploring_does_not(recs):
    known = {"ines varga", "mara quill"}
    assert all(b["author_key"] not in known for b in rank.suggest(recs, [SALT], {}, known, set()))
    obvious = rank.suggest(recs, [SALT], {}, known, set(), "obvious")
    assert obvious[0]["title"] == "Glass Orchard"


def test_a_later_book_in_a_series_says_where_to_start(recs):
    third = rank.card(recs, rank.book_id(recs, ("glass harvest", "ines varga")))
    assert rank.series_start(recs, third) == "Glass Orchard"
    first = rank.series_start_book(recs, third)
    assert first is not None and first["asin"] == "A2" and first["title_key"] == "glass orchard"
    assert rank.series_start_book(recs, first) is None
    standalone = rank.card(recs, rank.book_id(recs, ("salt roads", "mara quill")))
    assert rank.series_start_book(recs, standalone) is None
    books = rank.suggest(recs, [SALT], {}, set(), set(), "obvious")
    harvest = next(b for b in books if b["title"] == "Glass Harvest")
    assert harvest["start_with"] == "Glass Orchard" and harvest["start_with_book"]["asin"] == "A2"


def test_a_stopped_build_carries_on_from_the_kept_likes_and_blocks(tmp_path, monkeypatch):
    audible(tmp_path / "audible")
    ratings(tmp_path)
    monkeypatch.setattr(build, "MIN_LIKERS", 2)
    out = tmp_path / "recommend/recs.sqlite"

    def stopped(texts):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        build.build(tmp_path, out, stopped)

    def not_again(*a):
        raise AssertionError("a kept set was read again")

    monkeypatch.setattr(sources, "SOURCES", dict.fromkeys(sources.SOURCES, not_again))
    monkeypatch.setattr(sources, "librarything", not_again)
    build.build(tmp_path, out, embed)
    db = rank.connect(str(out))
    pairs = [tuple(p) for p in db.execute("select book, other from also")]
    assert len(pairs) == len(set(pairs)) > 0
    db.close()


def test_search_finds_books_and_authors_by_the_start_of_words(recs):
    found = rank.search(recs, "glas orch")
    assert [b["title"] for b in found["books"]] == ["Glass Orchard", "Glass Harvest"]  # the series name matches too
    assert rank.search(recs, "quill")["authors"] == [dict(author_key="mara quill", name="Mara Quill")]
    assert rank.search(recs, " ") == dict(books=[], authors=[])


def test_audibles_list_is_asked_once_then_read_from_disk_and_matched(recs, tmp_path):
    asked = []

    def request(url):
        asked.append(url)
        return dict(
            similar_products=[
                dict(asin="zz", title="Iron Lake", authors=[dict(name="Tomas Reed")]),
                dict(asin="A1", title="Salt Roads", authors=[dict(name="Mara Quill")]),
            ]
        )

    missing = audiblesims.Sims(tmp_path / "missing.sqlite", request)
    assert missing.stored("A1", "uk") is None
    assert missing.stored_many([("A1", "uk")]) == {}
    assert not missing.path.exists()

    empty = tmp_path / "empty.sqlite"
    sqlite3.connect(empty).close()
    assert audiblesims.Sims(empty, request).stored_many([("A1", "uk")]) == {}

    store = audiblesims.Sims(tmp_path / "sims.sqlite", request)
    items = store.fetch("A1", "uk")
    assert store.fetch("A1", "uk") == items and len(asked) == 1 and store.stored("A2", "uk") is None
    assert store.stored_many([("A1", "uk"), ("A2", "uk")]) == {("A1", "uk"): items}
    assert store.stored_many([]) == {}
    assert audiblesims.resolve(recs, items, "mara quill") == [rank.book_id(recs, ("iron lake", "tomas reed"))]


def test_goodreads_rows_are_filtered_without_awk(tmp_path, monkeypatch):
    monkeypatch.setattr(sources.shutil, "which", lambda name: None)
    rows = tmp_path / "rows.csv"
    rows.write_text("user_id,book_id,is_read,rating,is_reviewed\n1,2,1,5,0\n1,3,1,3,0\n")
    sources._liked_rows(rows, tmp_path / "liked")
    assert (tmp_path / "liked").read_text() == "1 2\n"


def test_a_book_is_found_by_its_title_before_the_subtitle():
    cat = catalogue.Catalogue()
    cat.add(
        catalogue.Book(
            0,
            "A1",
            "uk",
            "Salt Roads",
            "salt roads",
            ["Mara Quill"],
            ["mara quill"],
            "",
            "",
            1,
            keys=catalogue.keys_for("Salt Roads", ["Mara Quill"]),
        )
    )
    assert cat.match("Salt Roads: A Novel", "Quill, Mara") == 0 and cat.match("Other", "Mara Quill") is None


def test_an_authors_books_are_listed_series_in_order(recs):
    assert [b["title"] for b in rank.by_author(recs, "ines varga")] == ["Glass Orchard", "Glass Harvest"]
    assert rank.by_author(recs, "nobody") == []


def test_volumes_stay_apart_and_two_namings_of_one_work_do_not(tmp_path):
    folder = tmp_path / "audible"
    audible(folder)
    index = sqlite3.connect(folder / "index.sqlite")
    for asin, region, title in (
        ("V1", "uk", "Chronicles: Volume One"),
        ("V2", "uk", "Chronicles: Volume Two"),
        ("S2", "us", "Salt Roads: A Novel"),
    ):
        author = "Mara Quill"
        index.execute("insert into book values (?,?,?,?,?,?,?,?)", (asin, region, title, "", "", 1, "english", None))
        index.execute("insert into credit values (?,?,?,?)", (asin, region, "Author", author))
    index.commit()
    cat = catalogue.load(folder)
    assert [b.asin for b in cat.books if b.title.startswith(("Chron", "Salt"))] == ["A1", "V1", "V2"]


def test_a_shelf_title_finds_its_subtitled_book_but_never_another_volume(recs):
    assert rank.find(recs, "Salt Roads", "mara quill") == rank.book_id(recs, ("salt roads", "mara quill"))
    assert rank.find(recs, "Salt Roads: Volume Two", "mara quill") is None
    db = sqlite3.connect(":memory:")
    db.execute("create table book (id, title, title_key, author_key, likers, ratings)")
    db.execute("insert into book values (4, 'Tides: A Novel', 'tides a novel', 'mara quill', 1, 1)")
    assert rank.find(db, "Tides", "mara quill") == 4


def test_an_unfinished_index_from_other_inputs_is_started_again(tmp_path):
    part = tmp_path / "recs.building"
    build.start(part, "one")
    db = sqlite3.connect(part)
    db.execute("create table meta (key text primary key, value text)")
    db.execute("insert into meta values ('inputs', 'one')")
    db.commit()
    db.close()
    build.start(part, "one")
    assert part.exists()
    build.start(part, "two")
    assert not part.exists()


def test_no_reader_of_any_known_book_is_an_empty_matrix():
    assert build.liked_matrix([], 3).shape == (0, 3)


def test_the_list_to_get_drops_what_the_library_holds_and_the_authors_list_includes_shelf_authors(recs, monkeypatch):
    def mark(title, author, name):
        return SimpleNamespace(subject="book", title_key=title, author_key=author, mark=name, author="")

    def shelf_of(items):
        return lambda s, *, kinds=("book",): [i for i in items if i.kind in kinds]

    rows = [mark("glass orchard", "ines varga", "want"), mark("iron lake", "tomas reed", "want")]
    monkeypatch.setattr(api, "index", lambda: rank.connect(recs.execute("pragma database_list").fetchone()[2]))
    monkeypatch.setattr(api.marks, "active", lambda s: rows)
    monkeypatch.setattr(
        api.marks, "shelf", shelf_of([marks.ShelfItem(own_titles=("Iron Lake",), authors=("Tomas Reed",))])
    )
    s = cast(Session, None)
    assert [b["title"] for b in api.to_get(s)] == ["Glass Orchard"]
    rows.append(mark("glass harvest", "ines varga", "dislike"))
    assert api.to_get_by_authors(s=s) == []  # Ines Varga is disliked and unstarred, Tomas Reed's one book is owned
    monkeypatch.setattr(
        api.marks, "shelf", shelf_of([marks.ShelfItem(own_titles=("Salt Roads",), authors=("Mara Quill",))])
    )
    rows[:] = [mark("iron lake", "tomas reed", "want")]
    assert api.to_get_by_authors(s=s) == []
    monkeypatch.setattr(
        api.marks, "shelf", shelf_of([marks.ShelfItem(own_titles=("Glass Orchard",), authors=("Ines Varga",))])
    )
    assert [b["title"] for a in api.to_get_by_authors(s=s) for b in a["books"]] == ["Glass Harvest"]


def _copy_recs_db(recs, tmp_path):
    path = tmp_path / "recs.sqlite"
    dst = sqlite3.connect(path)
    recs.backup(dst)
    dst.close()
    return path


def test_shelf_matching_handles_narrators_variants_asins_umbrella_works_and_non_books(recs, tmp_path, monkeypatch):
    path = _copy_recs_db(recs, tmp_path)
    db = sqlite3.connect(path)
    next_id = db.execute("select max(id) from book").fetchone()[0] + 1
    extra = [
        # Two editions of one translated book (one indexed under translator)
        (
            next_id,
            "A10",
            "uk",
            "Quiet Sea",
            "quiet sea",
            "adrian west translator",
            json.dumps(["Adrian West - translator", "Nora Hale"]),
            "",
            "",
            4.5,
            500,
            10,
            1,
        ),
        (
            next_id + 1,
            "A11",
            "us",
            "Quiet Sea",
            "quiet sea",
            "nora hale",
            json.dumps(["Nora Hale"]),
            "",
            "",
            4.4,
            100,
            5,
            1,
        ),
        (
            next_id + 2,
            "A12",
            "uk",
            "Harbour Dusk",
            "harbour dusk",
            "nora hale",
            json.dumps(["Nora Hale"]),
            "",
            "",
            4.3,
            200,
            8,
            1,
        ),
        # Umbrella work books sharing the same title_main ("rumpole")
        (
            next_id + 3,
            "R1",
            "uk",
            "Rumpole: One",
            "rumpole one",
            "john mortimer",
            json.dumps(["John Mortimer"]),
            "",
            "",
            4.2,
            100,
            1,
            1,
        ),
        (
            next_id + 4,
            "R2",
            "uk",
            "Rumpole: Two",
            "rumpole two",
            "john mortimer",
            json.dumps(["John Mortimer"]),
            "",
            "",
            4.2,
            90,
            1,
            1,
        ),
        (
            next_id + 5,
            "R3",
            "uk",
            "Rumpole: Three",
            "rumpole three",
            "john mortimer",
            json.dumps(["John Mortimer"]),
            "",
            "",
            4.2,
            80,
            1,
            1,
        ),
    ]
    db.executemany("insert into book values (?,?,?,?,?,?,?,?,?,?,?,?,?)", extra)
    db.commit()
    db.close()

    def mark(title, author, name, subject="book"):
        return SimpleNamespace(subject=subject, title_key=title, author_key=author, mark=name, author="")

    def shelf_of(items):
        return lambda s, *, kinds=("book",): [i for i in items if i.kind in kinds]

    s = cast(Session, None)
    monkeypatch.setattr(api, "index", lambda: rank.connect(str(path)))
    items = [
        # Narrator at index 0; co-author match must not leak narrator into to_get_by_authors
        marks.ShelfItem(own_titles=("Glass Orchard",), authors=("Boyd Gaines", "Ines Varga")),
        # English own_title + parenthetical tag + foreign work_title
        marks.ShelfItem(
            own_titles=("Iron Lake (Unabridged)",),
            work_titles=("Lago di Ferro",),
            authors=("Tomas Reed",),
        ),
        # Direct ASIN matches translator-keyed edition; work_asins unions US edition too
        marks.ShelfItem(
            own_titles=("Quiet Sea",),
            authors=("Nora Hale",),
            direct_asins=("A10",),
            work_asins=("A10", "A11"),
        ),
        # Broad umbrella work: must only suppress exact own_title match (R1), leaving R2 & R3
        marks.ShelfItem(
            own_titles=("Rumpole: One (Unabridged)",),
            work_titles=("Rumpole",),
            authors=("John Mortimer",),
            work_asins=("R1", "R2", "R3"),
        ),
        # Play suppresses ownership in to_get/by_authors/missed without entering shelf_to_rate or adding author
        marks.ShelfItem(kind="play", own_titles=("Paper Moon Garden",), authors=("Lena Hart",)),
        # Unmatched book falls back cleanly to primary title/author, ignoring non-author placeholders
        marks.ShelfItem(own_titles=("Unindexed Book",), authors=("Album Artist",)),
    ]
    monkeypatch.setattr(api.marks, "shelf", shelf_of(items))
    marks_rows = [
        mark("glass orchard", "ines varga", "want"),
        mark("iron lake", "tomas reed", "want"),
        mark("quiet sea", "adrian west translator", "want"),
        mark("quiet sea", "nora hale", "want"),
        mark("paper moon garden", "lena hart", "want"),
        mark("rumpole two", "john mortimer", "want"),
    ]
    monkeypatch.setattr(api.marks, "active", lambda s: marks_rows)

    # All owned items (incl. both Quiet Sea editions and play Paper Moon Garden) dropped; Rumpole: Two kept
    assert [b["title"] for b in api.to_get(s)] == ["Rumpole: Two"]

    # Narrator/translator/placeholder keys never leak; canonical co-author Nora Hale included; play author Lena Hart omitted
    by_author = {a["author_key"]: [b["title"] for b in a["books"]] for a in api.to_get_by_authors(s=s)}
    assert "boyd gaines" not in by_author
    assert "adrian west translator" not in by_author
    assert "album artist" not in by_author
    assert "lena hart" not in by_author
    assert by_author["nora hale"] == ["Harbour Dusk"]
    assert by_author["ines varga"] == ["Glass Harvest"]
    assert by_author["john mortimer"] == ["Rumpole: Two", "Rumpole: Three"]

    # shelf_to_rate only includes books (not play), skips Quiet Sea when either edition is marked, and deduplicates editions
    marks_rows[:] = [mark("quiet sea", "nora hale", "read")]
    shelf_cards = api.shelf_to_rate(limit=40, s=s)["books"]
    assert {b["title"] for b in shelf_cards} == {"Glass Orchard", "Iron Lake", "Rumpole: One"}
    marks_rows.clear()
    shelf_cards_unmarked = api.shelf_to_rate(limit=40, s=s)["books"]
    assert [b["title"] for b in shelf_cards_unmarked].count("Quiet Sea") == 1
    assert "Paper Moon Garden" not in {b["title"] for b in shelf_cards_unmarked}

    # Umbrella work with no exact own_title match suppresses none of the three Rumpole books
    monkeypatch.setattr(
        api.marks,
        "shelf",
        shelf_of(
            [
                marks.ShelfItem(
                    own_titles=("Rumpole à la Carte",),
                    work_titles=("Rumpole",),
                    authors=("John Mortimer",),
                    work_asins=("R1", "R2", "R3"),
                )
            ]
        ),
    )
    marks_rows[:] = [mark("", "john mortimer", "favourite", subject="author")]
    assert [b["title"] for a in api.missed(s=s) for b in a["books"]] == [
        "Rumpole: One",
        "Rumpole: Two",
        "Rumpole: Three",
    ]

    # Pure helper edge cases (including rejecting role-labelled credits and placeholders)
    assert marks.author_keys("") == []
    assert marks.author_keys("Adrian West - translator") == ["adrian west"]
    assert marks.author_keys("Benjamin Labatut, Adrian West - translator") == ["benjamin labatut", "adrian west"]
    assert marks.author_keys("Salt, read by Ada Penn") == ["salt"]
    assert marks.author_keys("Narrated by Ada Penn") == []
    assert marks.author_keys("Read by Ada Penn") == []
    assert marks.author_keys("Performed by Full Cast") == []
    assert marks.author_keys("Ada Penn (translator)") == []
    assert marks.author_keys("Various Artists") == []
    assert marks.title_variants("") == []
    assert marks.title_variants("The Black Echo (Harry Bosch)") == ["The Black Echo (Harry Bosch)", "The Black Echo"]
    assert marks.is_author_name("Mara Quill") is True
    assert marks.is_author_name("Adrian West - translator") is False
    assert marks.is_author_name("A Full Cast") is False

    # suggestions(style="explore") excludes book authors from known, not non-book (play) authors
    monkeypatch.setattr(api, "sims_store", lambda: audiblesims.Sims(tmp_path / "sims.sqlite"))
    marks_rows[:] = [mark("salt roads", "mara quill", "like")]
    monkeypatch.setattr(
        api.marks,
        "shelf",
        shelf_of([marks.ShelfItem(kind="play", own_titles=("Glass Orchard",), authors=("Ines Varga",))]),
    )
    explore_play = [b["title"] for b in api.suggestions(style="explore", s=s)["books"]]
    assert "Glass Orchard" not in explore_play
    assert "Glass Harvest" in explore_play
    monkeypatch.setattr(
        api.marks,
        "shelf",
        shelf_of([marks.ShelfItem(kind="book", own_titles=("Glass Orchard",), authors=("Ines Varga",))]),
    )
    explore_book = [b["title"] for b in api.suggestions(style="explore", s=s)["books"]]
    assert "Glass Harvest" not in explore_book


def test_book_detail_merges_recs_audible_copies_and_mark_fallbacks(recs, tmp_path, monkeypatch):
    recs_dir = tmp_path / "rec"
    recs_dir.mkdir()
    recs_path = _copy_recs_db(recs, recs_dir)
    aud_path = tmp_path / "audible.sqlite"
    aud = sqlite3.connect(aud_path)
    aud.execute(
        "create table product (asin text, region text, subtitle text, runtime_min integer, release_date text, publisher text, raw)"
    )
    aud.execute(
        "insert into product values (?,?,?,?,?,?,?)",
        (
            "A1",
            "uk",
            "Book One Sub",
            480,
            "2021-03-10",
            "Quill Press",
            json.dumps(
                dict(
                    product_images={"500": "https://img/audible.jpg"},
                    publisher_summary="<p>Audible synopsis</p>",
                    narrators=[{"name": "Ada Penn"}],
                )
            ),
        ),
    )
    aud.execute(
        "insert into product values (?,?,?,?,?,?,?)",
        (
            "FALLBACK1",
            "uk",
            "",
            0,
            "",
            "",
            json.dumps(dict(product_images={"500": "https://img/fallback.jpg"})),
        ),
    )
    aud.commit()
    aud.close()

    monkeypatch.setattr(api, "folder", lambda: recs_dir)
    monkeypatch.setattr(api, "index", lambda: rank.connect(str(recs_path)))
    monkeypatch.setattr(api, "audible_db", lambda: rank.connect(str(aud_path)))
    s = cast(Session, None)

    # 1. Owned and indexed: local cover wins over Audible; Audible synopsis wins over enrichment.
    copy = dict(listen_id=10, label="Salt Roads", status="identified", minutes=480, files=[])
    monkeypatch.setattr(
        api.marks,
        "book_copies",
        lambda *a, **kw: dict(
            cover_url="/covers/local.jpg",
            synopsis="Enrichment synopsis",
            synopsis_source="Hardcover",
            reviews=[],
            copies=[copy],
            fallback_asins=["FALLBACK1"],
        ),
    )
    d1 = api.book_detail("salt roads", "mara quill", s=s)
    assert d1["title"] == "Salt Roads"
    assert d1["subtitle"] == "Book One Sub"
    assert d1["authors"] == ["Mara Quill"]
    assert d1["narrators"] == ["Ada Penn"]
    assert d1["runtime_minutes"] == 480
    assert d1["release_date"] == "2021-03-10"
    assert d1["publisher"] == "Quill Press"
    assert d1["cover_url"] == "/covers/local.jpg"
    assert d1["synopsis"] == "Audible synopsis"
    assert d1["synopsis_source"] == "Audible"
    assert d1["copies"] == [copy]

    # 2. Fallback ASIN feeds Audible lookup; Audible cover used when local is empty; enrichment synopsis kept when Audible has none.
    monkeypatch.setattr(
        api.marks,
        "book_copies",
        lambda *a, **kw: dict(
            cover_url="",
            synopsis="Enrichment synopsis",
            synopsis_source="Hardcover",
            reviews=[],
            copies=[],
            fallback_asins=["FALLBACK1"],
        ),
    )
    monkeypatch.setattr(api.marks, "active", lambda s: [])
    d2 = api.book_detail("unindexed book", "some author", s=s)
    assert d2["asin"] == "FALLBACK1"
    assert d2["cover_url"] == "https://img/fallback.jpg"
    assert d2["synopsis"] == "Enrichment synopsis"
    assert d2["synopsis_source"] == "Hardcover"
    assert d2["title"] == "unindexed book"
    assert d2["authors"] == []

    # 3. Missing recs.sqlite and audible.sqlite: falls back to TasteMark title and author.
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    monkeypatch.setattr(api, "folder", lambda: empty_dir)
    monkeypatch.setattr(api, "audible_db", lambda: None)
    monkeypatch.setattr(
        api.marks,
        "book_copies",
        lambda *a, **kw: dict(cover_url="", synopsis="", synopsis_source="", reviews=[], copies=[], fallback_asins=[]),
    )
    monkeypatch.setattr(
        api.marks,
        "active",
        lambda s: [
            SimpleNamespace(
                subject="book",
                title_key="lost harbour",
                author_key="sam cole",
                mark="potential",
                title="Lost Harbour",
                author="Sam Cole",
                asin="",
            )
        ],
    )
    d3 = api.book_detail("lost harbour", "sam cole", s=s)
    assert d3["title"] == "Lost Harbour"
    assert d3["authors"] == ["Sam Cole"]
    assert d3["cover_url"] == ""
    assert d3["synopsis"] == ""
    assert d3["copies"] == []


def test_score_for_books_ranks_neighbors_and_avoids_self_boosting(recs):
    salt_id = rank.book_id(recs, ("salt roads", "mara quill"))
    orchard_id = rank.book_id(recs, ("glass orchard", "ines varga"))
    harvest_id = rank.book_id(recs, ("glass harvest", "ines varga"))
    assert salt_id is not None and orchard_id is not None and harvest_id is not None

    assert rank.score_for_books(recs, [], {}, [salt_id]) == {}
    assert rank.score_for_books(recs, [SALT], {}, []) == {}

    # A liked book boosts its author's OTHER book (Glass Harvest) via own_author affinity
    # while seed_author_contrib suppresses self-boosting on Glass Orchard itself.
    same_author = rank.score_for_books(
        recs,
        [rank.Mark("book", "glass orchard", "ines varga", "like")],
        {},
        [orchard_id, harvest_id],
    )
    assert harvest_id in same_author and same_author[harvest_id] > 0
    assert orchard_id not in same_author

    # Explicitly disliked books never receive positive author_bonus from a liked sibling book.
    with_dislike = rank.score_for_books(
        recs,
        [
            rank.Mark("book", "glass orchard", "ines varga", "like"),
            rank.Mark("book", "glass harvest", "ines varga", "dislike"),
        ],
        {},
        [orchard_id, harvest_id],
    )
    assert harvest_id not in with_dislike

    # A favourite author + neighbor mark (SALT) boost both books by Ines Varga.
    scores = rank.score_for_books(
        recs,
        [
            SALT,
            rank.Mark("book", "glass harvest", "ines varga", "want"),
            rank.Mark("author", "", "ines varga", "favourite"),
        ],
        {},
        [salt_id, orchard_id, harvest_id],
    )
    assert orchard_id in scores and harvest_id in scores
    assert scores[orchard_id] > 0 and scores[harvest_id] > 0

    only_want = rank.score_for_books(
        recs,
        [rank.Mark("book", "glass orchard", "ines varga", "want")],
        {},
        [orchard_id],
    )
    assert orchard_id not in only_want


def test_library_taste_matches_marks_asins_umbrella_works_scores_and_missing_index(recs, tmp_path, monkeypatch):
    recs_dir = tmp_path / "rec"
    recs_dir.mkdir()
    recs_path = _copy_recs_db(recs, recs_dir)
    db = sqlite3.connect(recs_path)
    next_id = db.execute("select max(id) from book").fetchone()[0] + 1
    db.executemany(
        "insert into book values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            (
                next_id,
                "R1",
                "uk",
                "Rumpole: One",
                "rumpole one",
                "john mortimer",
                json.dumps(["John Mortimer"]),
                "",
                "",
                4.2,
                100,
                1,
                1,
            ),
            (
                next_id + 1,
                "R2",
                "uk",
                "Rumpole: Two",
                "rumpole two",
                "john mortimer",
                json.dumps(["John Mortimer"]),
                "",
                "",
                4.2,
                90,
                1,
                1,
            ),
            (
                next_id + 2,
                "R3",
                "uk",
                "Rumpole: Three",
                "rumpole three",
                "john mortimer",
                json.dumps(["John Mortimer"]),
                "",
                "",
                4.2,
                80,
                1,
                1,
            ),
        ],
    )
    db.commit()
    db.close()

    sims_path = tmp_path / "sims.sqlite"
    monkeypatch.setattr(api, "folder", lambda: recs_dir)
    monkeypatch.setattr(api, "index", lambda: rank.connect(str(recs_path)))
    monkeypatch.setattr(api, "sims_store", lambda: audiblesims.Sims(sims_path))
    monkeypatch.setattr(api, "_enrichment_popularity", lambda s, lids: {99: 42} if 99 in lids else {})

    def mk(subject, tk, ak, mark_name, asin=""):
        return SimpleNamespace(subject=subject, title_key=tk, author_key=ak, mark=mark_name, asin=asin)

    marks_list = [
        mk("book", "salt roads", "mara quill", "like", asin="A1"),
        mk("book", "glass orchard", "ines varga", "want", asin="A2"),
        mk("author", "", "ines varga", "favourite"),
        mk("book", "rumpole two", "john mortimer", "want", asin="R2"),
        mk("book", "rumpole", "john mortimer", "like"),
    ]
    monkeypatch.setattr(api.marks, "active", lambda s: marks_list)
    monkeypatch.setattr(api, "_score_cache", None)
    score_calls = 0
    real_score_for_books = rank.score_for_books

    def counting_score_for_books(*args, **kwargs):
        nonlocal score_calls
        score_calls += 1
        return real_score_for_books(*args, **kwargs)

    monkeypatch.setattr(api.rank, "score_for_books", counting_score_for_books)
    items = [
        marks.ShelfItem(listen_id=1, own_titles=("Glass Orchard",), authors=("Ines Varga",), direct_asins=("A2",)),
        marks.ShelfItem(
            listen_id=2,
            own_titles=("Rumpole: One",),
            work_titles=("Rumpole",),
            authors=("John Mortimer",),
            work_asins=("R1", "R2", "R3"),
        ),
        marks.ShelfItem(listen_id=3, own_titles=("Iron Lake",), authors=("Tomas Reed",)),
    ]
    monkeypatch.setattr(api.marks, "shelf", lambda s, *, kinds=("book",), listen_ids=None: items)

    s = cast(Session, None)
    assert api.library_taste(s, []) == {}
    got = api.library_taste(s, [1, 2, 3, 99])
    assert not sims_path.exists()
    assert score_calls == 1
    assert got[1].marks == ("want",)
    assert got[1].author_favourite is True
    assert got[1].popularity > 0
    assert got[1].rec_score is not None and got[1].rec_score > 0
    # Umbrella guard prevents R2's want mark AND bare-title "rumpole" mark from bleeding onto "Rumpole: One"
    assert got[2].marks == ()
    assert got[3].marks == ()
    assert got[3].popularity > 0
    assert got[99] == api.ListenTaste(marks=(), author_favourite=False, rec_score=None, popularity=42)
    # Second call with identical inputs hits _score_cache without rescoring
    assert api.library_taste(s, [1, 2, 3, 99]) == got
    assert score_calls == 1
    # Changing marks invalidates _score_cache
    marks_list.append(mk("book", "iron lake", "tomas reed", "like"))
    api.library_taste(s, [1, 2, 3, 99])
    assert score_calls == 2
    # Creating/touching sims.sqlite invalidates _score_cache
    audiblesims.Sims(sims_path)._db().close()
    api.library_taste(s, [1, 2, 3, 99])
    assert score_calls == 3

    # Without recs.sqlite, marks and enrichment popularity still work
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    monkeypatch.setattr(api, "folder", lambda: empty_dir)
    no_idx = api.library_taste(s, [1, 99])
    assert no_idx[1].marks == ("want",)
    assert no_idx[1].author_favourite is True
    assert no_idx[1].rec_score is None
    assert no_idx[99].popularity == 42


def test_potential_mark_has_zero_weight_and_hides_the_book_from_suggestions(recs):
    assert rank.MARK_WEIGHT["potential"] == 0.0
    potential = rank.Mark("book", "salt roads", "mara quill", "potential")
    assert rank.suggest(recs, [potential], {}, set(), set()) == []
    also_potential = rank.Mark("book", "glass orchard", "ines varga", "potential")
    assert all(b["title"] != "Glass Orchard" for b in rank.suggest(recs, [SALT, also_potential], {}, set(), set()))


def test_audible_detail_handles_plain_and_compressed_rows_and_fallbacks():
    import zlib

    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute(
        "create table product (asin text, region text, subtitle text, runtime_min integer, release_date text, publisher text, raw)"
    )
    plain = dict(
        product_images={"500": "https://img/500.jpg"},
        publisher_summary="<p>About &amp; more</p>",
        subtitle="A Sub",
        narrators=[{"name": "Ada Penn"}, "Tom Vale"],
        runtime_length_min=420,
        release_date="2020-05-01",
        publisher_name="Pub Co",
    )
    comp = dict(
        product_images={"100": "https://img/100.jpg", "900": "https://img/900.jpg"},
        merchandising_summary="<div>Fallback <b>text</b></div>",
    )
    other = dict(product_images={"alt": "https://img/alt.jpg"})
    db.execute("insert into product values (?,?,?,?,?,?,?)", ("A1", "uk", "", 0, "", "", json.dumps(plain)))
    db.execute(
        "insert into product values (?,?,?,?,?,?,?)",
        ("A2", "us", "Row Sub", 300, "2019-01-01", "Row Pub", zlib.compress(json.dumps(comp).encode())),
    )
    db.execute("insert into product values (?,?,?,?,?,?,?)", ("A3", "uk", "", 0, "", "", json.dumps(other)))
    db.execute("insert into product values (?,?,?,?,?,?,?)", ("A4", "us", "", 0, "", "", None))
    assert rank.audible_detail(db, "") is None
    assert rank.audible_detail(db, "MISSING", "uk") is None
    d1 = rank.audible_detail(db, "A1", "uk")
    assert d1 == dict(
        cover_url="https://img/500.jpg",
        synopsis="About & more",
        subtitle="A Sub",
        narrators=["Ada Penn", "Tom Vale"],
        runtime_minutes=420,
        release_date="2020-05-01",
        publisher="Pub Co",
        region="uk",
    )
    # Falls back to US when UK is absent; reads compressed raw and picks highest numeric image key
    d2 = rank.audible_detail(db, "A2", "uk")
    assert d2 is not None
    assert d2["cover_url"] == "https://img/900.jpg"
    assert d2["synopsis"] == "Fallback text"
    assert d2["subtitle"] == "Row Sub"
    assert d2["runtime_minutes"] == 300
    assert d2["release_date"] == "2019-01-01"
    assert d2["publisher"] == "Row Pub"
    assert d2["region"] == "us"
    assert rank.audible_detail(db, "A3")["cover_url"] == "https://img/alt.jpg"
    d4 = rank.audible_detail(db, "A4")
    assert d4 is not None and d4["cover_url"] == "" and d4["synopsis"] == "" and d4["runtime_minutes"] is None


def test_potential_endpoint_merges_indexed_and_unindexed_marks_sorted_by_weight(recs, monkeypatch):
    def mark(mid, tk, ak, title, author, asin="", name="potential"):
        return SimpleNamespace(
            id=mid, subject="book", title_key=tk, author_key=ak, mark=name, title=title, author=author, asin=asin
        )

    rows = [
        mark(1, "unindexed beta", "jane doe", "Beta Book", "Jane Doe", "X1"),
        mark(2, "salt roads", "mara quill", "Salt Roads (Custom)", "Mara Quill", ""),
        mark(3, "unindexed alpha", "jane doe", "Alpha Book", "Jane Doe", ""),
        mark(4, "glass orchard", "ines varga", "Glass Orchard", "Ines Varga", "", name="want"),
    ]
    monkeypatch.setattr(api, "index", lambda: rank.connect(recs.execute("pragma database_list").fetchone()[2]))
    monkeypatch.setattr(api.marks, "active", lambda s: rows)
    monkeypatch.setattr(api, "folder", lambda: api.Path(recs.execute("pragma database_list").fetchone()[2]).parent)
    out = api.potential(cast(Session, None))
    assert [b["title"] for b in out] == ["Salt Roads", "Alpha Book", "Beta Book"]
    assert out[0]["title_key"] == "salt roads" and out[0]["author_key"] == "mara quill"
    assert out[1]["id"] == -3 and out[1]["authors"] == ["Jane Doe"]
    assert out[2]["id"] == -1 and out[2]["asin"] == "X1"
    rows.append(mark(5, "unindexed gamma", "jane doe", "Gamma Book", "Jane Doe", "", name="want"))
    want_out = api.want(cast(Session, None))
    assert [b["title"] for b in want_out] == ["Glass Orchard", "Gamma Book"]
    assert want_out[0]["title_key"] == "glass orchard" and want_out[1]["id"] == -5


def test_reviews_store_caches_only_cacheable_results_and_normalizes(tmp_path):
    calls = []

    def fetcher(title, author, asin, region):
        calls.append((title, author, asin, region))
        if title == "Flaky":
            return [], False
        return [
            dict(
                source="hardcover",
                label="Hardcover",
                user="Ada",
                rating=4.5,
                title="",
                text="Great",
                spoilers=False,
                likes=3,
                date="2025-01-01",
                url="",
            )
        ], True

    store = reviews.Reviews(tmp_path / "reviews.sqlite", fetcher)
    assert store.fetch("flaky", "ann", title="Flaky") == []
    assert store.fetch("flaky", "ann", title="Flaky") == []
    assert len(calls) == 2

    first = store.fetch("salt roads", "mara quill", title="Salt Roads", author="Mara Quill", asin="A1", region="uk")
    second = store.fetch("salt roads", "mara quill", title="Salt Roads", author="Mara Quill", asin="A1", region="uk")
    assert first == second and len(first) == 1 and len(calls) == 3

    # _normalize_reviews skips blanks, deduplicates, sorts by likes desc, and caps at MAX_REVIEWS
    from app.enrichment import sources as enr_sources

    raw_results = [
        enr_sources.Result(
            source="hardcover",
            url="https://hc/1",
            reviews=[
                dict(user="Blank", text="   ", likes=99),
                dict(user="Dup1", text="Same text here", likes=10),
                dict(user="Dup2", text="  same   text here ", likes=1),
                *[dict(user=f"U{i}", text=f"Review body {i}", likes=i) for i in range(10)],
            ],
        ),
        enr_sources.Result(
            source="audible", url="https://aud/1", reviews=[dict(user="Aud", text="Audio note", likes=50)]
        ),
    ]
    normed = reviews._normalize_reviews(raw_results)
    assert len(normed) == reviews.MAX_REVIEWS
    assert normed[0]["user"] == "Aud" and normed[0]["label"] == "Audible"
    assert normed[1]["user"] == "Dup1" and normed[1]["label"] == "Hardcover"
    assert all(r["user"] not in ("Blank", "Dup2") for r in normed)


def test_reviews_fetch_online_falls_back_uk_to_us_and_marks_all_errors_uncacheable(monkeypatch):
    from app.enrichment import sources as enr_sources

    hc_result = enr_sources.Result(
        source="hardcover",
        url="https://hardcover.app/books/x",
        reviews=[dict(user="MrH", rating=4, text="Good read", spoilers=False, likes=5, date="2024-02-01")],
    )
    monkeypatch.setattr(enr_sources, "hardcover", lambda ctx: ([hc_result], dict(status="found")))

    seen_urls = []

    class FakeResp:
        def __init__(self, status, body=None, limited=False):
            self.status = status
            self.ok = 200 <= status < 300
            self.limited = limited
            self._body = body

        def json(self):
            if isinstance(self._body, Exception):
                raise self._body
            return self._body

    def fake_get(url):
        seen_urls.append(url)
        if "audible.co.uk" in url:
            return FakeResp(404)
        return FakeResp(
            200,
            dict(
                product=dict(
                    customer_reviews=[
                        dict(
                            author_display_name="Bob",
                            title="Nice",
                            body="Solid listen",
                            ratings=dict(overall_rating=5),
                            helpful_votes=9,
                        )
                    ]
                )
            ),
        )

    monkeypatch.setattr(reviews.net, "get", fake_get)
    got, cacheable = reviews.fetch_online("Salt Roads", "Mara Quill", asin="A1", region="uk")
    assert cacheable is True
    assert any("audible.co.uk" in u for u in seen_urls) and any("audible.com" in u for u in seen_urls)
    assert [r["user"] for r in got] == ["Bob", "MrH"]

    # Bad JSON + Hardcover error => uncacheable
    monkeypatch.setattr(enr_sources, "hardcover", lambda ctx: ([], dict(status="error")))
    monkeypatch.setattr(reviews.net, "get", lambda url: FakeResp(200, ValueError("bad json")))
    got_err, cacheable_err = reviews.fetch_online("Salt Roads", "Mara Quill", asin="A1", region="us")
    assert got_err == [] and cacheable_err is False

    # Audible HTTP error (rate limited) + Hardcover skipped => uncacheable
    monkeypatch.setattr(enr_sources, "hardcover", lambda ctx: ([], dict(status="skipped")))
    monkeypatch.setattr(reviews.net, "get", lambda url: FakeResp(429, limited=True))
    _, cacheable_lim = reviews.fetch_online("Salt Roads", "Mara Quill", asin="A1", region="us")
    assert cacheable_lim is False
