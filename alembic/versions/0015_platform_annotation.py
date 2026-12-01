"""annotations produced by the platform

Revision ID: 0015_platform_annotation
Revises: 0014_reported_firmware
Create Date: 2026-12-01
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0015_platform_annotation"
down_revision: str | None = "0014_reported_firmware"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BOX = "x >= 0 AND y >= 0 AND width >= 1 AND height >= 1 AND source IN ({sources})"


def upgrade() -> None:
    op.drop_constraint("ck_capture_annotations_box", "capture_annotations", type_="check")
    op.create_check_constraint(
        "ck_capture_annotations_box",
        "capture_annotations",
        _BOX.format(sources="'human', 'device', 'platform'"),
    )


def downgrade() -> None:
    op.execute("UPDATE capture_annotations SET source = 'device' WHERE source = 'platform'")
    op.drop_constraint("ck_capture_annotations_box", "capture_annotations", type_="check")
    op.create_check_constraint(
        "ck_capture_annotations_box",
        "capture_annotations",
        _BOX.format(sources="'human', 'device'"),
    )
