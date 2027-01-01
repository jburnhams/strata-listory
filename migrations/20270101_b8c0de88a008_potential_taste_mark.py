"""potential taste mark: zero-weight, not listened

Revision ID: b8c0de88a008
Revises: a7c0de77a007
Create Date: 2027-01-01 00:05:00

Written by hand: Alembic does not see a changed CHECK constraint.
"""

from typing import Sequence, Union

from alembic import op

revision: str = "b8c0de88a008"
down_revision: Union[str, Sequence[str], None] = "a7c0de77a007"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD = "mark in ('favourite', 'read', 'like', 'okay', 'dislike', 'not_interested', 'want')"
NEW = "mark in ('favourite', 'read', 'like', 'okay', 'dislike', 'not_interested', 'want', 'potential')"
NAME = op.f("ck_taste_mark_taste_mark_mark")


def upgrade() -> None:
    with op.batch_alter_table("taste_mark") as b:
        b.drop_constraint(NAME, type_="check")
        b.create_check_constraint(NAME, NEW)


def downgrade() -> None:
    op.execute("delete from taste_mark where mark = 'potential'")
    with op.batch_alter_table("taste_mark") as b:
        b.drop_constraint(NAME, type_="check")
        b.create_check_constraint(NAME, OLD)
