# Целевой пакет hermes-orenda

Файлы для переноса `webaccess-ai` с `code-factory` на `hermes-orenda`
(`omniroute-big`). Полная последовательность с DNS, quiesce, restore и
rollback — в
[`docs/migrations/2026-11-24-hermes-orenda.md`](../../docs/migrations/2026-11-24-hermes-orenda.md).
Здесь описана только механика файлов из этого каталога.

Сами по себе эти файлы ничего не меняют на удалённых хостах.

## Файлы

| Файл | Назначение |
|---|---|
| `docker-compose.hermes.yml` | Compose override: без встроенного Caddy, gateway только на loopback, pinned-образы, изолированные имена, лимиты |
| `Caddyfile.webaccess` | Append-only production site для системного Caddy (с managed-маркерами) |
| `Caddyfile.webaccess.maintenance` | Тот же site, но с контролируемым `503` на время DNS/data rollback |
| `caddy_site.sh` | `prepare`/`activate`/`maintenance`/`rollback` с SHA-256 guard и validate-before-reload |
| `check_config.py` | Проверяет все целевые profiles и (если доступно) синтаксис Caddy |
| `check_dns_source.sh` | Read-only gate: production-имя всё ещё указывает на source; multi-resolver, обязательный `dig` |
| `check_images.sh` | Read-only gate: image ID на target совпадают с аудитом source |
| `check_target_env.py` | Секретный gate target `.env` без вывода значений + fingerprint `FERNET_KEY` |
| `preflight_guard.py` | Non-destructive guard writers для `webaccess_preflight`, обеих БД и контейнеров |
| `scripts/` | Target-скрипты warmup/restart/backup с полным Compose invocation |
| `systemd/` | Target-юниты и таймеры; включаются только после smoke и проверенного restore |

## Compose profiles

Всегда используйте базовый файл вместе с этим override. Запускать базовый файл
на target отдельно запрещено: в нём есть встроенный Caddy и mutable-теги.
Полный invocation всегда содержит оба `-f` и явный project name:

```bash
cd /srv/webaccess-ai
COMPOSE=(docker compose --project-directory /srv/webaccess-ai \
  --project-name webaccess-ai-hermes \
  -f /srv/webaccess-ai/docker-compose.yml \
  -f /srv/webaccess-ai/deploy/hermes/docker-compose.hermes.yml)

# только инфраструктура
"${COMPOSE[@]}" --profile hermes up -d postgres searxng crawl4ai

# preflight gateway, отдельная preflight-БД, loopback :8001
"${COMPOSE[@]}" --profile hermes --profile preflight up -d gateway-preflight

# production gateway, loopback :8000
"${COMPOSE[@]}" --profile hermes --profile production up -d gateway
```

Сервис `caddy` из базового файла отнесён к profile `builtin-caddy`. Никогда не
включайте этот profile на `hermes-orenda`: системный Caddy занимает `80/443` и
обслуживает чужие маршруты Orenda/Hermes.

Секреты времени выполнения остаются в `.env` на target и передаются по
согласованному секретному каналу. В этом пакете их нет. Не выполняйте команды,
которые печатают файл или подставляют его значения в логи.

## Образы

Внешние сервисы используют точные digest'ы source. Gateway — локальный образ,
собранный на source; публичного registry digest у него нет, поэтому образ
переносится побайтово:

```bash
# source -> target, через SSH
ssh code-factory 'docker save webaccess-ai-gateway:latest' \
  | ssh hermes-orenda 'docker load'

ssh hermes-orenda \
  'docker tag webaccess-ai-gateway:latest webaccess-ai-gateway:sha-49ecf9f'
```

Не пересобирайте gateway на target, если только отдельное изменение не
зафиксирует базовый образ по digest и не докажет воспроизводимость. В
`Dockerfile` используется mutable-тег `uv:python3.13-bookworm-slim`, поэтому
пересборка не гарантирует тот же образ, что прошёл аудит.

Внешние образы тяните явно (gateway не pullable):

```bash
cd /srv/webaccess-ai
COMPOSE=(docker compose --project-directory /srv/webaccess-ai \
  --project-name webaccess-ai-hermes \
  -f /srv/webaccess-ai/docker-compose.yml \
  -f /srv/webaccess-ai/deploy/hermes/docker-compose.hermes.yml)
"${COMPOSE[@]}" --profile hermes pull postgres searxng crawl4ai
deploy/hermes/check_images.sh
```

## Проверки

```bash
# compose profiles + pinned-образы + порты + лимиты + синтаксис Caddy (если есть)
python3 deploy/hermes/check_config.py

# опционально: падать, а не пропускать, если нет валидатора Caddy
HERMES_CONFIG_REQUIRE_CADDY=1 python3 deploy/hermes/check_config.py

# gate перед cutover: OK по всем resolver'ам и public healthz
deploy/hermes/check_dns_source.sh

# после перевода source в maintenance проверяем только DNS:
SKIP_HEALTH=1 deploy/hermes/check_dns_source.sh
```

`check_config.py` больше не использует Docker fallback: `DOCKER_HOST`/context
может указывать на production, и случайный `docker run` создал бы контейнер на
удалённом хосте. Если локального `caddy` нет, скрипт печатает `SKIP` и просит
явную target-команду. Проверить snippet собственным Caddy target, не создавая
там файл, можно через stdin (read-only):

```bash
ssh hermes-orenda 'caddy validate --config - --adapter caddyfile' \
  < deploy/hermes/Caddyfile.webaccess
```

`check_dns_source.sh` требует `dig` и минимум два независимых resolver'а.
getent-fallback (`DNS_ALLOW_GETENT=1`) существует только для локальных фикстур:
он парсит первое поле `getent ahostsv4` (`IP STREAM host`) и dedup'ит адреса, но
не является production gate.

## Секретный gate target

`.env` на target обязателен, owner/mode `0600`. Гейт не печатает значения и
проверяет `FERNET_KEY`, `ADMIN_PASSWORD`, `POSTGRES_PASSWORD`,
`CRAWL4AI_API_TOKEN` на непустоту и отсутствие дефолтов, а также SearXNG
`server.secret_key` и права файла:

```bash
ssh code-factory 'python3 - fingerprint --env-file /srv/webaccess-ai/.env' \
  < deploy/hermes/check_target_env.py      # 64-hex, без значения ключа

ssh hermes-orenda 'python3 /srv/webaccess-ai/deploy/hermes/check_target_env.py check \
  --env-file /srv/webaccess-ai/.env \
  --searxng-settings /srv/webaccess-ai/searxng/settings.yml \
  --owner root \
  --expected-fernet-fingerprint <hex>'
```

`--dummy` предназначен только для локальных фикстур и отказывается работать при
`HERMES_TARGET_ENV_PRODUCTION=1`.

## Активация и rollback Caddy

В системном Caddyfile есть другие production-маршруты. Никогда не заменяйте
его файлом `Caddyfile.webaccess`: `caddy_site.sh` строит candidate append-only,
фиксирует SHA-256 baseline/candidate, валидирует весь файл и устанавливает его
атомарно.

```bash
# host: hermes-orenda
cd /srv/webaccess-ai
deploy/hermes/caddy_site.sh prepare
```

`prepare` сохраняет baseline в `/root/webaccess-migration/Caddyfile.baseline`
(mode `0600`), строит `Caddyfile.candidate` и пишет `*.sha256`. Если baseline уже
есть, текущий Caddyfile обязан совпадать с ним; иначе — abort и новый prepare
после review.

Перед `activate` скрипт повторно сверяет hash baseline/candidate с sidecar,
требует, чтобы текущий Caddyfile всё ещё совпадал с baseline, и только затем
делает atomic install + `systemctl reload caddy`. Дрейф после prepare — abort без
активации устаревшего candidate.

### Сценарий A — DNS-01 или заранее подготовленный сертификат

Ранний health 200 на `:8000` невозможен, пока production gateway не запущен, а
preflight gateway слушает `:8001`. Поэтому порядок такой: сначала target gateway
на `:8000`, затем активация Caddy, затем bounded wait на TLS/health 200 через
`--resolve`, и только потом DNS switch.

Если нужен DNS-01 или локальный сертификат, подготовьте **некоммитимую** копию
snippet с `tls` внутри managed block и передайте её через `SNIPPET`:

```bash
# host: hermes-orenda
set -euo pipefail
cd /srv/webaccess-ai
TARGET_STATE=/root/webaccess-migration
SNIPPET="$TARGET_STATE/Caddyfile.webaccess.dns01" deploy/hermes/caddy_site.sh prepare
deploy/hermes/caddy_site.sh activate

deadline=$((SECONDS + 180))
until curl -fsS --resolve search-ai-1859.duckdns.org:443:185.250.181.70 \
    https://search-ai-1859.duckdns.org/healthz >/dev/null; do
  (( SECONDS < deadline )) || {
    echo "STOP: TLS/health timeout"; deploy/hermes/caddy_site.sh rollback; exit 1; }
  sleep 5
done
```

Не кладите DNS credentials и приватные ключи в этот репозиторий.

### Сценарий B — HTTP-01 / TLS-ALPN-01 после переключения DNS (default)

До switch — только `prepare`, без `activate`: иначе ACME пойдёт против старого
DNS и может уйти в retry/backoff. После подтверждения A-записи на нескольких
resolver'ах:

```bash
# host: hermes-orenda
set -euo pipefail
cd /srv/webaccess-ai
deploy/hermes/caddy_site.sh activate
deadline=$((SECONDS + 180))
until curl -fsS --resolve search-ai-1859.duckdns.org:443:185.250.181.70 \
    https://search-ai-1859.duckdns.org/healthz >/dev/null; do
  (( SECONDS < deadline )) || {
    echo "STOP: certificate/health timeout; rolling back Caddy";
    deploy/hermes/caddy_site.sh rollback; exit 1; }
  sleep 5
done
```

Bounded wait обязателен: без него ошибка ACME оставляет Caddy в бесконечном
retry.

### Maintenance 503 и rollback

`maintenance` подставляет в managed block ответ `503` и сохраняет чужие
маршруты. Используйте его при data rollback: stale DNS-клиенты не должны попасть
на target gateway.

```bash
# host: hermes-orenda
cd /srv/webaccess-ai
deploy/hermes/caddy_site.sh maintenance
```

`rollback` сверяет текущий Caddyfile с активированным candidate. Если файл
совпадает — восстанавливает baseline. Если Caddyfile изменился извне — не
кладёт старый baseline поверх чужих правок, а удаляет только managed block из
актуального файла, валидирует результат и перезагружает Caddy. Изменение
соседних маршрутов требует review и `ALLOW_NEIGHBOR_DRIFT=1`.

```bash
# host: hermes-orenda
cd /srv/webaccess-ai
deploy/hermes/caddy_site.sh rollback
systemctl is-active caddy
```

После reload проверьте чужие routes из migration record. В сценарии B не
активируйте site снова, пока не решены вопросы DNS и data rollback.

## Target timers и backups

Юниты в `deploy/hermes/systemd/` используют полный Compose invocation (оба `-f`,
project `webaccess-ai-hermes`), поэтому старые source-команды с
`WorkingDirectory=/srv/webaccess-ai` + `docker compose restart` на target
неприменимы.

- warmup выполняется внутри Crawl4AI container через Compose network: target не
  публикует `11235`, а токен остаётся в окружении контейнера;
- restart идёт через оба Compose-файла;
- backup вызывает `pg_dump`/`pg_restore -l` внутри postgres container с
  `POSTGRES_USER`/`POSTGRES_DB`, пишет `umask 077` в каталог `0700`, атомарно
  публикует dump и SHA-256.

Таймеры включаются **только после** зелёного smoke и успешного тестового
restore свежего target backup (runbook, раздел 5). Warmup/restart source-таймеры
на target не устанавливаются.

## Граница production

Эти файлы только подготовлены, проверены и закоммичены. При подготовке не
останавливались контейнеры, не менялись DNS-записи, не выполнялись
`pg_dump`/restore и не копировались секреты.
