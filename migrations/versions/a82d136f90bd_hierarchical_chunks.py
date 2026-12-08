"""Keep retrieval leaves and graph/context parents with immutable source spans."""

import sqlalchemy as sa
from alembic import op

revision = "a82d136f90bd"
down_revision = "7cd29509a112"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "chunks",
        sa.Column("role", sa.String(16), server_default="leaf", nullable=False),
    )
    op.add_column("chunks", sa.Column("parent_id", sa.String(32), nullable=True))
    op.create_foreign_key(
        "fk_chunks_parent",
        "chunks",
        "chunks",
        ["parent_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_chunks_parent_id", "chunks", ["parent_id"])


def downgrade():
    raise RuntimeError("Restore to a new target; dropping parent provenance is unsafe.")
