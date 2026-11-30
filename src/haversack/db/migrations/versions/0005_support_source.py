"""variant_file support source: the rule (and twin file) that decided a file's support

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-30 10:00:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Existing rows stay NULL (no backfill): their support counts as a source, like an owner label.
    # SQLite adds a nullable column with an inline REFERENCES without rebuilding the table.
    op.execute('ALTER TABLE variant_file ADD COLUMN support_rule_id INTEGER REFERENCES rule (id)')
    op.add_column('variant_file', sa.Column('support_twin_id', sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('variant_file', recreate='always') as batch:  # SQLite cannot drop an FK column
        batch.drop_column('support_twin_id')
        batch.drop_column('support_rule_id')
