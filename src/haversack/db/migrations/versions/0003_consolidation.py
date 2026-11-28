"""consolidation plan and item tables

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-28 10:00:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'consolidation_plan',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('status', sa.String(), nullable=False),
        sa.Column('approved_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('target', sa.String(), nullable=False),
        sa.Column('summary', sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_table(
        'consolidation_item',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('plan_id', sa.Integer(), nullable=False),
        sa.Column('root', sa.String(), nullable=False),
        sa.Column('rel_path', sa.String(), nullable=False),
        sa.Column('size', sa.BigInteger(), nullable=False),
        sa.Column('mtime_ns', sa.BigInteger(), nullable=False),
        sa.Column('kind', sa.String(), nullable=False),
        sa.Column('dest_rel', sa.String(), nullable=False),
        sa.Column('status', sa.String(), nullable=False),
        sa.Column('src_hash', sa.String(), nullable=True),
        sa.Column('dst_hash', sa.String(), nullable=True),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('copied_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('verified_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['plan_id'], ['consolidation_plan.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('uq_consolidation_item_plan_root_path', 'consolidation_item', ['plan_id', 'root', 'rel_path'], unique=True)
    op.create_index('ix_consolidation_item_plan_status', 'consolidation_item', ['plan_id', 'status'])


def downgrade() -> None:
    op.drop_index('ix_consolidation_item_plan_status', table_name='consolidation_item')
    op.drop_index('uq_consolidation_item_plan_root_path', table_name='consolidation_item')
    op.drop_table('consolidation_item')
    op.drop_table('consolidation_plan')
