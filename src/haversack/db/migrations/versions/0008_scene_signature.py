"""scene_signature, scene_mesh: signatures of the meshes stored inside slicer scene files

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-26 12:00:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision = '0008'
down_revision = '0007'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'scene_signature',
        sa.Column('file_id', sa.Integer(), sa.ForeignKey('file.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(), nullable=False),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('meshes', sa.Integer(), nullable=False),
        sa.Column('skipped', sa.Integer(), nullable=False),
        sa.Column('helpers', sa.Integer(), nullable=False),
        sa.Column('has_preview', sa.Boolean(), nullable=False),
        sa.Column('computed_at', sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        'scene_mesh',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('file_id', sa.Integer(), sa.ForeignKey('scene_signature.file_id', ondelete='CASCADE'), nullable=False),
        sa.Column('name', sa.String(), nullable=False),
        sa.Column('geometry_hash', sa.String(), nullable=False),
        sa.Column('centered_hash', sa.String(), nullable=True),
        sa.Column('triangles', sa.Integer(), nullable=False),
        sa.Column('size_x', sa.Float(), nullable=False),
        sa.Column('size_y', sa.Float(), nullable=False),
        sa.Column('size_z', sa.Float(), nullable=False),
        sa.Column('area', sa.Float(), nullable=False),
        sa.Column('volume', sa.Float(), nullable=False),
        sa.Column('d2', sa.LargeBinary(), nullable=False),
        sa.Column('radial', sa.LargeBinary(), nullable=False),
    )
    op.create_index('ix_scene_mesh_file_id', 'scene_mesh', ['file_id'])


def downgrade() -> None:
    op.drop_table('scene_mesh')
    op.drop_table('scene_signature')
