"""manager employee assignments and campaign target selection"""
from alembic import op
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("users") as batch_op:
        batch_op.add_column(sa.Column("manager_id", sa.String(length=32), nullable=True))
        batch_op.create_foreign_key("fk_users_manager_id_users", "users", ["manager_id"], ["id"], ondelete="SET NULL")
    op.create_index("ix_users_manager_id", "users", ["manager_id"])
    op.add_column("campaigns", sa.Column("target_ids", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("campaigns", "target_ids")
    op.drop_index("ix_users_manager_id", table_name="users")
    with op.batch_alter_table("users") as batch_op:
        batch_op.drop_constraint("fk_users_manager_id_users", type_="foreignkey")
        batch_op.drop_column("manager_id")
