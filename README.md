# webaccess-ai

Self-hosted search gateway for AI agents: единая точка поиска с round-robin
по провайдерам (платные free-tier + SearXNG как безлимитное дно).

Контекст, архитектура и правила проекта: [docs/CONTEXT.md](docs/CONTEXT.md)

## Quickstart

```bash
uv sync                              # окружение и зависимости
cp .env.example .env                 # заполнить секреты
docker compose up -d postgres searxng
uv run alembic upgrade head          # схема БД
uv run uvicorn app.main:app --reload
# → http://localhost:8000/healthz
```

## Команды качества (перед каждым коммитом)

```bash
uv run ruff format .
uv run ruff check --fix .
uv run ty check
uv run pytest
```
