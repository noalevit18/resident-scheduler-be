"""add_saved_reports

Revision ID: c4f7a2d9e8b3
Revises: a3d9f2e7c5b1
Create Date: 2026-11-24 00:00:00.000000

Saved free-language reports.

- `saved_reports`:
  - `unit_id`: the unit the report runs on.
  - `name`: display name (not unique).
  - `spec`: the report definition (JSON ReportSpec: metrics, dimensions,
    date range, filters, sort, chart). Rerunning executes this spec; no AI
    call is involved.
  - `created_at`, `created_by`, `updated_at`: audit fields.

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'c4f7a2d9e8b3'
down_revision: Union[str, Sequence[str], None] = 'a3d9f2e7c5b1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'saved_reports',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('unit_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('units.id', ondelete='CASCADE'), nullable=False),
        sa.Column('name', sa.Text(), nullable=False),
        sa.Column('spec', postgresql.JSONB(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('created_by', postgresql.UUID(as_uuid=True), sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index('ix_saved_reports_unit_id', 'saved_reports', ['unit_id'])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('ix_saved_reports_unit_id', table_name='saved_reports')
    op.drop_table('saved_reports')
