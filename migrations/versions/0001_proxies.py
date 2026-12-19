from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001_proxies"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the proxy and group tables."""
    op.create_table(
        "proxies",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("scheme", sa.String(length=10), nullable=False),
        sa.Column("host", sa.String(length=253), nullable=False),
        sa.Column("port", sa.Integer(), nullable=False),
        sa.Column("username", sa.String(length=255), nullable=True),
        sa.Column("password_encrypted", sa.Text(), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=True),
        sa.Column("comment", sa.String(length=500), nullable=True),
        sa.Column("country", sa.String(length=2), nullable=True),
        sa.Column("provider", sa.String(length=100), nullable=True),
        sa.Column("paid_until", sa.Date(), nullable=True),
        sa.Column("connection_version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=10), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("external_ip", sa.String(length=45), nullable=True),
        sa.Column("check_error", sa.String(length=20), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_proxies_identity",
        "proxies",
        ["scheme", "host", "port", "username"],
        unique=True,
        postgresql_nulls_not_distinct=True,
    )
    op.create_table(
        "proxy_groups",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("slug", sa.String(length=63), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("slug"),
    )
    op.create_table(
        "proxy_group_members",
        sa.Column("proxy_id", sa.Uuid(), nullable=False),
        sa.Column("group_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(["group_id"], ["proxy_groups.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["proxy_id"], ["proxies.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("proxy_id", "group_id"),
    )
    op.create_index(
        op.f("ix_proxy_group_members_group_id"), "proxy_group_members", ["group_id"], unique=False
    )


def downgrade() -> None:
    """Remove the proxy and group tables."""
    op.drop_index(op.f("ix_proxy_group_members_group_id"), table_name="proxy_group_members")
    op.drop_table("proxy_group_members")
    op.drop_table("proxy_groups")
    op.drop_index("uq_proxies_identity", table_name="proxies", postgresql_nulls_not_distinct=True)
    op.drop_table("proxies")
