"""add_on_call_scope_and_privacy

Revision ID: d6f1b8e4a2c9
Revises: c5d8f3a1b7e2
Create Date: 2026-12-08 00:00:00.000000

Two on_call_division_settings columns; existing divisions keep working as before:

- scheduling_scope: whether on-call is saved, published and listed in history
  for the whole division (the default) or for a single unit.
- units_can_view_each_other: false hides each unit's on-call roster from the
  division's other units. True by default.

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'd6f1b8e4a2c9'
down_revision: Union[str, Sequence[str], None] = 'c5d8f3a1b7e2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

on_call_scheduling_scope = postgresql.ENUM('DIVISION', 'UNIT', name='on_call_scheduling_scope', create_type=False)


def upgrade() -> None:
    """Upgrade schema."""
    on_call_scheduling_scope.create(op.get_bind(), checkfirst=True)
    op.add_column(
        'on_call_division_settings',
        sa.Column('scheduling_scope', on_call_scheduling_scope, nullable=False, server_default='DIVISION'),
    )
    op.add_column(
        'on_call_division_settings',
        sa.Column('units_can_view_each_other', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('on_call_division_settings', 'units_can_view_each_other')
    op.drop_column('on_call_division_settings', 'scheduling_scope')
    on_call_scheduling_scope.drop(op.get_bind(), checkfirst=True)
