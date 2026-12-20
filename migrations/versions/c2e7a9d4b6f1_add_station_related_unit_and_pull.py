"""add_station_related_unit_and_pull

Revision ID: c2e7a9d4b6f1
Revises: a7d3f1c9e5b2
Create Date: 2026-12-16 00:00:00.000000

Stations that staff another unit, on stations and station_versions.

- related_unit_id: the nurtured unit a station sends its residents to (e.g. a
  department's ER station).
- pull_from_units / pulled_station_ids: a nurtured unit's station populated
  from the other units' stations related to it, instead of by the generator.

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'c2e7a9d4b6f1'
down_revision: Union[str, Sequence[str], None] = 'a7d3f1c9e5b2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    for table in ('stations', 'station_versions'):
        op.add_column(table, sa.Column('related_unit_id', postgresql.UUID(as_uuid=True), nullable=True))
        op.create_foreign_key(
            f'{table}_related_unit_id_fkey', table, 'units', ['related_unit_id'], ['id'], ondelete='SET NULL',
        )
        op.add_column(
            table, sa.Column('pull_from_units', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        )
        op.add_column(
            table,
            sa.Column('pulled_station_ids', postgresql.ARRAY(sa.Integer()), nullable=False, server_default=sa.text("'{}'")),
        )


def downgrade() -> None:
    """Downgrade schema."""
    for table in ('station_versions', 'stations'):
        op.drop_column(table, 'pulled_station_ids')
        op.drop_column(table, 'pull_from_units')
        op.drop_constraint(f'{table}_related_unit_id_fkey', table, type_='foreignkey')
        op.drop_column(table, 'related_unit_id')
