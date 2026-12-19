from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_group_sticky"
down_revision: str | None = "0002_group_port"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the proxy selection mode of a group."""
    # The default lets the previous image keep adding groups.
    op.add_column(
        "proxy_groups",
        sa.Column("sticky", sa.Boolean(), server_default=sa.false(), nullable=False),
    )


def downgrade() -> None:
    """Remove the proxy selection mode of a group."""
    op.drop_column("proxy_groups", "sticky")
