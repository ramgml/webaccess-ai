"""seed searxng provider

Revision ID: 0002
Revises: 0001
Create Date: 2026-10-27

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        sa.text(
            """
            INSERT INTO providers
                (type, name, base_url, monthly_quota, reset_day, weight,
                 rps_limit, categories, enabled)
            VALUES
                ('searxng', 'SearXNG (self-hosted)', NULL, NULL, 1, 1,
                 NULL, '["general","news","images","videos","science","it"]'::jsonb, true)
            """
        )
    )


def downgrade() -> None:
    op.execute(sa.text("DELETE FROM providers WHERE type = 'searxng'"))
