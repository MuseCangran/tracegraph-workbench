"""Versioned media assets and ingestion model-call ownership."""
from alembic import op
import sqlalchemy as sa

revision = "d08f26b317ac"
down_revision = "c826f014f502"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('media_assets',
        sa.Column('owner_scope', sa.String(length=16), primary_key=False, nullable=False),
        sa.Column('user_id', sa.String(length=32), sa.ForeignKey('users.id'), primary_key=False, nullable=False),
        sa.Column('kb_id', sa.String(length=32), sa.ForeignKey('knowledge_bases.id'), primary_key=False, nullable=True),
        sa.Column('document_version_id', sa.String(length=32), sa.ForeignKey('document_versions.id'), primary_key=False, nullable=True),
        sa.Column('content_revision_id', sa.String(length=32), sa.ForeignKey('content_revisions.id'), primary_key=False, nullable=True),
        sa.Column('conversation_id', sa.String(length=32), sa.ForeignKey('conversations.id'), primary_key=False, nullable=True),
        sa.Column('sha256', sa.String(length=64), primary_key=False, nullable=False),
        sa.Column('media_type', sa.String(length=32), primary_key=False, nullable=False),
        sa.Column('width', sa.Integer(), primary_key=False, nullable=False),
        sa.Column('height', sa.Integer(), primary_key=False, nullable=False),
        sa.Column('parent_asset_id', sa.String(length=32), sa.ForeignKey('media_assets.id'), primary_key=False, nullable=True),
        sa.Column('parent_transform', sa.JSON(), primary_key=False, nullable=True),
        sa.Column('locator', sa.JSON(), primary_key=False, nullable=False),
        sa.Column('parser_fingerprint', sa.String(length=128), primary_key=False, nullable=False),
        sa.Column('storage_key', sa.String(length=80), primary_key=False, nullable=False, unique=True),
        sa.Column('deleted_at', sa.DateTime(timezone=True), primary_key=False, nullable=True),
        sa.Column('id', sa.String(length=32), primary_key=True, nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), primary_key=False, nullable=False),
        sa.CheckConstraint("(owner_scope = 'knowledge' AND kb_id IS NOT NULL AND document_version_id IS NOT NULL AND content_revision_id IS NOT NULL AND conversation_id IS NULL) OR (owner_scope = 'session' AND kb_id IS NULL AND document_version_id IS NULL AND content_revision_id IS NULL AND conversation_id IS NOT NULL)", name='media_asset_owner'),
    )
    op.create_index('ix_media_assets_content_revision_id', 'media_assets', ['content_revision_id'])
    op.create_index('ix_media_assets_conversation_id', 'media_assets', ['conversation_id'])
    op.create_index('ix_media_assets_document_version_id', 'media_assets', ['document_version_id'])
    op.create_index('ix_media_assets_kb_id', 'media_assets', ['kb_id'])
    op.create_table('media_observations',
        sa.Column('asset_id', sa.String(length=32), sa.ForeignKey('media_assets.id'), primary_key=False, nullable=False),
        sa.Column('run_id', sa.String(length=32), sa.ForeignKey('query_runs.id'), primary_key=False, nullable=True),
        sa.Column('payload', sa.JSON(), primary_key=False, nullable=False),
        sa.Column('id', sa.String(length=32), primary_key=True, nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), primary_key=False, nullable=False),
    )
    op.create_index('ix_media_observations_asset_id', 'media_observations', ['asset_id'])
    op.create_index('ix_media_observations_run_id', 'media_observations', ['run_id'])
    op.create_table('media_tables',
        sa.Column('document_version_id', sa.String(length=32), sa.ForeignKey('document_versions.id'), primary_key=False, nullable=False),
        sa.Column('content_revision_id', sa.String(length=32), sa.ForeignKey('content_revisions.id'), primary_key=False, nullable=False),
        sa.Column('payload', sa.JSON(), primary_key=False, nullable=False),
        sa.Column('id', sa.String(length=32), primary_key=True, nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), primary_key=False, nullable=False),
    )
    op.create_index('ix_media_tables_content_revision_id', 'media_tables', ['content_revision_id'])
    op.create_index('ix_media_tables_document_version_id', 'media_tables', ['document_version_id'])
    op.create_table('session_attachments',
        sa.Column('asset_id', sa.String(length=32), sa.ForeignKey('media_assets.id'), primary_key=True, nullable=False),
        sa.Column('conversation_id', sa.String(length=32), sa.ForeignKey('conversations.id'), primary_key=False, nullable=False),
        sa.Column('user_id', sa.String(length=32), sa.ForeignKey('users.id'), primary_key=False, nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), primary_key=False, nullable=True),
    )
    op.create_index('ix_session_attachments_conversation_id', 'session_attachments', ['conversation_id'])
    op.create_index('ix_session_attachments_user_id', 'session_attachments', ['user_id'])
    op.add_column("model_calls", sa.Column("ingestion_job_id", sa.String(32), nullable=True))
    op.create_foreign_key("fk_model_call_ingestion_job", "model_calls", "jobs", ["ingestion_job_id"], ["id"])
    op.create_index("ix_model_calls_ingestion_job_id", "model_calls", ["ingestion_job_id"])
    # NOT VALID keeps historical rows readable; new/updated rows must have one owner.
    # Existing orphan/multi-owner rows require a separately audited data migration.
    op.create_check_constraint("model_call_one_owner", "model_calls",
        "(CASE WHEN run_id IS NOT NULL THEN 1 ELSE 0 END + "
        "CASE WHEN revision_id IS NOT NULL THEN 1 ELSE 0 END + "
        "CASE WHEN ingestion_job_id IS NOT NULL THEN 1 ELSE 0 END) = 1",
        postgresql_not_valid=True)


def downgrade():
    raise RuntimeError("Media history requires forward migrations; restore backup into a new target.")
