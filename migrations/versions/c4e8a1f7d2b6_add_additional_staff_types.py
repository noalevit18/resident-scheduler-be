"""add_additional_staff_types

Revision ID: c4e8a1f7d2b6
Revises: b8d4f2a6c1e9
Create Date: 2026-12-16 00:00:00.000000

Kinds of non-resident staff each unit defines for itself, beside the built-in
"additional" and "intern". Their staff members and stations have the type
ADDITIONAL and point to the unit's type; existing rows point to none.

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'c4e8a1f7d2b6'
down_revision: Union[str, Sequence[str], None] = 'b8d4f2a6c1e9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TYPED_TABLES = ('staff_members', 'stations', 'station_versions')


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'additional_staff_types',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('unit_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('name', sa.Text(), nullable=False),
        sa.Column('is_deleted', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['unit_id'], ['units.id'], ondelete='CASCADE'),
    )
    op.create_index(
        'ux_additional_staff_types_unit_id_name_active', 'additional_staff_types', ['unit_id', sa.text('lower(name)')],
        unique=True, postgresql_where=sa.text('NOT is_deleted'),
    )
    for table in TYPED_TABLES:
        op.add_column(table, sa.Column('additional_staff_type_id', sa.Integer(), nullable=True))
        op.create_foreign_key(
            f'{table}_additional_staff_type_id_fkey', table, 'additional_staff_types', ['additional_staff_type_id'], ['id'],
            ondelete='SET NULL',
        )


def downgrade() -> None:
    """Downgrade schema."""
    for table in TYPED_TABLES:
        op.drop_constraint(f'{table}_additional_staff_type_id_fkey', table, type_='foreignkey')
        op.drop_column(table, 'additional_staff_type_id')
    op.drop_index('ux_additional_staff_types_unit_id_name_active', table_name='additional_staff_types')
    op.drop_table('additional_staff_types')
