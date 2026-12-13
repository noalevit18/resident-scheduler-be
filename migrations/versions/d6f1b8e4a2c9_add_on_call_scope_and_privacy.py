"""add_on_call_scope_and_privacy

Revision ID: d6f1b8e4a2c9
Revises: c5d8f3a1b7e2
Create Date: 2026-12-08 00:00:00.000000

Two on_call_division_settings columns; existing divisions keep working as before:

- scheduling_scope: whether on-call is saved, published and listed in history
  for the whole division (the default) or for a single unit.
- units_can_view_each_other: false hides each unit's on-call roster from the
  division's other units. True by default.

And on_call_day_notes.unit_id: per unit, each unit keeps its own day notes
(unit_id set); the division's notes stay as they are (unit_id NULL). One note
per day in each: the (division_id, date) unique constraint becomes two partial
unique indexes.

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
    op.add_column(
        'on_call_day_notes',
        sa.Column('unit_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('units.id', ondelete='CASCADE'), nullable=True),
    )
    op.drop_constraint('on_call_day_notes_division_id_date_key', 'on_call_day_notes', type_='unique')
    op.create_index(
        'ux_on_call_day_notes_division_id_date',
        'on_call_day_notes',
        ['division_id', 'date'],
        unique=True,
        postgresql_where=sa.text('unit_id IS NULL'),
    )
    op.create_index(
        'ux_on_call_day_notes_unit_id_date',
        'on_call_day_notes',
        ['unit_id', 'date'],
        unique=True,
        postgresql_where=sa.text('unit_id IS NOT NULL'),
    )


def downgrade() -> None:
    """Downgrade schema. The units' day notes are dropped: only the division's fit the old one-per-day constraint."""
    op.drop_index('ux_on_call_day_notes_unit_id_date', table_name='on_call_day_notes')
    op.drop_index('ux_on_call_day_notes_division_id_date', table_name='on_call_day_notes')
    op.execute('DELETE FROM on_call_day_notes WHERE unit_id IS NOT NULL')
    op.create_unique_constraint('on_call_day_notes_division_id_date_key', 'on_call_day_notes', ['division_id', 'date'])
    op.drop_column('on_call_day_notes', 'unit_id')
    op.drop_column('on_call_division_settings', 'units_can_view_each_other')
    op.drop_column('on_call_division_settings', 'scheduling_scope')
    on_call_scheduling_scope.drop(op.get_bind(), checkfirst=True)
