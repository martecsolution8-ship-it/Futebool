"""Add INTERRUPTED fixture state.

Revision ID: 0006_fixture_interrupted
Revises: 0005_odds_snapshots
Create Date: 2026-12-05
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0006_fixture_interrupted"
down_revision: Union[str, None] = "0005_odds_snapshots"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        # Aditivo e idempotente: não toca nas linhas existentes.
        op.execute("ALTER TYPE fixture_status ADD VALUE IF NOT EXISTS 'INTERRUPTED'")


def downgrade() -> None:
    # O PostgreSQL não remove valores de enum; os jogos históricos mantêm o valor.
    pass
