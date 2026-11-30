"""store AI campaign draft details with pending AI templates"""
from alembic import op
import sqlalchemy as sa


revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("templates") as batch_op:
        batch_op.add_column(sa.Column("generated_campaign_name", sa.String(length=120), nullable=True))
        batch_op.add_column(sa.Column("generated_campaign_description", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("generated_campaign_target_ids", sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column("generated_campaign_id", sa.String(length=32), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("templates") as batch_op:
        batch_op.drop_column("generated_campaign_id")
        batch_op.drop_column("generated_campaign_target_ids")
        batch_op.drop_column("generated_campaign_description")
        batch_op.drop_column("generated_campaign_name")
