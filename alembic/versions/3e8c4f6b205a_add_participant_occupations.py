"""Save automatic participant occupation classifications."""

from alembic import op
import sqlalchemy as sa


revision = "3e8c4f6b205a"
down_revision = "59f1ce974a2b"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "participant_occupations",
        sa.Column("subject_id", sa.Integer(),
                  sa.ForeignKey("participants.subject_id", ondelete="CASCADE"), primary_key=True),
        sa.Column("occupation_answer", sa.Text()),
        *[sa.Column(name, sa.Text(), nullable=False) for name in (
            "major_code", "major_group_he", "first_group_code", "first_group_he",
            "second_group_code", "second_group_he",
        )],
    )


def downgrade():
    op.drop_table("participant_occupations")
