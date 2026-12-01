"""photo delivery link

Revision ID: 0016_image_link
Revises: 0015_platform_annotation
Create Date: 2026-12-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016_image_link"
down_revision: str | None = "0015_platform_annotation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("devices", sa.Column("image_link", sa.String(length=8), nullable=False, server_default="wifi"))
    op.create_check_constraint("ck_devices_image_link", "devices", "image_link IN ('wifi', 'lora')")


def downgrade() -> None:
    op.drop_constraint("ck_devices_image_link", "devices", type_="check")
    op.drop_column("devices", "image_link")
