"""Add alerts."""

from alembic import op
import sqlalchemy as sa


revision = "a63e1249c8b7"
down_revision = "87c0da4bd312"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "alerts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("alert_id", sa.Text(), nullable=True),
        sa.Column("timestamp", sa.DateTime(timezone=False), nullable=False),
        sa.Column("locality_he", sa.Text(), nullable=False),
        sa.Column("locality_en", sa.Text(), nullable=True),
        sa.Column("import_key", sa.String(64), nullable=False),
        sa.UniqueConstraint("import_key", name="uq_alerts_import_key"),
    )
    op.create_index(
        "ix_alerts_locality_he_timestamp",
        "alerts",
        ["locality_he", "timestamp"],
    )


def downgrade() -> None:
    op.drop_index("ix_alerts_locality_he_timestamp", table_name="alerts")
    op.drop_table("alerts")
