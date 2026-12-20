"""add preferred_shift_count and added_by_admin to staff_member_on_call_submissions

Revision ID: f5c9d3e7a2b4
Revises: e4b8c2d6f9a3
Create Date: 2026-12-20

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f5c9d3e7a2b4"
down_revision: Union[str, None] = "e4b8c2d6f9a3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("staff_member_on_call_submissions", sa.Column("preferred_shift_count", sa.SmallInteger(), nullable=True))
    op.add_column(
        "staff_member_on_call_submissions",
        sa.Column("added_by_admin", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.create_check_constraint(
        "ck_staff_member_on_call_submissions_preferred_shift_count",
        "staff_member_on_call_submissions",
        "preferred_shift_count IS NULL OR (date IS NULL AND preferred_shift_count BETWEEN 0 AND 31)",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_staff_member_on_call_submissions_preferred_shift_count", "staff_member_on_call_submissions", type_="check",
    )
    op.drop_column("staff_member_on_call_submissions", "added_by_admin")
    op.drop_column("staff_member_on_call_submissions", "preferred_shift_count")
