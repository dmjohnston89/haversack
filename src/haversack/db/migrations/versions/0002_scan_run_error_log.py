"""scan_run.error_log

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-27 23:50:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('scan_run', schema=None) as batch_op:
        batch_op.add_column(sa.Column('error_log', sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('scan_run', schema=None) as batch_op:
        batch_op.drop_column('error_log')
