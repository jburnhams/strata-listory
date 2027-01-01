"""Marks on a real Postgres: one favourite and one verdict at a time, history kept."""

import pytest
from sqlalchemy import select

from app.recommend import marks
from app.store.models import (
    Listen,
    ListenChoice,
    ListenPart,
    PartFile,
    PartFilegroup,
    PartFilegroupMember,
    PartFileLocation,
    Person,
    Run,
    TasteMark,
    Work,
    WorkCredit,
    WorkIdentifier,
)


@pytest.fixture
def s(db_session, db_backend):
    if db_backend != "postgres":
        pytest.skip("needs Postgres")
    return db_session


def put(s, mark, on=True):
    marks.set_mark(
        s, subject="book", title_key="salt roads", author_key="mara quill", mark=mark, on=on, title="Salt Roads"
    )


def test_a_new_verdict_replaces_the_old_and_a_favourite_stands_beside_it(s):
    put(s, "like")
    put(s, "like")
    put(s, "favourite")
    put(s, "dislike")
    assert sorted(m.mark for m in marks.active(s)) == ["dislike", "favourite"]
    put(s, "favourite", on=False)
    assert [m.mark for m in marks.active(s)] == ["dislike"]
    assert len(list(s.scalars(select(TasteMark)))) == 3


def test_the_shelf_of_an_empty_library_is_empty(s):
    assert marks.shelf(s) == []


def test_a_stale_removal_leaves_the_newer_mark(s):
    put(s, "like")
    old = marks.active(s)[0].id
    put(s, "like", on=False)
    put(s, "like")
    marks.set_mark(
        s, subject="book", title_key="salt roads", author_key="mara quill", mark="like", on=False, row_id=old
    )
    assert [m.mark for m in marks.active(s)] == ["like"]


def test_potential_mark_passes_constraint_and_is_replaced_by_read_verdict(s):
    put(s, "potential")
    assert [m.mark for m in marks.active(s)] == ["potential"]
    put(s, "read")
    assert [m.mark for m in marks.active(s)] == ["read"]
    put(s, "potential")
    assert [m.mark for m in marks.active(s)] == ["potential"]
    put(s, "like")
    assert [m.mark for m in marks.active(s)] == ["like"]
    put(s, "potential")
    put(s, "not_interested")
    assert [m.mark for m in marks.active(s)] == ["not_interested"]


def test_book_copies_returns_cover_files_and_does_not_double_count_duplicate_copies(s):
    run = Run(id="a" * 32, kind="ingest")
    listen = Listen(kind="book", label="Salt Roads", status="identified")
    s.add_all([run, listen])
    s.flush()
    s.add_all(
        [
            ListenChoice(listen_id=listen.id, field="title", value="Salt Roads"),
            ListenChoice(listen_id=listen.id, field="author", value="Mara Quill"),
            ListenChoice(listen_id=listen.id, field="cover", value={"image_id": 1, "sha256": "b" * 64}),
        ]
    )
    pf1 = PartFile(sha256=b"\x01" * 32, size=1000, duration_s=120.0, codec="mp3")
    pf2 = PartFile(sha256=b"\x02" * 32, size=2000, duration_s=180.0, codec="mp3")
    pf_dup = PartFile(sha256=b"\x03" * 32, size=9999, duration_s=999.0, codec="mp3")
    s.add_all([pf1, pf2, pf_dup])
    s.flush()
    s.add_all(
        [
            PartFileLocation(file_id=pf1.id, path="/audio/Salt Roads/01.mp3", size=1000, mtime_ns=1),
            PartFileLocation(file_id=pf1.id, path="/home/u/audio-local/Salt Roads/01.mp3", size=1000, mtime_ns=1),
            PartFileLocation(file_id=pf2.id, path="/audio/Salt Roads/02.mp3", size=2000, mtime_ns=1),
            PartFileLocation(file_id=pf_dup.id, path="/audio-dup/Salt Roads/01.mp3", size=9999, mtime_ns=1),
        ]
    )
    g1 = PartFilegroup(run_id=run.id, kind="book", label="Salt Roads", path="/audio-local/Salt Roads")
    g2 = PartFilegroup(run_id=run.id, kind="book", label="Salt Roads dup", path="/audio-dup/Salt Roads")
    s.add_all([g1, g2])
    s.flush()
    s.add_all(
        [
            PartFilegroupMember(group_id=g1.id, ordinal=1, file_id=pf1.id),
            PartFilegroupMember(group_id=g1.id, ordinal=2, file_id=pf2.id),
            PartFilegroupMember(group_id=g2.id, ordinal=1, file_id=pf_dup.id),
            ListenPart(
                listen_id=listen.id,
                role="input",
                filegroup_id=g1.id,
                ordinal=1,
                detail={"path": "/audio-local/Salt Roads", "relation": "copy"},
            ),
            ListenPart(
                listen_id=listen.id,
                role="input",
                filegroup_id=g2.id,
                ordinal=2,
                detail={"path": "/audio-dup/Salt Roads", "relation": "copy"},
            ),
        ]
    )
    s.commit()

    out = marks.book_copies(s, "salt roads", "mara quill")
    assert "/covers/thumbs/" in out["cover_url"] and ("b" * 64) in out["cover_url"]
    assert len(out["copies"]) == 1
    copy = out["copies"][0]
    assert copy["listen_id"] == listen.id
    assert copy["file_count"] == 2
    assert copy["total_bytes"] == 3000
    assert copy["duration_seconds"] == 300
    assert copy["minutes"] == 5
    assert copy["folder"] == "/audio-local/Salt Roads"
    assert copy["group_id"] == g1.id
    assert copy["files_truncated"] is False
    assert [f["name"] for f in copy["files"]] == ["01.mp3", "02.mp3"]
    assert copy["files"][0]["path"] == "/home/u/audio-local/Salt Roads/01.mp3"

    # Non-matching book returns empty copies
    assert marks.book_copies(s, "no such book", "nobody")["copies"] == []


def test_shelf_collects_all_titles_authors_asins_and_filters_kinds(s):
    book = Listen(kind="book", label="Salt Roads (Unabridged)", status="identified")
    play = Listen(kind="play", label="Night Train", status="identified")
    work = Work(kind="written", title="Via del Sale")
    p1 = Person(name="Mara Quill", key="mara quill")
    p2 = Person(name="Ada Penn", key="ada penn")
    s.add_all([book, play, work, p1, p2])
    s.flush()
    s.add_all(
        [
            ListenChoice(listen_id=book.id, field="title", value="Salt Roads"),
            ListenChoice(listen_id=book.id, field="author", value="Ada Penn, Mara Quill"),
            ListenChoice(listen_id=book.id, field="asin", value="B0CHOICE1"),
            ListenPart(
                listen_id=book.id,
                role="match",
                state="accepted",
                work_id=work.id,
                detail={
                    "title": "Via del Sale",
                    "authors": ["Ada Penn", "Mara Quill"],
                    "recording": "B0RECORD1",
                },
            ),
            WorkCredit(work_id=work.id, person_id=p1.id, role="author", position=0),
            WorkCredit(work_id=work.id, person_id=p2.id, role="author", position=1),
            WorkIdentifier(work_id=work.id, scheme="asin", value="B0WORK1"),
            WorkIdentifier(work_id=work.id, scheme="asin", value="B0WORK2"),
            ListenChoice(listen_id=play.id, field="title", value="Night Train"),
            ListenChoice(listen_id=play.id, field="author", value="Tomas Reed"),
        ]
    )
    s.commit()

    books_only = marks.shelf(s)
    assert len(books_only) == 1
    item = books_only[0]
    assert item.kind == "book"
    assert item.own_titles == ("Salt Roads", "Salt Roads (Unabridged)")
    assert item.work_titles == ("Via del Sale",)
    assert item.authors == ("Mara Quill", "Ada Penn", "Ada Penn, Mara Quill")
    assert item.direct_asins == ("B0CHOICE1", "B0RECORD1")
    assert item.work_asins == ("B0WORK1", "B0WORK2")

    all_kinds = marks.shelf(s, kinds=marks.SHELF_OWNED_KINDS)
    assert {i.kind for i in all_kinds} == {"book", "play"}
