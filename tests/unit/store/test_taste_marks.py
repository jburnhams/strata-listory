"""Marks on a real Postgres: one favourite and one verdict at a time, history kept."""

import pytest
from sqlalchemy import select

from app.recommend import marks
from app.store.models import TasteMark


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
