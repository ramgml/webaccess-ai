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

## API

```bash
uv run python -m app.cli create-token "my agent"   # токен показывается один раз
uv run python -m app.cli add-key tavily tvly-...   # ключ шифруется в БД, провайдер включается

curl -s http://localhost:8000/v1/search \
  -H "X-Search-Token: at_..." \
  -H "Content-Type: application/json" \
  -d '{"query": "searxng", "max_results": 3}'
```

Ответ: `provider_used`, `attempts[]` (кто и почему отказал), `results[]`, `took_ms`.
Провайдер можно задать явно: `"provider": "searxng"` или цепочкой `["tavily","serper"]`.

### Полный текст страниц

```bash
curl -s http://localhost:8000/v1/extract \
  -H "X-Search-Token: at_..." \
  -H "Content-Type: application/json" \
  -d '{"urls": ["https://example.com/article"]}'
```

→ `pages[]` с markdown каждого URL.
Цепочка по каждой странице: сначала обычный HTTP-запрос + trafilatura (0.3–2 с,
основной контент без навигации), и только если страница не прочиталась (JS-рендер,
антибот, пустое тело) — она уходит в Crawl4AI с браузером. Ошибки по отдельным
страницам приходят в `pages[].success/error`, а не валят весь запрос.

### Статусы попыток

`ok` · `partial` (часть страниц прочитана, остальные ушли дальше по цепочке) ·
`empty` · `timeout` · `rate_limited` (429, кулдаун) · `exhausted` (402/403 с
JSON-ошибкой — ключ исключается до сброса квоты) · `blocked` (403 с HTML-страницей:
геоблок/Cloudflare — ключ НЕ сжигается, кулдаун 5 мин) · `no_key` · `http_error`.

## Админка

`http://localhost:8000/admin` — вход по паролю `ADMIN_PASSWORD` из `.env`.
Дашборд квот, провайдеры (вкл/выкл, квоты), ключи (добавление/сброс), токены агентов,
лог запросов. HTMX для инлайн-переключения провайдеров.

## Инструменты для агентов

| Инструмент | Как запустить |
|---|---|
| **CLI `wai`** | `uv tool install .` → `wai search "query"`, `wai extract URL`, `wai stats` |
| **MCP-сервер** | `tools/webaccess_mcp.py` → инструменты `web_search`, `web_extract`, `web_stats` |
| **Скилл** | `skills/webaccess-ai/SKILL.md` (симлинк в `~/.config/opencode/skills/`) |

Переменные окружения для клиентов: `WAI_URL` (адрес шлюза) и `WAI_TOKEN`
(агентский токен из `/admin/tokens`).

## Деплой на VPS

```bash
cp .env.example .env            # заполнить секреты
openssl rand -hex 32            # вставить в searxng/settings.yml -> server.secret_key
docker compose up -d --build
docker compose run --rm gateway uv run --no-dev alembic upgrade head
```

Плановая миграция на `hermes-orenda` (target override, Caddy, restore и
rollback): [docs/migrations/2026-11-24-hermes-orenda.md](docs/migrations/2026-11-24-hermes-orenda.md).

### Бэкапы

```bash
./scripts/backup_postgres.sh    # дамп в ./backups, хранит 14 дней
# cron: 0 3 * * * cd /srv/webaccess-ai && ./scripts/backup_postgres.sh >> backups/backup.log 2>&1
```

### Алерты

`ALERT_WEBHOOK_URL` в `.env` — JSON-POST при исчерпании квоты провайдера
(`{"event":"key_exhausted","provider":"tavily","until":"..."}`). Пусто = выключено.

### Crawl4AI

Сервис требует `CRAWL4AI_API_TOKEN` (иначе образ намеренно слушает только loopback
и published-порты не работают). Сгенерировать: `openssl rand -hex 24`, вписать в `.env`.
Для запуска gateway вне docker добавьте тот же токен как `CRAWL4AI_TOKEN`.

Браузер живёт между запросами (холодный старт ~40 с, прогретый ~7 с), но сам не
убирает страницы, которые не догрузились: клиентский таймаут отменяет только наш
HTTP-вызов. Поэтому `page_timeout=30s` уходит в каждом запросе (сервер сам
закрывает зависшую страницу), а на хосте включены два таймера:

```bash
# раз в сутки перезапуск (страховка от накопленных процессов и утечек)
sudo cp deploy/systemd/webaccess-crawl4ai-*.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now webaccess-crawl4ai-restart.timer webaccess-crawl4ai-warmup.timer
```

`webaccess-crawl4ai-warmup.timer` раз в 10 минут дёргает `scripts/crawl4ai_warmup.sh`
(рендер одной лёгкой страницы), чтобы первый JS/антибот-запрос не платил за
холодный старт. Прогрев стоит ~0,4 ГБ RSS и ~1,5% CPU, включать его имеет смысл
только если браузерные страницы идут потоком.


## Команды качества (перед каждым коммитом)

```bash
uv run pre-commit install     # один раз: вешает хуки на git commit
uv run pre-commit run --all-files
```

Хуки: ruff (fix + format), ty, pytest, check-yaml, защита от больших файлов.
То же можно гонять вручную:

```bash
uv run ruff format .
uv run ruff check --fix .
uv run ty check
uv run pytest
```
