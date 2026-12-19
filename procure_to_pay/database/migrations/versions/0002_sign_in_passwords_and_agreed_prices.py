"""sign-in passwords, agreed prices, and an audit log that cannot be emptied.

  1. users get a password hash (scrypt, never the password itself) and the time they last signed in;
  2. items get the agreed unit price from the supplier's contract, so a purchase order can be checked
     against the contract (procurement-policy.pdf §PR-3.2);
  3. the audit log already refused UPDATE and DELETE (0001); now it also refuses TRUNCATE, the SQL
     command that empties a whole table in one go.

Revision ID: 0002
Revises: 0001
Created: 2026-12-19
"""
from alembic import op
import sqlalchemy as sa

revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None

REFUSE_TRUNCATE_TRIGGER = """
CREATE TRIGGER audit_events_cannot_be_emptied BEFORE TRUNCATE ON audit_events
FOR EACH STATEMENT EXECUTE FUNCTION refuse_audit_change();
"""


def upgrade() -> None:
    op.add_column('items', sa.Column('agreed_unit_price', sa.Numeric(precision=14, scale=2), nullable=True))
    op.add_column('users', sa.Column('password_hash', sa.String(length=200), nullable=True))
    op.add_column('users', sa.Column('last_signed_in_at', sa.DateTime(timezone=True), nullable=True))
    op.execute(REFUSE_TRUNCATE_TRIGGER)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS audit_events_cannot_be_emptied ON audit_events")
    op.drop_column('users', 'last_signed_in_at')
    op.drop_column('users', 'password_hash')
    op.drop_column('items', 'agreed_unit_price')
