"""mesh_signature: geometry hashes and shape fingerprints of mesh files

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-25 12:00:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision = '0007'
down_revision = '0006'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'mesh_signature',
        sa.Column('file_id', sa.Integer(), sa.ForeignKey('file.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(), nullable=False),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('geometry_hash', sa.String(), nullable=True),
        sa.Column('centered_hash', sa.String(), nullable=True),
        sa.Column('triangles', sa.Integer(), nullable=True),
        sa.Column('size_x', sa.Float(), nullable=True),
        sa.Column('size_y', sa.Float(), nullable=True),
        sa.Column('size_z', sa.Float(), nullable=True),
        sa.Column('area', sa.Float(), nullable=True),
        sa.Column('volume', sa.Float(), nullable=True),
        sa.Column('d2', sa.LargeBinary(), nullable=True),
        sa.Column('radial', sa.LargeBinary(), nullable=True),
        sa.Column('computed_at', sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index('ix_mesh_signature_geometry_hash', 'mesh_signature', ['geometry_hash'])
    op.create_index('ix_mesh_signature_centered_hash', 'mesh_signature', ['centered_hash'])
    op.create_index('ix_mesh_signature_volume', 'mesh_signature', ['volume'])


def downgrade() -> None:
    op.drop_table('mesh_signature')
