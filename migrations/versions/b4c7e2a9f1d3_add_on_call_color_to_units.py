"""add_on_call_color_to_units

Revision ID: b4c7e2a9f1d3
Revises: e8b1f4c6a2d9
Create Date: 2026-12-02 00:00:00.000000

Each unit gets an `on_call_color` ("#rrggbb"): its color in the on-call
schedule's Excel export. Nullable: existing units have none until an admin
picks one, and the client falls back to a default palette.

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b4c7e2a9f1d3'
down_revision: Union[str, Sequence[str], None] = 'e8b1f4c6a2d9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('units', sa.Column('on_call_color', sa.Text(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('units', 'on_call_color')
