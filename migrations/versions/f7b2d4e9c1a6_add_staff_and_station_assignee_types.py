"""add_staff_and_station_assignee_types

Revision ID: f7b2d4e9c1a6
Revises: d6f1b8e4a2c9
Create Date: 2026-12-13 00:00:00.000000

Staff who aren't residents, and stations staffed by them.

- staff_members.staff_type: residents rotate and are placed by the generators;
  interns and additional staff are assigned by hand. Existing staff stay residents.
- stations / station_versions.assignee_type: who a station is staffed by.
  Existing stations stay residents'.
- stations / station_versions.include_in_generation: whether the schedule
  generator fills the station. Until now it filled exactly the mandatory ones,
  so existing stations (and their past versions) get the opposite of `optional`.
- schedule_assignments.senior_id: an assignment is now a staff member, an
  external physician or a senior (exactly one), so attendings can be in stations.

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'f7b2d4e9c1a6'
down_revision: Union[str, Sequence[str], None] = 'd6f1b8e4a2c9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

staff_type = postgresql.ENUM('RESIDENT', 'INTERN', 'ADDITIONAL', name='staff_type', create_type=False)
station_assignee_type = postgresql.ENUM(
    'RESIDENT', 'ATTENDING', 'INTERN', 'ADDITIONAL', name='station_assignee_type', create_type=False,
)


def upgrade() -> None:
    """Upgrade schema."""
    staff_type.create(op.get_bind(), checkfirst=True)
    station_assignee_type.create(op.get_bind(), checkfirst=True)
    op.add_column('staff_members', sa.Column('staff_type', staff_type, nullable=False, server_default='RESIDENT'))
    for table in ('stations', 'station_versions'):
        op.add_column(
            table, sa.Column('assignee_type', station_assignee_type, nullable=False, server_default='RESIDENT'),
        )
        op.add_column(
            table, sa.Column('include_in_generation', sa.Boolean(), nullable=False, server_default=sa.text('true')),
        )
        op.execute(f'UPDATE {table} SET include_in_generation = NOT optional')

    op.add_column('schedule_assignments', sa.Column('senior_id', postgresql.UUID(as_uuid=True), nullable=True))
    op.create_foreign_key(
        'schedule_assignments_senior_id_fkey', 'schedule_assignments', 'seniors', ['senior_id'], ['id'],
        ondelete='RESTRICT',
    )
    op.create_unique_constraint(
        'schedule_assignments_station_senior_key', 'schedule_assignments', ['schedule_station_id', 'senior_id'],
    )
    op.drop_constraint('schedule_assignments_one_assignee_check', 'schedule_assignments', type_='check')
    op.create_check_constraint(
        'schedule_assignments_one_assignee_check', 'schedule_assignments',
        'num_nonnulls(staff_member_id, external_on_call_physician_id, senior_id) = 1',
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint('schedule_assignments_one_assignee_check', 'schedule_assignments', type_='check')
    # Seniors' rows have neither a staff member nor an external physician.
    op.execute('DELETE FROM schedule_assignments WHERE senior_id IS NOT NULL')
    op.create_check_constraint(
        'schedule_assignments_one_assignee_check', 'schedule_assignments',
        '(staff_member_id IS NULL) <> (external_on_call_physician_id IS NULL)',
    )
    op.drop_constraint('schedule_assignments_station_senior_key', 'schedule_assignments', type_='unique')
    op.drop_constraint('schedule_assignments_senior_id_fkey', 'schedule_assignments', type_='foreignkey')
    op.drop_column('schedule_assignments', 'senior_id')

    for table in ('station_versions', 'stations'):
        op.drop_column(table, 'include_in_generation')
        op.drop_column(table, 'assignee_type')
    op.drop_column('staff_members', 'staff_type')
    station_assignee_type.drop(op.get_bind(), checkfirst=True)
    staff_type.drop(op.get_bind(), checkfirst=True)
