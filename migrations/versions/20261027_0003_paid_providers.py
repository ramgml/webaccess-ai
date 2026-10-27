"""api_keys.exhausted_until + seed paid search providers

Revision ID: 0003
Revises: 0002
Create Date: 2026-10-27

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "api_keys",
        sa.Column("exhausted_until", sa.DateTime(timezone=True), nullable=True),
    )

    op.execute(
        sa.text(
            """
            INSERT INTO providers
                (type, name, base_url, monthly_quota, reset_day, weight,
                 rps_limit, categories, enabled)
            VALUES
                ('tavily', 'Tavily', NULL, 1000, 1, 1, NULL,
                 '["general","news"]'::jsonb, false),
                ('serper', 'Serper (Google SERP)', NULL, 2500, 1, 1, NULL,
                 '["general","news"]'::jsonb, false),
                ('brave', 'Brave Search', NULL, 2000, 1, 1, 1.0,
                 '["general","news"]'::jsonb, false),
                ('exa', 'Exa', NULL, 500, 1, 1, NULL,
                 '["general"]'::jsonb, false)
            """
        )
    )


def downgrade() -> None:
    op.execute(sa.text("DELETE FROM providers WHERE type IN ('tavily', 'serper', 'brave', 'exa')"))
    op.drop_column("api_keys", "exhausted_until")
