"""ORM models: providers, api_keys, agent_tokens, usage_log."""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Provider(Base):
    """A search provider (tavily, serper, brave, searxng, ...)."""

    __tablename__ = "providers"

    id: Mapped[int] = mapped_column(primary_key=True)
    # adapter key, e.g. "tavily", "serper", "searxng"
    type: Mapped[str] = mapped_column(String(32), unique=True)
    name: Mapped[str] = mapped_column(String(128))
    base_url: Mapped[str | None] = mapped_column(String(512))
    # monthly request quota; NULL = unlimited (e.g. self-hosted searxng)
    monthly_quota: Mapped[int | None] = mapped_column(Integer)
    # search | extract
    capability: Mapped[str] = mapped_column(String(16), default="search", server_default="search")
    # day of month when the quota counter resets
    reset_day: Mapped[int] = mapped_column(Integer, default=1)
    weight: Mapped[int] = mapped_column(Integer, default=1)
    rps_limit: Mapped[float | None] = mapped_column(Float)
    categories: Mapped[list[str]] = mapped_column(JSONB, default=lambda: ["general"])
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ApiKey(Base):
    """Encrypted API key of a provider (Fernet; master key lives in env)."""

    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(primary_key=True)
    provider_id: Mapped[int] = mapped_column(
        ForeignKey("providers.id", ondelete="CASCADE"), index=True
    )
    key_encrypted: Mapped[str] = mapped_column(Text)
    # short human-readable form, e.g. "tvly-...f4a2"
    key_mask: Mapped[str] = mapped_column(String(64))
    # active | exhausted | blocked
    status: Mapped[str] = mapped_column(String(16), default="active")
    # set when a provider answers 402/403: the key is skipped until this moment
    exhausted_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class AgentToken(Base):
    """Auth token for agents calling the gateway (X-Search-Token)."""

    __tablename__ = "agent_tokens"

    id: Mapped[int] = mapped_column(primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    comment: Mapped[str | None] = mapped_column(String(256))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class UsageLog(Base):
    """One row per search attempt; quotas and stats are derived from here."""

    __tablename__ = "usage_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    agent_token_id: Mapped[int | None] = mapped_column(
        ForeignKey("agent_tokens.id", ondelete="SET NULL")
    )
    provider_id: Mapped[int | None] = mapped_column(
        ForeignKey("providers.id", ondelete="SET NULL"), index=True
    )
    query: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(String(32), default="general")
    # ok | exhausted | rate_limited | error | empty
    status: Mapped[str] = mapped_column(String(32))
    http_status: Mapped[int | None] = mapped_column(Integer)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
