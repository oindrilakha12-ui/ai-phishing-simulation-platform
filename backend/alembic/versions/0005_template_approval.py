"""require review for AI generated templates"""
from alembic import op
import sqlalchemy as sa


revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("templates") as batch_op:
        batch_op.add_column(sa.Column("approval_status", sa.String(length=12), nullable=False,
                                      server_default="approved"))
        batch_op.add_column(sa.Column("approved_by", sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("review_note", sa.Text(), nullable=True))
    op.create_index("ix_templates_approval_status", "templates", ["approval_status"])


def downgrade() -> None:
    op.drop_index("ix_templates_approval_status", table_name="templates")
    with op.batch_alter_table("templates") as batch_op:
        batch_op.drop_column("review_note")
        batch_op.drop_column("approved_at")
        batch_op.drop_column("approved_by")
        batch_op.drop_column("approval_status")
