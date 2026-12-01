"""drop unused trap grid origin

Revision ID: 0013_drop_grid_origin
Revises: 0012_calibration
Create Date: 2026-11-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013_drop_grid_origin"
down_revision: str | None = "0012_calibration"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_column("devices", "grid_overlap")
    op.drop_column("devices", "grid_pitch")
    op.drop_column("devices", "grid_origin_y")
    op.drop_column("devices", "grid_origin_x")


def downgrade() -> None:
    op.add_column("devices", sa.Column("grid_origin_x", sa.Integer(), nullable=True))
    op.add_column("devices", sa.Column("grid_origin_y", sa.Integer(), nullable=True))
    op.add_column("devices", sa.Column("grid_pitch", sa.Integer(), nullable=True))
    op.add_column("devices", sa.Column("grid_overlap", sa.Integer(), nullable=True))
