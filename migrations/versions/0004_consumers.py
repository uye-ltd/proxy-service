from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_consumers"
down_revision: str | None = "0003_group_sticky"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the consumer table."""
    op.create_table(
        "consumers",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=253), nullable=False),
        sa.Column("group_id", sa.Uuid(), nullable=True),
        sa.Column("per_instance", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column(
            "instances",
            sa.ARRAY(sa.String(length=253)),
            server_default="{}",
            nullable=False,
        ),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["group_id"], ["proxy_groups.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
    )
    op.create_index(op.f("ix_consumers_group_id"), "consumers", ["group_id"])


def downgrade() -> None:
    """Drop the consumer table."""
    op.drop_index(op.f("ix_consumers_group_id"), table_name="consumers")
    op.drop_table("consumers")
