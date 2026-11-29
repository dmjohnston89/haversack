"""import inbox data model

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-29 10:00:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None

_TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.add_column('location', sa.Column('unpack_error', sa.Text(), nullable=True))
    op.add_column('location', sa.Column('unpack_retryable', sa.Boolean(), nullable=False, server_default=sa.text('0')))
    op.add_column('location', sa.Column('unpack_attempted_at', _TS, nullable=True))
    op.create_table(
        'creator',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(), nullable=False),
        sa.Column('url', sa.String(), nullable=True),
        sa.Column('notes', sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('name'),
    )
    op.create_table(
        'creator_alias',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('creator_id', sa.Integer(), nullable=False),
        sa.Column('pattern', sa.String(), nullable=False),
        sa.Column('pattern_type', sa.String(), nullable=False),
        sa.Column('source', sa.String(), nullable=False),
        sa.ForeignKeyConstraint(['creator_id'], ['creator.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_table(
        'release',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('creator_id', sa.Integer(), nullable=True),
        sa.Column('title', sa.String(), nullable=False),
        sa.Column('date_hint', sa.String(), nullable=True),
        sa.Column('purchased', sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(['creator_id'], ['creator.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_table(
        'category',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('parent_id', sa.Integer(), nullable=True),
        sa.Column('name', sa.String(), nullable=False),
        sa.ForeignKeyConstraint(['parent_id'], ['category.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_table(
        'model',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(), nullable=False),
        sa.Column('creator_id', sa.Integer(), nullable=True),
        sa.Column('release_id', sa.Integer(), nullable=True),
        sa.Column('print_type', sa.String(), nullable=True),
        sa.Column('purchased', sa.Boolean(), nullable=True),
        sa.Column('notes', sa.Text(), nullable=True),
        sa.Column('thumbnail_file_id', sa.Integer(), nullable=True),
        sa.Column('status', sa.String(), nullable=False),
        sa.Column('pinned_fields', sa.JSON(), nullable=False, server_default='[]'),
        sa.Column('confidence', sa.Float(), nullable=True),
        sa.Column('scope_key', sa.String(), nullable=True),
        sa.Column('created_at', _TS, nullable=False),
        sa.Column('updated_at', _TS, nullable=False),
        sa.ForeignKeyConstraint(['creator_id'], ['creator.id']),
        sa.ForeignKeyConstraint(['release_id'], ['release.id']),
        sa.ForeignKeyConstraint(['thumbnail_file_id'], ['file.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_model_scope_key', 'model', ['scope_key'])
    op.create_index('ix_model_status', 'model', ['status'])
    op.create_table(
        'variant',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('model_id', sa.Integer(), nullable=False),
        sa.Column('support', sa.String(), nullable=False),
        sa.Column('scale_mm', sa.Integer(), nullable=True),
        sa.Column('edition', sa.String(), nullable=True),
        sa.ForeignKeyConstraint(['model_id'], ['model.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_variant_model_id', 'variant', ['model_id'])
    op.create_table(
        'variant_file',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('variant_id', sa.Integer(), nullable=False),
        sa.Column('file_id', sa.Integer(), nullable=False),
        sa.Column('part', sa.String(), nullable=True),
        sa.Column('format', sa.String(), nullable=True),
        sa.Column('location_id', sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(['variant_id'], ['variant.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['file_id'], ['file.id']),
        sa.ForeignKeyConstraint(['location_id'], ['location.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('uq_variant_file_variant_file', 'variant_file', ['variant_id', 'file_id'], unique=True)
    op.create_index('ix_variant_file_file_id', 'variant_file', ['file_id'])
    op.create_table(
        'rule',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('kind', sa.String(), nullable=False),
        sa.Column('payload', sa.JSON(), nullable=False),
        sa.Column('origin', sa.String(), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False),
        sa.Column('created_at', _TS, nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        'uq_rule_builtin_kind_name',
        'rule',
        ['kind', sa.text("json_extract(payload, '$.name')")],
        unique=True,
        sqlite_where=sa.text("origin = 'builtin'"),
    )
    op.create_table(
        'suggestion',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('model_id', sa.Integer(), nullable=False),
        sa.Column('field', sa.String(), nullable=False),
        sa.Column('value', sa.JSON(), nullable=True),
        sa.Column('confidence', sa.Float(), nullable=True),
        sa.Column('rule_id', sa.Integer(), nullable=True),
        sa.Column('explanation', sa.Text(), nullable=True),
        sa.Column('status', sa.String(), nullable=False),
        sa.ForeignKeyConstraint(['model_id'], ['model.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['rule_id'], ['rule.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_suggestion_model_status', 'suggestion', ['model_id', 'status'])
    op.create_table(
        'inbox_batch',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('action', sa.String(), nullable=False),
        sa.Column('created_at', _TS, nullable=False),
        sa.Column('undone_at', _TS, nullable=True),
        sa.Column('snapshot', sa.JSON(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_table(
        'correction',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('model_id', sa.Integer(), nullable=True),
        sa.Column('action', sa.String(), nullable=False),
        sa.Column('field', sa.String(), nullable=True),
        sa.Column('before', sa.JSON(), nullable=True),
        sa.Column('after', sa.JSON(), nullable=True),
        sa.Column('suggestion_id', sa.Integer(), nullable=True),
        sa.Column('rule_id', sa.Integer(), nullable=True),
        sa.Column('batch_id', sa.Integer(), nullable=True),
        sa.Column('created_at', _TS, nullable=False),
        sa.ForeignKeyConstraint(['model_id'], ['model.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['suggestion_id'], ['suggestion.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['rule_id'], ['rule.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['batch_id'], ['inbox_batch.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )


def downgrade() -> None:
    op.drop_column('location', 'unpack_attempted_at')
    op.drop_column('location', 'unpack_retryable')
    op.drop_column('location', 'unpack_error')
    op.drop_table('correction')
    op.drop_table('inbox_batch')
    op.drop_index('ix_suggestion_model_status', table_name='suggestion')
    op.drop_table('suggestion')
    op.drop_index('uq_rule_builtin_kind_name', table_name='rule')
    op.drop_table('rule')
    op.drop_index('ix_variant_file_file_id', table_name='variant_file')
    op.drop_index('uq_variant_file_variant_file', table_name='variant_file')
    op.drop_table('variant_file')
    op.drop_index('ix_variant_model_id', table_name='variant')
    op.drop_table('variant')
    op.drop_index('ix_model_status', table_name='model')
    op.drop_index('ix_model_scope_key', table_name='model')
    op.drop_table('model')
    op.drop_table('category')
    op.drop_table('release')
    op.drop_table('creator_alias')
    op.drop_table('creator')
