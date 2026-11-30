"""department-bound invites and one manager per department"""
from alembic import op
import sqlalchemy as sa


revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Organization-wide and platform administrators are not members of one department.
    op.execute("UPDATE users SET department_id = NULL WHERE role IN ('org_admin', 'super_admin')")
    with op.batch_alter_table("invites") as batch_op:
        batch_op.add_column(sa.Column("department_id", sa.String(length=32), nullable=True))
        batch_op.create_foreign_key("fk_invites_department_id_departments", "departments",
                                    ["department_id"], ["id"])
    op.create_index(
        "uq_manager_department",
        "users",
        ["org_id", "department_id"],
        unique=True,
        sqlite_where=sa.text("role = 'manager' AND department_id IS NOT NULL AND deleted_at IS NULL"),
        postgresql_where=sa.text("role = 'manager' AND department_id IS NOT NULL AND deleted_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_manager_department", table_name="users")
    with op.batch_alter_table("invites") as batch_op:
        batch_op.drop_constraint("fk_invites_department_id_departments", type_="foreignkey")
        batch_op.drop_column("department_id")
