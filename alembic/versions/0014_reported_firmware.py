"""device reports the firmware it is running

Revision ID: 0014_reported_firmware
Revises: 0013_drop_grid_origin
Create Date: 2026-12-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014_reported_firmware"
down_revision: str | None = "0013_drop_grid_origin"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("devices", sa.Column("reported_firmware", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("devices", "reported_firmware")
