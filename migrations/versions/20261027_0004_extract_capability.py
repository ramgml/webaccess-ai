"""providers.capability + seed crawl4ai extractor

Revision ID: 0004
Revises: 0003
Create Date: 2026-10-27

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "providers",
        sa.Column(
            "capability",
            sa.String(length=16),
            nullable=False,
            server_default="search",
        ),
    )

    op.execute(
        sa.text(
            """
            INSERT INTO providers
                (type, name, base_url, monthly_quota, capability, reset_day, weight,
                 rps_limit, categories, enabled)
            VALUES
                ('crawl4ai', 'Crawl4AI (self-hosted)', NULL, NULL, 'extract', 1, 1,
                 NULL, '[]'::jsonb, true)
            """
        )
    )


def downgrade() -> None:
    op.execute(sa.text("DELETE FROM providers WHERE type = 'crawl4ai'"))
    op.drop_column("providers", "capability")
