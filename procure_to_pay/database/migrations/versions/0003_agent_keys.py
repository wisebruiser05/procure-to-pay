"""agent keys: a key issued when a person signs in to the agent app.

  api_keys.kind        'personal' (made by the Admin, works until revoked) or 'agent' (agent app sign-in)
  api_keys.expires_at  when an agent key stops working (60 minutes after sign-in); empty for personal keys

Revision ID: 0003
Revises: 0002
Created: 2026-12-19
"""
from alembic import op
import sqlalchemy as sa

revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('api_keys', sa.Column('kind', sa.String(length=10), nullable=False, server_default='personal'))
    op.add_column('api_keys', sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column('api_keys', 'expires_at')
    op.drop_column('api_keys', 'kind')
