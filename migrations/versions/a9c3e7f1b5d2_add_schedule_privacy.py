"""add_schedule_privacy

Revision ID: a9c3e7f1b5d2
Revises: f7b2d4e9c1a6
Create Date: 2026-12-14 00:00:00.000000

Privacy mode for units' daily schedules; off for every existing unit:

- units.is_schedule_private: whether the unit's daily schedule is hidden from
  the division's other units.
- unit_schedule_permissions: the units that may still view it.

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'a9c3e7f1b5d2'
down_revision: Union[str, Sequence[str], None] = 'f7b2d4e9c1a6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('units', sa.Column('is_schedule_private', sa.Boolean(), server_default=sa.text('false'), nullable=False))
    op.create_table(
        'unit_schedule_permissions',
        sa.Column('unit_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('permitted_unit_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.CheckConstraint('unit_id <> permitted_unit_id', name='unit_schedule_permissions_other_unit_check'),
        sa.ForeignKeyConstraint(['unit_id'], ['units.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['permitted_unit_id'], ['units.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('unit_id', 'permitted_unit_id'),
    )
    op.create_index(
        'ix_unit_schedule_permissions_permitted_unit_id', 'unit_schedule_permissions', ['permitted_unit_id'],
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('ix_unit_schedule_permissions_permitted_unit_id', table_name='unit_schedule_permissions')
    op.drop_table('unit_schedule_permissions')
    op.drop_column('units', 'is_schedule_private')
