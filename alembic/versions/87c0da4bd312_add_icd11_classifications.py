"""Add the ICD-11 catalog and ordered response classifications."""

from alembic import op
import sqlalchemy as sa


revision = "87c0da4bd312"
down_revision = "74e57fb913ad"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "icd11_groups",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("survey_terms", sa.JSON(), nullable=False),
    )
    op.create_table(
        "icd11_diagnoses",
        sa.Column("code", sa.Text(), primary_key=True),
        sa.Column("group_id", sa.Text(), sa.ForeignKey("icd11_groups.id"), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("wording_he", sa.Text()),
        sa.Column("search_terms", sa.JSON(), nullable=False),
        sa.Column("abbreviations", sa.JSON(), nullable=False),
        sa.Column("survey_terms", sa.JSON(), nullable=False),
        sa.Column("review_terms", sa.JSON(), nullable=False),
        sa.UniqueConstraint("group_id", "code"),
    )
    op.create_table(
        "response_diagnoses",
        sa.Column("response_id", sa.Integer(), sa.ForeignKey("responses.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("position", sa.Integer(), primary_key=True),
        sa.Column("group_id", sa.Text(), sa.ForeignKey("icd11_groups.id"), nullable=False),
        sa.Column("diagnosis_code", sa.Text()),
        sa.Column("label", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["group_id", "diagnosis_code"], ["icd11_diagnoses.group_id", "icd11_diagnoses.code"]
        ),
        sa.CheckConstraint("position > 0"),
    )


def downgrade():
    op.drop_table("response_diagnoses")
    op.drop_table("icd11_diagnoses")
    op.drop_table("icd11_groups")
