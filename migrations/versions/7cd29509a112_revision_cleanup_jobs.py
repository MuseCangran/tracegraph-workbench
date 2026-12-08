"""Allow a full immutable revision ID in durable cleanup job identity."""

import sqlalchemy as sa
from alembic import op

revision = "7cd29509a112"
down_revision = "e76c1706999c"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column(
        "jobs",
        "kind",
        existing_type=sa.String(20),
        type_=sa.String(64),
        existing_nullable=False,
    )


def downgrade():
    raise RuntimeError(
        "Restore to a new target; narrowing durable job identities is unsafe."
    )
