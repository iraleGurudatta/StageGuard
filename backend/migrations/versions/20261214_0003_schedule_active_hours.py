"""Persist schedule timezone-aware active hours and weekdays."""

import sqlalchemy as sa
from alembic import op

revision = "20261214_0003"
down_revision = "20261214_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "schedules",
        sa.Column("active_start", sa.Time(), server_default="09:00:00", nullable=False),
    )
    op.add_column(
        "schedules",
        sa.Column("active_end", sa.Time(), server_default="19:00:00", nullable=False),
    )
    op.add_column(
        "schedules",
        sa.Column(
            "weekdays",
            sa.JSON(),
            server_default=sa.text("'[0,1,2,3,4]'"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("schedules", "weekdays")
    op.drop_column("schedules", "active_end")
    op.drop_column("schedules", "active_start")
