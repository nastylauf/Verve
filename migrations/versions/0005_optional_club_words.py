"""Preserve historical club selections without requiring new ones."""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column("club_slots", "words", nullable=True)


def downgrade():
    op.execute("LOCK TABLE club_slots IN ACCESS EXCLUSIVE MODE")
    op.execute("UPDATE club_slots SET words = '' WHERE words IS NULL")
    op.alter_column("club_slots", "words", nullable=False)
