"""Add managed resource status and temporary wake override expiry."""

import sqlalchemy as sa
from alembic import op

revision = "20261214_0002"
down_revision = "20261214_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "managed_resources",
        sa.Column("status", sa.String(length=32), server_default="unknown", nullable=False),
    )
    op.add_column(
        "managed_resources",
        sa.Column("wake_override_until", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("managed_resources", "wake_override_until")
    op.drop_column("managed_resources", "status")
