"""seed plain HTTP extractor (cheap first link of the extract chain)

Revision ID: 0005
Revises: 0004
Create Date: 2026-10-28

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # weight 10 vs 1 on crawl4ai: /v1/extract tries the browserless fetch first
    # and only renders pages it could not read (JS, anti-bot, empty body).
    op.execute(
        sa.text(
            """
            INSERT INTO providers
                (type, name, base_url, monthly_quota, capability, reset_day, weight,
                 rps_limit, categories, enabled)
            VALUES
                ('http', 'Plain HTTP fetch', NULL, NULL, 'extract', 1, 10,
                 NULL, '[]'::jsonb, true)
            ON CONFLICT (type) DO NOTHING
            """
        )
    )


def downgrade() -> None:
    op.execute(sa.text("DELETE FROM providers WHERE type = 'http'"))
