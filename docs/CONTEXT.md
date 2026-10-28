# CONTEXT — webaccess-ai (search gateway)

## Что это
Self-hosted поисковый шлюз для ИИ-агентов. Один endpoint, единая схема ответа,
несколько поисковых провайдеров за ним: платные free-tier (Tavily, Serper, Brave,
Exa) + безлимитный SearXNG как последний эшелон. Развёртывание — docker compose.

## Архитектура
```
Агенты ──HTTPS──► Caddy ──► Gateway (FastAPI) ──┬─► Tavily / Serper / Brave / Exa
                            │                   └─► SearXNG (docker, безлимит)
                            ▼
                      PostgreSQL (провайдеры, ключи, токены, usage)
                      Админка (Jinja2 + HTMX на том же gateway)
```

## Ключевые решения (ADR-lite)
1. Один провайдер на запрос — fan-out («опросить всех») НЕ делаем.
2. По умолчанию weighted round-robin среди кандидатов: enabled + остаток квоты +
   не в cooldown + поддерживает категорию запроса.
3. Провайдер указывается в запросе (`provider: "tavily"` или список-цепочка);
   при явном указании fallback только если `allow_fallback: true`.
4. Политики отказа: HTTP 402/403 → провайдер исключается до сброса квоты
   (день сброса — поле в БД); 429 → короткий cooldown с экспонентой;
   timeout/5xx/пустой ответ → следующий кандидат. Дно цепочки — SearXNG.
5. Ключи провайдеров хранятся в Postgres, шифруются Fernet (мастер-ключ в env);
   из API отдаются только маски.
6. Админка — серверные шаблоны Jinja2 + HTMX, без фронтенд-билда;
   вход по паролю из env, отдельно от агентских токенов.
7. SearXNG — самостоятельный компонент (свой settings.yml), для gateway —
   просто провайдер с бесконечной квотой.
8. Новые провайдеры = один файл-адаптер (~50–100 строк) + запись в БД;
   адаптеры автодискаверятся: provider_type → класс.
9. Extract — цепочка по каждому URL: сначала `http` (httpx + trafilatura, 0.3–2 с,
   часто дешевле и чище браузера), браузер `crawl4ai` получает только те страницы,
   которые не прочитались (JS, антибот, пустое тело). Порядок задаёт `weight`
   провайдера, а не round-robin: дешёвый всегда первый.

## Технологии и инструменты
- Python 3.13, менеджер окружения и зависимостей — **uv** (`uv sync`, `uv run`)
- Линт + формат — **ruff** (`uv run ruff check --fix`, `uv run ruff format`)
- Проверка типов — **ty** (`uv run ty check`), аннотации обязательны во всём new code
- Тесты — **pytest** + **respx** (мок HTTP); у каждого адаптера fixture-тест
- Веб: FastAPI, Pydantic v2, httpx (async), SQLAlchemy 2 (async) + asyncpg + Alembic
- Конфиг инструментов — в `pyproject.toml`

## Команды
```
uv sync                     # установить окружение
uv run ruff format .        # формат
uv run ruff check --fix .   # линт
uv run ty check             # типы
uv run pytest               # тесты
docker compose up -d        # поднять postgres + searxng + caddy + gateway
```

## Структура
app/ (main, config, api/, adapters/, routing/, db/, admin/) · searxng/settings.yml
· Caddyfile · docker-compose.yml · tests/ · .env (вне git)

## API (контракт)
```
POST /v1/search  (header X-Search-Token)
  { query, category, language, max_results, time_range?,
    provider?, allow_fallback?=true, timeout_s?=8 }
→ { provider_used, attempts[], results[{title,url,snippet,content?,score}], took_ms }

POST /v1/extract  (header X-Search-Token)
  { urls[], provider?, allow_fallback?=true, timeout_s?=auto: 60s на первую волну
    (включая холодный старт браузера) + 20s за каждую следующую волну из 3 URL,
    потолок 120 }
→ { provider_used, attempts[], pages[{url,markdown,title?,success,error?}], took_ms }
  503 "all extract providers are cooling down" + retry_after_s + заголовок
  Retry-After, если все провайдеры в паузе после сбоя (а не отсутствуют)

GET /v1/stats — остатки квот, доли провайдеров, ошибки. GET /healthz.
```

## БД (PostgreSQL)
- providers (type, base_url, quota, capability search|extract, reset_day, weight, rps, категории, enabled)
- api_keys (provider_id, ключ Fernet-шифрованный, статус active/exhausted/blocked, exhausted_until)
- agent_tokens (токены агентов для X-Search-Token)
- usage_log (кто, что, статус, latency) — из него квоты и статистика

## Этапы
M1 скелет+compose+GitHub-репо (ramgml/webaccess-ai, private) · M2 /v1/search+searxng
· M3 адаптеры tavily/serper/brave/exa + round-robin · M4 админка ·
M5 extract-слой (Crawl4AI) · M6 hardening. Статус: M1–M6 выполнены и проверены
живьём: поиск через SearXNG, фоллбек платных провайдеров, админка, `/v1/extract`
через self-hosted Crawl4AI (0.27s, markdown), `/v1/stats`, алерты, бэкапы.

## Правила
- Секреты — только в .env; в git не попадают никогда (включая примеры реальных ключей).
- Код, идентификаторы, комментарии — en; документация и общение — ru.
- Перед коммитом pre-commit (установлен в .git/hooks) гоняет ruff format/check,
  ty check, pytest, check-yaml — всё должно быть зелёным.
- Ответ API всегда содержит provider_used и attempts — прозрачность маршрутизации.
