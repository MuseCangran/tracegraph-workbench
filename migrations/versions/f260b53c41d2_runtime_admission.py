"""Atomic request windows, expiring slots, and recorded worker heartbeats."""
from alembic import op
import sqlalchemy as sa
revision='f260b53c41d2'
down_revision='e1502c7119bb'
branch_labels=None
depends_on=None

def upgrade():
    op.create_table('admission_gates',sa.Column('kind',sa.String(32),primary_key=True),sa.Column('version',sa.Integer(),nullable=False))
    op.create_table('admission_leases',sa.Column('kind',sa.String(32),primary_key=True),sa.Column('request_id',sa.String(80),primary_key=True),
        sa.Column('user_key',sa.String(64),nullable=False),sa.Column('token',sa.String(32),nullable=False),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False),sa.Column('expires_at',sa.DateTime(timezone=True),nullable=False),sa.Column('released',sa.Boolean(),nullable=False))
    for name in ['user_key','created_at','expires_at']:op.create_index('ix_admission_leases_'+name,'admission_leases',[name])
    op.create_table('runtime_heartbeats',sa.Column('name',sa.String(100),primary_key=True),sa.Column('seen_at',sa.DateTime(timezone=True),nullable=False))

def downgrade():
    raise RuntimeError('Admission audit state is retained; restore backup into an isolated target.')
