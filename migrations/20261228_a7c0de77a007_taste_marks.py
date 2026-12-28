"""taste marks: favourites and ratings

Revision ID: a7c0de77a007
Revises: f6c0de66f006
Create Date: 2026-12-28 12:00:00
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a7c0de77a007"
down_revision: Union[str, Sequence[str], None] = "f6c0de66f006"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "taste_mark",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("subject", sa.String(), nullable=False),
        sa.Column("title_key", sa.String(), nullable=False),
        sa.Column("author_key", sa.String(), nullable=False),
        sa.Column("mark", sa.String(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("author", sa.String(), nullable=False),
        sa.Column("asin", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("now()"), nullable=False),
        sa.Column("removed_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint("subject in ('book', 'author')", name=op.f("ck_taste_mark_taste_mark_subject")),
        sa.CheckConstraint(
            "mark in ('favourite', 'read', 'like', 'okay', 'dislike', 'not_interested', 'want')",
            name=op.f("ck_taste_mark_taste_mark_mark"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_taste_mark")),
    )
    op.create_index(
        "taste_mark_active",
        "taste_mark",
        ["subject", "title_key", "author_key", sa.text("(mark = 'favourite')")],
        unique=True,
        postgresql_where=sa.text("removed_at is null"),
    )


def downgrade() -> None:
    op.drop_table("taste_mark")
