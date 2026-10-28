---
name: webaccess-ai
description: Веб-поиск и извлечение полного текста страниц через собственный шлюз webaccess-ai (round-robin Tavily/Serper/Exa + SearXNG как fallback, HTTP+trafilatura и Crawl4AI для markdown). Используй, когда нужен веб-поиск, свежие новости, картинки, научные статьи или чтение статьи целиком, а также когда надо проверить остатки квот поисковых API.
---

# webaccess-ai — поиск и извлечение страниц

Собственный поисковый шлюз (self-hosted). Один endpoint, единый токен, за ним:
Tavily / Serper (Google SERP) / Exa с квотами, SearXNG как безлимитное дно,
Crawl4AI (self-hosted) для полного текста страниц в markdown.

## Доступ

```
WAI_URL   = https://search-ai-1859.duckdns.org
WAI_TOKEN = at_...   (агентский токен; создать в /admin/tokens)
```

Проверка:

```bash
curl -s "$WAI_URL/healthz"
```

## CLI `wai`

Установка (из репозитория проекта):

```bash
cd /work/projects/webaccess-ai && uv tool install .
# или без установки: uv run wai ...
```

Примеры:

```bash
export WAI_URL=https://search-ai-1859.duckdns.org
export WAI_TOKEN=at_...

wai search "python asyncio" --max-results 3
wai search "openai" --category news --time-range day
wai search "helsinki" --category images
wai search "rust" --provider serper            # принудительный провайдер
wai search "query" --provider tavily,serper     # цепочка
wai extract https://example.com https://python.org/about --save ./pages
wai stats
wai health
wai search "query" --json                       # сырой JSON
```

## MCP (для агентов)

stdio-сервер: `tools/webaccess_mcp.py`, инструменты `web_search`, `web_extract`,
`web_stats`.

Конфиг (пример для OpenCode/Claude-подобных клиентов):

```json
{
  "mcp": {
    "webaccess-ai": {
      "type": "local",
      "command": ["uv", "run", "--with", "mcp", "--with", "httpx",
                  "python", "/work/projects/webaccess-ai/tools/webaccess_mcp.py"],
      "environment": {
        "WAI_URL": "https://search-ai-1859.duckdns.org",
        "WAI_TOKEN": "at_..."
      }
    }
  }
}
```

## Прямые HTTP-вызовы

```bash
curl -s "$WAI_URL/v1/search" \
  -H "X-Search-Token: $WAI_TOKEN" -H "Content-Type: application/json" \
  -d '{"query": "python asyncio", "max_results": 3}'

curl -s "$WAI_URL/v1/extract" \
  -H "X-Search-Token: $WAI_TOKEN" -H "Content-Type: application/json" \
  -d '{"urls": ["https://example.com"]}'

curl -s "$WAI_URL/v1/stats" -H "X-Search-Token: $WAI_TOKEN"
```

## Ответ и тонкости

- Поиск: `provider_used`, `attempts[]` (кто и почему отказал), `results[]`, `took_ms`.
- Extract: `pages[]` с `markdown`, `title`, `success`/`error` по каждому URL (до 10).
  Сначала пробуется обычный HTTP (быстро, 1–2 с), браузер Crawl4AI подключается
  только для страниц, которые не прочитались (JS, антибот, пустое тело).
- Категории: `general`, `news`, `images`, `videos`, `science`, `it`.
  Картинки/видео/наука идут через SearXNG (платные их не умеют).
- Статусы попыток: `ok`, `empty`, `timeout`, `rate_limited`, `exhausted` (квота
  провайдера, ключ исключён до сброса), `blocked` (геоблок/Cloudflare, ключ жив).
- Тяжёлые страницы: extract может занять 20–40 с. Бюджет времени по умолчанию
  растёт с числом URL (60 с на первую волну из 3 страниц, включая холодный старт
  браузера, +20 с на каждую следующую, потолок 120 с); `timeout_s` задавай,
  только если нужно жёстче.
- Если все extract-провайдеры в кулдауне после сбоя, ответ 503 с
  `retry_after_s` и заголовком `Retry-After` — подожди и повтори, а не меняй URL.
- Не более 10 URL за один `/v1/extract`; большой markdown обрезай перед подачей в LLM.
- Если поиск вернул 0 результатов — попробуй другую категорию или `--provider serper`.
