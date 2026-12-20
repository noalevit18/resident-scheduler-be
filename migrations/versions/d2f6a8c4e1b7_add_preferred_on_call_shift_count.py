"""add_preferred_on_call_shift_count

Revision ID: d2f6a8c4e1b7
Revises: c4e8a1f7d2b6
Create Date: 2026-12-18 00:00:00.000000

- staff_members.month_preferred_on_call_shift_count: how many on-call shifts the
  generator best gives a resident in each month.

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'd2f6a8c4e1b7'
down_revision: Union[str, Sequence[str], None] = 'c4e8a1f7d2b6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'staff_members',
        sa.Column('month_preferred_on_call_shift_count', postgresql.JSONB(astext_type=sa.Text()), server_default='{}'),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('staff_members', 'month_preferred_on_call_shift_count')
