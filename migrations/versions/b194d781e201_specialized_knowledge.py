"""Versioned specialized ontology, extraction cache and published artifact snapshots."""
from alembic import op
import sqlalchemy as sa
revision = 'b194d781e201'
down_revision = 'a82d136f90bd'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('specialized_ontologies',
        sa.Column('kb_id', sa.String(32), sa.ForeignKey('knowledge_bases.id'), primary_key=True),
        sa.Column('digest', sa.String(64), primary_key=True), sa.Column('payload', sa.JSON(), nullable=False))
    op.create_table('specialized_artifacts',
        sa.Column('kb_id', sa.String(32), sa.ForeignKey('knowledge_bases.id'), primary_key=True),
        sa.Column('cache_key', sa.String(64), primary_key=True),
        sa.Column('chunk_id', sa.String(32), sa.ForeignKey('chunks.id', ondelete='CASCADE'), nullable=False),
        sa.Column('ontology_hash', sa.String(64), nullable=False),
        sa.Column('payload', sa.JSON(), nullable=False), sa.Column('payload_hash', sa.String(64), nullable=False))
    op.create_index('ix_specialized_artifacts_chunk_id', 'specialized_artifacts', ['chunk_id'])
    op.create_table('specialized_revisions',
        sa.Column('revision_id', sa.String(32), sa.ForeignKey('index_revisions.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('payload', sa.JSON(), nullable=False), sa.Column('payload_hash', sa.String(64), nullable=False))


def downgrade():
    op.drop_table('specialized_revisions')
    op.drop_table('specialized_artifacts')
    op.drop_table('specialized_ontologies')
