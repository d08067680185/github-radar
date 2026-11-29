"""projects.is_delisted 软下线（prune 不再硬删除，保留快照历史）

Revision ID: j1b6e8d5f403
Revises: i0a5f7c4d392
Create Date: 2026-11-29

"""
from alembic import op
import sqlalchemy as sa

revision = "j1b6e8d5f403"
down_revision = "i0a5f7c4d392"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("projects", sa.Column("is_delisted", sa.Boolean(), server_default=sa.false(), nullable=False))
    op.create_index("ix_projects_is_delisted", "projects", ["is_delisted"])


def downgrade() -> None:
    op.drop_index("ix_projects_is_delisted", table_name="projects")
    op.drop_column("projects", "is_delisted")
