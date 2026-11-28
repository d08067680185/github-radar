"""project_aliases table（改名仓库旧链接跳转）

Revision ID: i0a5f7c4d392
Revises: h9d4e6f3g281
Create Date: 2026-11-29

"""
from alembic import op
import sqlalchemy as sa

revision = "i0a5f7c4d392"
down_revision = "h9d4e6f3g281"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "project_aliases",
        sa.Column("old_full_name", sa.String(255), primary_key=True),
        sa.Column("project_id", sa.BigInteger(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("project_aliases")
