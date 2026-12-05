"""Persist The Odds API snapshots and quota metadata.

Revision ID: 0005_odds_snapshots
Revises: 0004_fixture_states
Create Date: 2026-12-05
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0005_odds_snapshots"
down_revision: Union[str, None] = "0004_fixture_states"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("api_usage", sa.Column("credits_used", sa.Integer(), nullable=True))
    op.add_column("api_usage", sa.Column("credits_used_total", sa.Integer(), nullable=True))
    op.add_column("api_usage", sa.Column("credits_remaining", sa.Integer(), nullable=True))
    op.add_column("api_usage", sa.Column("quota_alert", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_table(
        "odds_snapshots",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("fixture_id", sa.Uuid(), nullable=True),
        sa.Column("provider", sa.String(50), nullable=False),
        sa.Column("provider_event_id", sa.String(100), nullable=False),
        sa.Column("bookmaker_key", sa.String(100), nullable=False),
        sa.Column("market", sa.String(100), nullable=False),
        sa.Column("selection", sa.String(100), nullable=False),
        sa.Column("line", sa.Float(), nullable=True),
        sa.Column("line_key", sa.String(30), nullable=False),
        sa.Column("price", sa.Float(), nullable=False),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("is_opening", sa.Boolean(), nullable=False),
        sa.Column("is_closing", sa.Boolean(), nullable=False),
        sa.Column("raw_payload", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["fixture_id"], ["fixtures.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "provider", "provider_event_id", "bookmaker_key", "market", "selection",
            "line_key", "captured_at", name="uq_odds_snapshot_capture",
        ),
    )
    op.create_index("ix_odds_snapshots_fixture_id", "odds_snapshots", ["fixture_id"])
    op.create_index("ix_odds_snapshots_provider_event_id", "odds_snapshots", ["provider_event_id"])
    op.create_index("ix_odds_snapshots_captured_at", "odds_snapshots", ["captured_at"])


def downgrade() -> None:
    op.drop_index("ix_odds_snapshots_captured_at", table_name="odds_snapshots")
    op.drop_index("ix_odds_snapshots_provider_event_id", table_name="odds_snapshots")
    op.drop_index("ix_odds_snapshots_fixture_id", table_name="odds_snapshots")
    op.drop_table("odds_snapshots")
    op.drop_column("api_usage", "quota_alert")
    op.drop_column("api_usage", "credits_remaining")
    op.drop_column("api_usage", "credits_used_total")
    op.drop_column("api_usage", "credits_used")