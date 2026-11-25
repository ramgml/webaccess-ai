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
| `caddy_site.sh` | `prepare`/`activate`/`maintenance`/`rollback`/`check-production`: state machine, сохранённый production block и TLS mode, SHA-256 sidecars, validate-before-reload, atomic install с сохранением owner/mode |
| `swap_source_db.sh` | Fail-closed swap `webaccess_rollback` → рабочая БД на source с prechecks и компенсацией неудачного второго rename |
| `recover_issuance_failure.sh` | `cleanup`/`target`/`source`: guarded recovery после ACME/TLS issuance failure — `cleanup` сначала стоп обоих gateway, затем `TLS_FAILURE=1 rollback` с накоплением rc; `target`/`source` проверяют marker, отсутствие managed block, остановленный gateway и dump/snapshot до DNS switch |
| `rollforward_failure.sh` | Failure-ветка roll-forward: сам собирает Compose, возвращает Caddy в `maintenance` (или `rollback` при `state.tls_failed`) и останавливает gateway |
| `compare_preflight_snapshot.sh` | Детерминированное сравнение preflight: schema+invariants всегда, exact logical diff только если source не менялся во время dump |
| `wait_target_health.sh` | Bounded TLS/health wait под внешним `timeout 180`; non-zero = rollback Caddy, DNS/data не трогать |
| `sql/snapshot.sql` | Read-only snapshot providers/api_keys/agent_tokens/usage_log/alembic без query text и секретов |
| `sql/snapshot_schema.sql` | Read-only schema snapshot (tables/columns/indexes/constraints/sequences/alembic) для preflight |
| `sql/snapshot_invariants.sql` | Абсолютные инварианты restored БД: версия, orphans, пустые key mask, duplicate provider type |
| `check_config.py` | Проверяет все целевые profiles и (если доступно) синтаксис Caddy |
| `check_dns_source.sh` | Read-only gate: production-имя всё ещё указывает на source; multi-resolver, обязательный `dig` |
| `check_images.sh` | Read-only gate: image ID на target совпадают с аудитом source |
| `check_target_env.py` | Секретный gate target `.env` без вывода значений + fingerprint `FERNET_KEY` |
| `preflight_guard.py` | Fail-closed guard writers: `preflight`/`final` без изменений, `freeze` завершает только `idle` сессии в обеих БД и перепроверяет их отсутствие; сам передаёт `--profile hermes --profile production --profile preflight`, так что работает без ambient `COMPOSE_PROFILES` |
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

`--profile` только объявляет сервисы, но не запускает их. Guard'ы
(`preflight_guard.py`) передают нужные profile'и сами, поэтому документированные
команды не требуют ambient `COMPOSE_PROFILES`.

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
фиксирует baseline/candidate и state, проверяет записанные SHA-256 обычным
`sha256sum -c`, валидирует весь файл, устанавливает его атомарно с сохранением
owner/mode текущего Caddyfile и только затем делает `systemctl reload caddy`.

Скрипт отказывается устанавливать managed block с inline secret (`PRIVATE KEY`,
литеральные `api_token`/`secret`/`password`). DNS credentials и приватные ключи
остаются в systemd environment/credentials.

```bash
# host: hermes-orenda
cd /srv/webaccess-ai
deploy/hermes/caddy_site.sh prepare
test -s /root/webaccess-migration/Caddyfile.candidate
sha256sum -c /root/webaccess-migration/Caddyfile.candidate.sha256
```

`prepare` сохраняет baseline (mode `0600`), production managed block в
`Caddyfile.production` с sidecar, TLS mode в `state.tls` (`acme|custom`), строит
candidate и пишет `*.sha256` в обычном формате `sha256sum`, поэтому
документированная проверка работает буквально. Если baseline уже есть, текущий
Caddyfile обязан совпадать с ним; иначе abort и новый prepare после review.
`prepare` также снимает marker `state.tls_failed` — это явный старт новой
TLS-попытки.

Дальше `activate`:

- из baseline устанавливает подготовленный candidate;
- из `maintenance` пересобирает production block из сохранённого
  `Caddyfile.production`, сохраняя custom TLS и чужие routes;
- из `activated` ничего не меняет;
- при наличии `state.tls_failed` отказывается возвращать hostname.

После успешного reload пишутся `state.sha256` и `state.kind`
(`baseline|activated|maintenance`). Дрейф относительно `state.sha256` не
перезаписывается автоматически: разберитесь вручную.

```bash
sha256sum -c /root/webaccess-migration/state.sha256
cat /root/webaccess-migration/state.kind
deploy/hermes/caddy_site.sh check-production
```

`check-production` сверяет `Caddyfile.production` с sidecar, `state.tls` с
фактическим TLS mode и (в состоянии `activated`) установленный managed block с
сохранённым production block. Любое расхождение — блокер для roll-forward.

`maintenance` строит контролируемый `503` из сохранённого production block,
переносит его `tls`-директивы (DNS-01/manual certificate) и сохраняет live
neighbours. Отдельного maintenance snippet больше нет: одно состояние — один
production block. `rollback` удаляет только managed block из текущего файла
(чужие routes остаются) и пишет `state.kind=baseline`. Повторный `rollback` без
managed block — no-op. Если активация упала на issuance/TLS, вызывайте guarded
cleanup `deploy/hermes/recover_issuance_failure.sh cleanup`: он сначала
останавливает оба gateway, затем выполняет `caddy_site.sh rollback` с
`TLS_FAILURE=1`, а marker `state.tls_failed` запретит `maintenance` снова
добавить HTTPS hostname и перезапустить ACME.

### Ожидание TLS/health

`deploy/hermes/wait_target_health.sh` делает ограниченные HTTPS-запросы
(`--connect-timeout 5 --max-time 15`) к target IP с production SNI. Запускайте
его только под внешним `timeout 180`:

```bash
timeout 180 deploy/hermes/wait_target_health.sh
```

Non-zero означает, что нужный Caddy state не достигнут: выполните
`caddy_site.sh rollback`, не трогая DNS и данные.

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
test -s "$TARGET_STATE/Caddyfile.candidate"
sha256sum -c "$TARGET_STATE/Caddyfile.candidate.sha256"
sha256sum -c "$TARGET_STATE/Caddyfile.production.sha256"
test "$(cat "$TARGET_STATE/state.tls")" = custom
deploy/hermes/caddy_site.sh activate
sha256sum -c "$TARGET_STATE/state.sha256"
deploy/hermes/caddy_site.sh check-production
timeout 180 deploy/hermes/wait_target_health.sh || {
  echo "STOP: TLS/health timeout; rolling back Caddy, DNS stays on the source";
  deploy/hermes/recover_issuance_failure.sh cleanup;
  exit 1;
}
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
sha256sum -c /root/webaccess-migration/state.sha256
deploy/hermes/caddy_site.sh check-production
timeout 180 deploy/hermes/wait_target_health.sh || {
  echo "STOP: certificate/health timeout; rolling back Caddy and stopping the target gateway";
  deploy/hermes/recover_issuance_failure.sh cleanup;
  exit 1;
}
```

Bounded wait обязателен: без него ошибка ACME оставляет Caddy в бесконечном
retry. После сбоя **не вызывайте `maintenance`**: он бы снова добавил HTTPS
hostname и перезапустил ACME. Выполните единый guarded cleanup
`recover_issuance_failure.sh cleanup`: он сначала останавливает оба gateway,
затем делает `TLS_FAILURE=1 rollback`, собирает rc и проверяет marker/block/
остановку. Дальше 6.2 без maintenance (freeze → snapshot → dump),
`recover_issuance_failure.sh target`, reverse restore 6.3 и только после
зелёного source — DNS switch. Если DNS ещё на source (сценарий A), switch не
выполняется; в конце — `recover_issuance_failure.sh source`.

### Maintenance 503 и rollback

`maintenance` переносит сохранённый production block в `503`, сохраняя TLS
(dns-01/manual) и чужие маршруты. Используйте его при data rollback, только
если сертификат уже получен (сценарий A или успешная активация): stale
DNS-клиенты не должны попасть на target gateway.

```bash
# host: hermes-orenda
cd /srv/webaccess-ai
deploy/hermes/caddy_site.sh check-production
deploy/hermes/caddy_site.sh maintenance
```

Последовательность maintenance/rollback проверяется fixture-тестами:
`activated→maintenance→activated`, `activated→rollback→maintenance`,
maintenance при neighbour drift, custom TLS через maintenance и rollback с
удалением только managed block. Отдельного `ALLOW_NEIGHBOR_DRIFT` больше нет:
rollback не кладёт старый baseline поверх чужих routes.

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
