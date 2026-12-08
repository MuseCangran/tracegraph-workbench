"""Durable conversation-attachment cleanup records."""
from alembic import op
import sqlalchemy as sa

revision = 'e1502c7119bb'
down_revision = 'd08f26b317ac'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('media_cleanup',
        sa.Column('asset_id',sa.String(32),sa.ForeignKey('media_assets.id'),primary_key=True),
        sa.Column('status',sa.String(16),nullable=False),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False),
        sa.Column('finished_at',sa.DateTime(timezone=True),nullable=True))


def downgrade():
    raise RuntimeError('Pending cleanup is durable state; restore backup into a new target.')
