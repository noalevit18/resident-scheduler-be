"""add_preferred_on_call_stations

Revision ID: b8d4f2a6c1e9
Revises: a9c3e7f1b5d2
Create Date: 2026-12-16 00:00:00.000000

- staff_members.month_preferred_on_call_stations: the on-call stations preferred
  for a resident in each month.
- external_on_call_physicians.on_call_certifications: the stations a physician is
  certified for, with their rank in each. Until now every physician covered, as
  independent, all the stations open to external physicians, so existing
  physicians are certified for those of their division.

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'b8d4f2a6c1e9'
down_revision: Union[str, Sequence[str], None] = 'a9c3e7f1b5d2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'staff_members',
        sa.Column('month_preferred_on_call_stations', postgresql.JSONB(astext_type=sa.Text()), server_default='{}'),
    )
    op.add_column(
        'external_on_call_physicians',
        sa.Column(
            'on_call_certifications', postgresql.JSONB(astext_type=sa.Text()), server_default='{}', nullable=False,
        ),
    )
    op.execute("""
        UPDATE external_on_call_physicians AS physician
        SET on_call_certifications = open_stations.ranks
        FROM (
            SELECT units.id AS unit_id, jsonb_object_agg(on_call_stations.id::text, 5) AS ranks
            FROM units
            JOIN on_call_stations ON on_call_stations.division_id = units.division_id
            WHERE on_call_stations.open_to_external AND NOT on_call_stations.is_deleted
            GROUP BY units.id
        ) AS open_stations
        WHERE open_stations.unit_id = physician.unit_id
    """)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('external_on_call_physicians', 'on_call_certifications')
    op.drop_column('staff_members', 'month_preferred_on_call_stations')
