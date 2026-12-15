"""Subscription ledger, usage."""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE users ADD COLUMN trial_claimed_at timestamptz")
    op.execute("""CREATE TABLE subscription_history (
        operation_id varchar PRIMARY KEY,
        user_id bigint NOT NULL REFERENCES users ON DELETE CASCADE,
        source varchar NOT NULL, granted_at timestamptz NOT NULL, starts_at timestamptz NOT NULL,
        expires_at timestamptz NOT NULL)""")
    op.execute("CREATE INDEX history_user ON subscription_history(user_id, granted_at)")
    op.execute("""CREATE TABLE usage_counters (user_id bigint REFERENCES users ON DELETE CASCADE,
        feature varchar, period date, used integer NOT NULL,
        PRIMARY KEY(user_id,feature,period))""")


def downgrade():
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT FROM subscription_history
        UNION ALL SELECT FROM usage_counters
        UNION ALL SELECT FROM users WHERE trial_claimed_at IS NOT NULL)
        THEN RAISE EXCEPTION 'subscription data exists'; END IF; END $$""")
    for table in ("usage_counters", "subscription_history"):
        op.drop_table(table)
    op.drop_column("users", "trial_claimed_at")
