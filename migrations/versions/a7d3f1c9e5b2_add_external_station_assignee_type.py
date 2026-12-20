"""station_assignee_type: external, so external physicians can be a station's own type

Revision ID: a7d3f1c9e5b2
Revises: f5c9d3e7a2b4
Create Date: 2026-12-20
"""
from typing import Sequence, Union

from alembic import op

revision: str = "a7d3f1c9e5b2"
down_revision: Union[str, None] = "f5c9d3e7a2b4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER TYPE station_assignee_type ADD VALUE IF NOT EXISTS 'EXTERNAL'")


def downgrade() -> None:
    # Postgres can't drop an enum value; the stations of external physicians would have to go first.
    pass
