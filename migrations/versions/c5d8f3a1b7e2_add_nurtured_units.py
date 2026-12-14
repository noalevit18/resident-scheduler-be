"""add_nurtured_units

Revision ID: c5d8f3a1b7e2
Revises: b4c7e2a9f1d3
Create Date: 2026-12-03 00:00:00.000000

Nurtured units (e.g. NICU, ICU, ER) have no residents of their own: their
daily staff are the division's residents rotating there that month, plus
external physicians.

- units.is_nurtured: marks such a unit.
- units.min_rotational_residents: the fewest rotational residents that must be
  present in the unit every day (null = no minimum).
- units.has_on_call_shifts: false when the unit's staff do no on-call shifts in
  any station (e.g. an ER's non-resident day staff). Every existing unit keeps
  doing them.
- staff_rotations.unit_id: the nurtured unit a rotation staffs.
- schedule_assignments: an assignment is now a staff member or an external
  physician (exactly one), so external physicians can be in daily schedules.

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'c5d8f3a1b7e2'
down_revision: Union[str, Sequence[str], None] = 'b4c7e2a9f1d3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('units', sa.Column('is_nurtured', sa.Boolean(), server_default=sa.text('false'), nullable=False))
    op.add_column('units', sa.Column('min_rotational_residents', sa.Integer(), nullable=True))
    op.create_check_constraint('units_min_rotational_residents_check', 'units', 'min_rotational_residents >= 0')
    op.add_column('units', sa.Column('has_on_call_shifts', sa.Boolean(), server_default=sa.text('true'), nullable=False))

    op.add_column('staff_rotations', sa.Column('unit_id', postgresql.UUID(as_uuid=True), nullable=True))
    op.create_foreign_key(
        'staff_rotations_unit_id_fkey', 'staff_rotations', 'units', ['unit_id'], ['id'], ondelete='SET NULL',
    )
    op.create_index('ix_staff_rotations_unit_id', 'staff_rotations', ['unit_id'])

    op.alter_column('schedule_assignments', 'staff_member_id', existing_type=postgresql.UUID(as_uuid=True), nullable=True)
    op.add_column(
        'schedule_assignments',
        sa.Column('external_on_call_physician_id', postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        'schedule_assignments_external_on_call_physician_id_fkey', 'schedule_assignments',
        'external_on_call_physicians', ['external_on_call_physician_id'], ['id'], ondelete='RESTRICT',
    )
    op.create_unique_constraint(
        'schedule_assignments_station_external_physician_key', 'schedule_assignments',
        ['schedule_station_id', 'external_on_call_physician_id'],
    )
    op.create_check_constraint(
        'schedule_assignments_one_assignee_check', 'schedule_assignments',
        '(staff_member_id IS NULL) <> (external_on_call_physician_id IS NULL)',
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint('schedule_assignments_one_assignee_check', 'schedule_assignments', type_='check')
    op.drop_constraint('schedule_assignments_station_external_physician_key', 'schedule_assignments', type_='unique')
    op.drop_constraint(
        'schedule_assignments_external_on_call_physician_id_fkey', 'schedule_assignments', type_='foreignkey',
    )
    # Staff-only assignments again: external physicians' rows have no staff member.
    op.execute('DELETE FROM schedule_assignments WHERE staff_member_id IS NULL')
    op.drop_column('schedule_assignments', 'external_on_call_physician_id')
    op.alter_column('schedule_assignments', 'staff_member_id', existing_type=postgresql.UUID(as_uuid=True), nullable=False)

    op.drop_index('ix_staff_rotations_unit_id', table_name='staff_rotations')
    op.drop_constraint('staff_rotations_unit_id_fkey', 'staff_rotations', type_='foreignkey')
    op.drop_column('staff_rotations', 'unit_id')

    op.drop_column('units', 'has_on_call_shifts')
    op.drop_constraint('units_min_rotational_residents_check', 'units', type_='check')
    op.drop_column('units', 'min_rotational_residents')
    op.drop_column('units', 'is_nurtured')
