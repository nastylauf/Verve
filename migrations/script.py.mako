"""${message}"""

from alembic import op
import sqlalchemy as sa
${imports or ''}

revision = ${repr(up_revision)}
down_revision = ${repr(down_revision)}
branch_labels = None
depends_on = None


def upgrade():
    ${upgrades or 'pass'}


def downgrade():
    ${downgrades or 'pass'}
