"""Reading and changing `listory.taste_mark`, and what the shelf (the listens in the library) holds."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.identify.textkeys import people, person_key, title_key, title_main
from app.recommend.rank import Key
from app.store.models import Listen, ListenChoice, ListenPart, TasteMark


def active(s: Session) -> list[TasteMark]:
    return list(
        s.scalars(select(TasteMark).where(TasteMark.removed_at.is_(None)).order_by(TasteMark.created_at.desc()))
    )


def set_mark(
    s: Session,
    *,
    subject: str,
    title_key: str,
    author_key: str,
    mark: str,
    on: bool = True,
    title: str = "",
    author: str = "",
    asin: str = "",
    row_id: int | None = None,
) -> None:
    """Add or remove one mark. A favourite stands beside a verdict; a new verdict replaces the old one. A removal that
    names the row it saw (`row_id`) leaves a newer one alone."""
    if s.get_bind().dialect.name == "postgresql":  # two clicks at once on one book or author take turns
        s.execute(select(func.pg_advisory_xact_lock(func.hashtext(f"taste:{subject}:{title_key}:{author_key}"))))
    now = datetime.now(UTC).replace(tzinfo=None)
    query = select(TasteMark).where(
        TasteMark.removed_at.is_(None),
        TasteMark.subject == subject,
        TasteMark.title_key == title_key,
        TasteMark.author_key == author_key,
    )
    have = False
    for row in s.scalars(query):
        if (row.mark == "favourite") != (mark == "favourite"):
            continue
        if on and row.mark == mark:
            have = True
        elif on or (row.mark == mark and row_id in (None, row.id)):
            row.removed_at = now
    s.flush()
    if on and not have:
        s.add(
            TasteMark(
                subject=subject,
                title_key=title_key,
                author_key=author_key,
                mark=mark,
                title=title,
                author=author,
                asin=asin,
            )
        )
    s.commit()


def shelf(s: Session) -> list[tuple[Key, str, str]]:
    """Each book on the shelf as (keys, title, author): the accepted work's where identification has one, else the chosen fields."""
    live = select(Listen.id).where(Listen.kind == "book", Listen.retired_at.is_(None), Listen.merged_into_id.is_(None))
    found: dict[int, tuple[str, str]] = {}
    for lid, field, value in s.execute(
        select(ListenChoice.listen_id, ListenChoice.field, ListenChoice.value).where(
            ListenChoice.listen_id.in_(live),
            ListenChoice.unchosen_at.is_(None),
            ListenChoice.field.in_(("title", "author")),
        )
    ):
        title, author = found.get(lid, ("", ""))
        found[lid] = (str(value), author) if field == "title" else (title, str(value))
    for lid, detail in s.execute(
        select(ListenPart.listen_id, ListenPart.detail).where(
            ListenPart.listen_id.in_(live),
            ListenPart.role.in_(("candidate", "match")),
            ListenPart.state == "accepted",
            ListenPart.unlinked_at.is_(None),
        )
    ):
        if detail and detail.get("title") and detail.get("authors"):
            found[lid] = (detail["title"], detail["authors"][0])
    out: dict[Key, tuple[str, str]] = {}
    for title, author in found.values():
        name = person_key(next(iter(people(author)), author))  # a chosen field may join several names
        for key in (title_key(title), title_main(title)):
            if key and name:
                out[(key, name)] = (title, author)
    return [(k, t, a) for k, (t, a) in out.items()]
