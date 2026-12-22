"""Track availability responses and final attendance."""
from alembic import op
import sqlalchemy as sa

revision = "0002_responses"
down_revision = "4cd4b768f22f"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "event_responses",
        sa.Column("event_id", sa.Integer, sa.ForeignKey("events.id"), primary_key=True),
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("availability", sa.String),
        sa.Column("attendance", sa.String),
    )
    op.execute("""INSERT INTO event_responses (event_id, user_id, availability)
                  SELECT DISTINCT w.event_id, u.id, 'available'
                  FROM windows w JOIN users u ON u.username = w.user""")


def downgrade():
    op.drop_table("event_responses")
