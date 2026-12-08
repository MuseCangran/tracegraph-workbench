"""Single-attempt RAGAS task snapshots, budgets, and durable lease state."""
from alembic import op
import sqlalchemy as sa

revision = '0b72c83d91a4'
down_revision = 'f260b53c41d2'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('ragas_tasks',
        sa.Column('id', sa.String(32), primary_key=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('user_id', sa.String(32), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('request_key', sa.String(80), nullable=False),
        sa.Column('sample_id', sa.String(512), nullable=False),
        sa.Column('sample_snapshot', sa.Text(), nullable=False),
        sa.Column('sample_sha256', sa.String(64), nullable=False),
        sa.Column('execute', sa.Boolean(), nullable=False),
        sa.Column('max_calls', sa.Integer(), nullable=False),
        sa.Column('judge_config', sa.JSON(), nullable=False),
        sa.Column('status', sa.String(24), nullable=False),
        sa.Column('stage', sa.String(32), nullable=False),
        sa.Column('cancel_requested', sa.Boolean(), nullable=False),
        sa.Column('lease_token', sa.String(32)),
        sa.Column('lease_expires_at', sa.DateTime(timezone=True)),
        sa.Column('next_dispatch_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('finished_at', sa.DateTime(timezone=True)),
        sa.Column('result', sa.JSON()),
        sa.Column('error_code', sa.String(80)),
        sa.UniqueConstraint('user_id', 'request_key', name='uq_ragas_request'),
        sa.CheckConstraint("status IN ('queued','running','succeeded','failed','cancelled','interrupted')", name='ragas_task_status'),
        sa.CheckConstraint('(execute = false AND max_calls = 0) OR (execute = true AND max_calls > 0)', name='ragas_task_budget'))
    for name in ['user_id', 'status', 'lease_expires_at']:
        op.create_index('ix_ragas_tasks_' + name, 'ragas_tasks', [name])


def downgrade():
    raise RuntimeError('Evaluation audit state is retained; restore a backup into an isolated target.')
