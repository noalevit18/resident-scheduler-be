"""add_station_extra_assignee_types

Revision ID: e4b8c2d6f9a3
Revises: d2f6a8c4e1b7
Create Date: 2026-12-20 00:00:00.000000

- stations / station_versions.extra_assignee_types: other kinds of staff who may
  also staff a station besides its own assignee_type (e.g. additional staff on
  Saturdays), as [{"type", "additional_staff_type_id"}]. Existing stations have none.

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'e4b8c2d6f9a3'
down_revision: Union[str, Sequence[str], None] = 'd2f6a8c4e1b7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    for table in ('stations', 'station_versions'):
        op.add_column(
            table,
            sa.Column(
                'extra_assignee_types', postgresql.JSONB(astext_type=sa.Text()), server_default='[]', nullable=False,
            ),
        )


def downgrade() -> None:
    """Downgrade schema."""
    for table in ('station_versions', 'stations'):
        op.drop_column(table, 'extra_assignee_types')
