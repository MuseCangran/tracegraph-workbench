"""KB-local build artifacts and per-attempt stage telemetry."""
from alembic import op
import sqlalchemy as sa

revision = "c826f014f502"
down_revision = "b194d781e201"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("build_artifacts",
        sa.Column("kb_id", sa.String(32), sa.ForeignKey("knowledge_bases.id"), primary_key=True),
        sa.Column("cache_key", sa.String(64), primary_key=True),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("payload_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False))
    op.create_table("build_stage_runs",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("job_id", sa.String(32), sa.ForeignKey("jobs.id"), nullable=False),
        sa.Column("revision_id", sa.String(32), sa.ForeignKey("index_revisions.id")),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("stage", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("details", sa.JSON(), nullable=False))
    op.create_index("ix_build_stage_runs_job_id", "build_stage_runs", ["job_id"])
    op.create_index("ix_build_stage_runs_revision_id", "build_stage_runs", ["revision_id"])


def downgrade():
    op.drop_table("build_stage_runs")
    op.drop_table("build_artifacts")
