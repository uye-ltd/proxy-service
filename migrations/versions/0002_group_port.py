from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_group_port"
down_revision: str | None = "0001_proxies"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the gateway port of a group."""
    op.add_column("proxy_groups", sa.Column("port", sa.Integer(), nullable=True))
    op.create_unique_constraint("proxy_groups_port_key", "proxy_groups", ["port"])


def downgrade() -> None:
    """Remove the gateway port of a group."""
    op.drop_constraint("proxy_groups_port_key", "proxy_groups", type_="unique")
    op.drop_column("proxy_groups", "port")
