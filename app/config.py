"""Application configuration loaded from environment / .env file."""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: str = "dev"
    database_url: str = "postgresql+asyncpg://gateway:gateway@localhost:5432/gateway"
    searxng_url: str = "http://localhost:8080"
    crawl4ai_url: str = "http://localhost:11235"
    # shared bearer token for the self-hosted Crawl4AI server (required by it)
    crawl4ai_token: str = ""
    admin_password: str = "change-me"
    fernet_key: str = ""
    auth_header: str = "X-Search-Token"
    # optional JSON webhook for alerts (key exhausted, all providers down)
    alert_webhook_url: str = ""


settings = Settings()
