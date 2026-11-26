"""Add the medication reference table."""

from alembic import op
import sqlalchemy as sa


revision = "59f1ce974a2b"
down_revision = "a3b84d0e216f"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "drugs",
        sa.Column("registration_number", sa.Text(), primary_key=True),
        sa.Column("name_he", sa.Text()),
        sa.Column("name_en", sa.Text()),
        sa.Column("active_ingredients", sa.Text()),
        sa.Column("atc_main_group_code", sa.Text()),
        sa.Column("atc_main_group", sa.Text()),
        sa.Column("atc_therapeutic_subgroup_code", sa.Text()),
        sa.Column("atc_therapeutic_subgroup", sa.Text()),
        sa.Column("atc_chemical_subgroup_code", sa.Text()),
        sa.Column("atc_chemical_subgroup", sa.Text()),
        sa.Column("atc_product_code", sa.Text()),
        sa.Column("atc_product_class", sa.Text()),
        sa.Column("atc_classification_status", sa.Text()),
        sa.Column("candidate_atc_codes", sa.Text()),
    )


def downgrade():
    op.drop_table("drugs")
