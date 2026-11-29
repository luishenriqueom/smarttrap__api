"""trap grid calibration

Revision ID: 0012_calibration
Revises: 0011_night_pause
Create Date: 2026-11-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012_calibration"
down_revision: str | None = "0011_night_pause"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PHASES = "'idle', 'armed', 'live', 'still', 'review', 'approved', 'cancel'"


def upgrade() -> None:
    op.add_column("devices", sa.Column("calibration_requested", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("devices", sa.Column("calibration_phase", sa.String(length=16), nullable=False, server_default="idle"))
    op.add_column("devices", sa.Column("calibration_seen_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("devices", sa.Column("grid_origin_x", sa.Integer(), nullable=True))
    op.add_column("devices", sa.Column("grid_origin_y", sa.Integer(), nullable=True))
    op.add_column("devices", sa.Column("grid_pitch", sa.Integer(), nullable=True))
    op.add_column("devices", sa.Column("grid_overlap", sa.Integer(), nullable=True))
    op.create_check_constraint("ck_devices_calibration_phase", "devices", f"calibration_phase IN ({_PHASES})")


def downgrade() -> None:
    op.drop_constraint("ck_devices_calibration_phase", "devices", type_="check")
    op.drop_column("devices", "grid_overlap")
    op.drop_column("devices", "grid_pitch")
    op.drop_column("devices", "grid_origin_y")
    op.drop_column("devices", "grid_origin_x")
    op.drop_column("devices", "calibration_seen_at")
    op.drop_column("devices", "calibration_phase")
    op.drop_column("devices", "calibration_requested")
