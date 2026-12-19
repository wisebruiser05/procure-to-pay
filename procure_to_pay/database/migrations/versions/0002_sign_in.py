"""sign in - each person gets a username and a password hash (the agent page's login).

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


def upgrade() -> None:
    op.add_column('users', sa.Column('username', sa.String(length=60), nullable=True))
    op.add_column('users', sa.Column('password_hash', sa.String(length=200), nullable=True))
    op.create_unique_constraint('uq_users_username', 'users', ['username'])


def downgrade() -> None:
    op.drop_constraint('uq_users_username', 'users', type_='unique')
    op.drop_column('users', 'password_hash')
    op.drop_column('users', 'username')
