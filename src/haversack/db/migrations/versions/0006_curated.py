"""curated import: category.source, model_category, seed_proposal

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-30 12:00:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # A NOT NULL column with a constant default is added in place by SQLite (no table rebuild).
    op.add_column('category', sa.Column('source', sa.String(), nullable=False, server_default='manual'))
    op.create_table(
        'model_category',
        sa.Column('model_id', sa.Integer(), sa.ForeignKey('model.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('category_id', sa.Integer(), sa.ForeignKey('category.id', ondelete='CASCADE'), primary_key=True),
    )
    op.create_index('ix_model_category_category_id', 'model_category', ['category_id'])
    op.create_table(
        'seed_proposal',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('kind', sa.String(), nullable=False),
        sa.Column('key', sa.String(), nullable=False),
        sa.Column('name', sa.String(), nullable=False),
        sa.Column('role', sa.String(), nullable=True),
        sa.Column('parent_id', sa.Integer(), sa.ForeignKey('seed_proposal.id'), nullable=True),
        sa.Column('status', sa.String(), nullable=False),
        sa.Column('merged_into_id', sa.Integer(), sa.ForeignKey('seed_proposal.id'), nullable=True),
        sa.Column('applied_id', sa.Integer(), nullable=True),
        sa.Column('data', sa.JSON(), nullable=False),
        sa.Column('edited', sa.Boolean(), nullable=False),
    )
    op.create_index('uq_seed_proposal_kind_key', 'seed_proposal', ['kind', 'key'], unique=True)


def downgrade() -> None:
    op.drop_table('seed_proposal')
    op.drop_table('model_category')
    with op.batch_alter_table('category', recreate='always') as batch:
        batch.drop_column('source')
