# Runbook миграции — webaccess-ai: code-factory → hermes-orenda

Статус: подготовлено, не выполнено. Здесь описаны production-шаги для release
operator; подготовка репозитория не останавливала контейнеры, не меняла DNS, не
делала dump/restore и не переносила секреты.

Связанные материалы:

- механика целевого пакета: [`deploy/hermes/README.md`](../../deploy/hermes/README.md)
- аудит source: [`2026-11-24-hermes-orenda-source-audit.md`](2026-11-24-hermes-orenda-source-audit.md)
- план: раздел 12 плана distributed-workers/webaccess migration.

## 1. Роли и зафиксированные факты

| Пункт | Значение |
|---|---|
| Release operator | назначается владельцем до окна |
| Source host | `code-factory` (`185.221.23.231`), каталог `/srv/webaccess-ai`, без `.git` |
| Target host | `hermes-orenda` (`omniroute-big`, `185.250.181.70`) |
| Production-имя | `search-ai-1859.duckdns.org` |
| Наблюдаемый DNS TTL | 60 с (A сейчас `185.221.23.231`) |
| Коммит приложения | `49ecf9f943e1ebd9aa0f2e5f26ae9c37767af353` |
| Ревизия source DB | `0005` (`20261028_0005_http_extractor`) |
| Caddy на target | системный Caddy `v2.11.4`, systemd unit `caddy`, занимает `80/443` |
| Каталог приложения на target | `/srv/webaccess-ai` (этот коммит) |
| Migration record | не-секретный файл вне репозитория: SHA, image ID, хэши дампов, DNS/Caddy checks, smoke, RPO |

Ссылки на образы зафиксированы в `deploy/hermes/docker-compose.hermes.yml`.
Gateway — локальный образ (`webaccess-ai-gateway:sha-49ecf9f`, ID
`sha256:b0ca3362cdf9ec98dae4595d637f4e41515f90da7ec0a35f70a48e1f237a57c0`)
и переносится через `docker save/load`, а не пересборкой.

Все команды ниже помечены host'ом в первой строке блока. Переменные не
переживают reconnect: каждый блок заново задаёт абсолютные пути. Основные
фиксированные пути на target:

| Переменная | Абсолютный путь |
|---|---|
| `TARGET_STATE` | `/root/webaccess-migration` |
| `BACKUP` (Caddy baseline) | `/root/webaccess-migration/Caddyfile.baseline` |
| `CANDIDATE` | `/root/webaccess-migration/Caddyfile.candidate` |
| `FINAL_DUMP` | `/root/webaccess-migration/final.dump` |
| `PREFLIGHT_DUMP` | `/root/webaccess-migration/preflight.dump` |
| `ROLLBACK_DUMP` | `/root/webaccess-migration/rollback.dump` |

Все target-блоки используют один и тот же Compose invocation:

```bash
# host: hermes-orenda
cd /srv/webaccess-ai
COMPOSE=(docker compose --project-directory /srv/webaccess-ai \
  --project-name webaccess-ai-hermes \
  -f /srv/webaccess-ai/docker-compose.yml \
  -f /srv/webaccess-ai/deploy/hermes/docker-compose.hermes.yml)
```

Source-блоки используют обычный source deployment; `deploy/hermes/` там не
применяется.

## 2. Обязательные gates

Каждый gate блокирующий. Зафиксируйте результат в migration record; не
продолжайте при warning.

1. **Owner approval** на maintenance window, ACME-сценарий, RPO policy и
   выбранный rollback path. По умолчанию RPO = 0 (потеря данных запрещена).
2. **DNS gate — до cutover имя должно оставаться на source.** A-запись уже один
   раз преждевременно переключали на target и вернули, поэтому текущее
   состояние не предполагается:

   ```bash
   # host: operator workstation
   deploy/hermes/check_dns_source.sh
   ```

   ```bash
   # host: hermes-orenda
   cd /srv/webaccess-ai
   deploy/hermes/check_dns_source.sh
   ```

   Оба запуска должны дать `OK` по каждому resolver'у, public `/healthz` 200 и
   `gate: DNS is on the source host`. Скрипт требует `dig` и минимум два
   resolver'а; getent-fallback разрешён только для фикстур через
   `DNS_ALLOW_GETENT=1` и не является production gate. При любом другом ответе —
   стоп, без cutover, без активации target Caddy и без DNS-изменений.
3. **Идентичность source.** Повторите метод аудита из source-audit документа.
   Если файлы изменились после `49ecf9f` — остановитесь.
4. **Образы.** На target после pull/load:

   ```bash
   # host: hermes-orenda
   deploy/hermes/check_images.sh
   ```

   Должно быть `images: OK`. Никаких `latest` и пересборки gateway из mutable
   base.
5. **Конфигурация.** Локально и на target:

   ```bash
   # host: operator workstation
   python3 deploy/hermes/check_config.py
   ssh hermes-orenda 'caddy validate --config - --adapter caddyfile' \
     < deploy/hermes/Caddyfile.webaccess
   ```

   `check_config.py` не использует Docker fallback: локальный Caddy или
   `HERMES_CONFIG_REQUIRE_CADDY=1` для строгого режима. Target validation — только
   явной командой выше, чтобы случайный удалённый `DOCKER_HOST` не создал
   контейнер.
6. **Секреты.** На target `.env` обязателен, owner/mode `0600`. Гейт не печатает
   значения:

   ```bash
   # host: hermes-orenda
   cd /srv/webaccess-ai
   python3 deploy/hermes/check_target_env.py check \
     --env-file /srv/webaccess-ai/.env \
     --searxng-settings /srv/webaccess-ai/searxng/settings.yml \
     --owner root \
     --expected-fernet-fingerprint "$FERNET_FINGERPRINT"
   ```

   `FERNET_FINGERPRINT` снимается на source тем же скриптом (см. 3.1) и
   сравнивается без передачи ключа. `--dummy` существует только для локальных
   фикстур и отказывается работать при `HERMES_TARGET_ENV_PRODUCTION=1`.
   `POSTGRES_PASSWORD=change-me`, `ADMIN_PASSWORD=change-me` и пустые значения
   блокируются; SearXNG `server.secret_key` не должен быть `CHANGE_ME_secret` или
   `ultrasecretkey`, файл не должен быть world-readable.
7. **Caddy backup/candidate.** Выполняется только через
   `deploy/hermes/caddy_site.sh prepare`: baseline фиксируется SHA-256, candidate
   строится append-only, проверяется Caddy. Дрейф текущего Caddyfile относительно
   baseline — abort, candidate пересоздаётся.
8. **Ёмкость и порты.** `8000`, `8001`, `5432`, `8080`, `11235` свободны на
   host; системный Caddy активен; памяти/диска хватает на лимиты вместе с
   Orenda/Mission Control. Лимиты Compose ~3,9 GiB на 5,8 GiB host.
9. **Backups.** Свежий source dump восстановлен в `webaccess_preflight`; финальный
   dump — только после quiesce. Перед target-таймерами — свежий target dump,
   проверенный `pg_restore -l` и тестовым restore (раздел 5).
10. **Rollback rehearsal.** До окна выберите и отрепетируйте reverse
    dump/restore или roll-forward (раздел 6). Без этого data-bearing rollback не
    принимается.

## 3. Preflight: production cutover не выполняется

### 3.1 Подготовка target и fingerprint

1. Разместите этот коммит в `/srv/webaccess-ai` на `hermes-orenda`.
2. Передайте `.env` по согласованному секретному каналу, выставьте owner/mode
   `0600`. Не печатайте файл.
3. Перенесите gateway через `docker save/load`, скачайте pinned digest'ы,
   выполните `check_images.sh`.
4. Перенесите SearXNG безопасно: не копируйте deployed-файл дословно, его
   комментарий содержит сгенерированный secret. Сгенерируйте новый
   `server.secret_key` или удалите комментарий; файл — не world-readable.
5. Снимите fingerprint `FERNET_KEY` на source, не копируя `.env`:

   ```bash
   # host: operator workstation
   ssh code-factory 'python3 - fingerprint --env-file /srv/webaccess-ai/.env' \
     < deploy/hermes/check_target_env.py
   ```

   Запишите 64-hex fingerprint в migration record как
   `FERNET_FINGERPRINT`. На target:

   ```bash
   # host: hermes-orenda
   python3 /srv/webaccess-ai/deploy/hermes/check_target_env.py fingerprint \
     --env-file /srv/webaccess-ai/.env
   ```

   Значения должны совпасть. `FERNET_KEY` менять нельзя: иначе старые
   provider keys не расшифруются.

Запустите только data-сервисы target:

```bash
# host: hermes-orenda
cd /srv/webaccess-ai
COMPOSE=(docker compose --project-directory /srv/webaccess-ai \
  --project-name webaccess-ai-hermes \
  -f /srv/webaccess-ai/docker-compose.yml \
  -f /srv/webaccess-ai/deploy/hermes/docker-compose.hermes.yml)
"${COMPOSE[@]}" --profile hermes up -d postgres searxng crawl4ai
"${COMPOSE[@]}" --profile hermes ps
```

Не запускайте `caddy` (profile `builtin-caddy`) и production gateway.

### 3.2 Создание/пересоздание только preflight-БД

`webaccess_preflight` — одноразовая БД. Сначала убедитесь, что в ней нет
активных writers, и не полагайтесь на `$POSTGRES_DB`:

```bash
# host: hermes-orenda
cd /srv/webaccess-ai
COMPOSE=(docker compose --project-directory /srv/webaccess-ai \
  --project-name webaccess-ai-hermes \
  -f /srv/webaccess-ai/docker-compose.yml \
  -f /srv/webaccess-ai/deploy/hermes/docker-compose.hermes.yml)
"${COMPOSE[@]}" --profile hermes exec -T postgres sh -s <<'SQL'
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres -Atc \
  "select count(*) from pg_stat_activity
   where datname = 'webaccess_preflight' and pid <> pg_backend_pid()
     and state in ('active','idle in transaction','idle in transaction (aborted)');"
SQL
```

Требуется `0`. Если БД уже существует и содержит неожиданные данные,
остановитесь и подтвердите, что это именно throwaway preflight-БД. Только после
этого пересоздайте её (никакого автоматического terminate):

```bash
# host: hermes-orenda
cd /srv/webaccess-ai
COMPOSE=(docker compose --project-directory /srv/webaccess-ai \
  --project-name webaccess-ai-hermes \
  -f /srv/webaccess-ai/docker-compose.yml \
  -f /srv/webaccess-ai/deploy/hermes/docker-compose.hermes.yml)
"${COMPOSE[@]}" --profile hermes exec -T postgres sh -s <<'SQL'
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres \
  -c "DROP DATABASE IF EXISTS webaccess_preflight;" \
  -c "CREATE DATABASE webaccess_preflight OWNER \"$POSTGRES_USER\";"
SQL
```

### 3.3 Preflight dump и restore с проверкой архива

Source продолжает обслуживать writers, поэтому preflight snapshot и dump не
атомарны. Сравнение сделано детерминированным: schema и абсолютные инварианты
проверяются всегда, exact logical diff — только если source не изменился между
двумя snapshot'ами. Final cutover (4.2–4.4) по-прежнему сравнивается exact,
потому что source там уже quiesced.

Дамп — секрет: каталог `0700`, файл `0600`, fixed absolute path. Сначала
снимите read-only snapshot и schema source **до** dump:

```bash
# host: operator workstation
set -euo pipefail
test -s deploy/hermes/sql/snapshot.sql
test -s deploy/hermes/sql/snapshot_schema.sql
test -s deploy/hermes/sql/snapshot_invariants.sql
ssh code-factory "cd /srv/webaccess-ai && docker compose exec -T postgres sh -c 'exec psql -v ON_ERROR_STOP=1 -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -At -f -'" \
  < deploy/hermes/sql/snapshot.sql \
  | ssh hermes-orenda 'umask 077; cat > /root/webaccess-migration/source-preflight.snapshot'
ssh code-factory "cd /srv/webaccess-ai && docker compose exec -T postgres sh -c 'exec psql -v ON_ERROR_STOP=1 -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -At -f -'" \
  < deploy/hermes/sql/snapshot_schema.sql \
  | ssh hermes-orenda 'umask 077; cat > /root/webaccess-migration/source-preflight.schema'
```

Затем dump:

```bash
# host: operator workstation
set -euo pipefail
ssh code-factory "cd /srv/webaccess-ai && docker compose exec -T postgres sh -c 'exec pg_dump -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -Fc --no-owner --no-privileges'" \
  | ssh hermes-orenda 'umask 077; install -d -m 0700 /root/webaccess-migration; \
      cat > /root/webaccess-migration/preflight.dump.partial; \
      test -s /root/webaccess-migration/preflight.dump.partial; \
      mv /root/webaccess-migration/preflight.dump.partial /root/webaccess-migration/preflight.dump; \
      chmod 0600 /root/webaccess-migration/preflight.dump; \
      sha256sum /root/webaccess-migration/preflight.dump > /root/webaccess-migration/preflight.dump.sha256; \
      chmod 0600 /root/webaccess-migration/preflight.dump.sha256'
```

Сразу после dump снимите **после**-snapshot и schema, чтобы обнаружить
изменения source во время dump:

```bash
# host: operator workstation
set -euo pipefail
ssh code-factory "cd /srv/webaccess-ai && docker compose exec -T postgres sh -c 'exec psql -v ON_ERROR_STOP=1 -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -At -f -'" \
  < deploy/hermes/sql/snapshot.sql \
  | ssh hermes-orenda 'umask 077; cat > /root/webaccess-migration/source-preflight-after.snapshot'
ssh code-factory "cd /srv/webaccess-ai && docker compose exec -T postgres sh -c 'exec psql -v ON_ERROR_STOP=1 -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -At -f -'" \
  < deploy/hermes/sql/snapshot_schema.sql \
  | ssh hermes-orenda 'umask 077; cat > /root/webaccess-migration/source-preflight-after.schema'
```

Проверьте и восстановите (fail-fast, без частичных данных):

```bash
# host: hermes-orenda
set -euo pipefail
cd /srv/webaccess-ai
COMPOSE=(docker compose --project-directory /srv/webaccess-ai \
  --project-name webaccess-ai-hermes \
  -f /srv/webaccess-ai/docker-compose.yml \
  -f /srv/webaccess-ai/deploy/hermes/docker-compose.hermes.yml)
PREFLIGHT_DUMP=/root/webaccess-migration/preflight.dump
test -s "$PREFLIGHT_DUMP"
sha256sum -c "$PREFLIGHT_DUMP.sha256"
"${COMPOSE[@]}" --profile hermes exec -T postgres pg_restore -l <"$PREFLIGHT_DUMP" >/dev/null
"${COMPOSE[@]}" --profile hermes exec -T postgres sh -c \
  'exec pg_restore -U "$POSTGRES_USER" -d webaccess_preflight --single-transaction --exit-on-error --no-owner --no-privileges' \
  <"$PREFLIGHT_DUMP"
```

`--single-transaction --exit-on-error` не оставляет частичных данных. При
ошибке не повторяйте поверх: пересоздайте `webaccess_preflight` по 3.2 и
восстановите заново. Снимите snapshot, schema и инварианты restored БД:

```bash
# host: hermes-orenda
set -euo pipefail
cd /srv/webaccess-ai
COMPOSE=(docker compose --project-directory /srv/webaccess-ai \
  --project-name webaccess-ai-hermes \
  -f /srv/webaccess-ai/docker-compose.yml \
  -f /srv/webaccess-ai/deploy/hermes/docker-compose.hermes.yml)
S=deploy/hermes/sql
"${COMPOSE[@]}" --profile hermes exec -T postgres sh -c \
  'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d webaccess_preflight -At -f -' \
  <"$S/snapshot.sql" > /root/webaccess-migration/preflight.snapshot
"${COMPOSE[@]}" --profile hermes exec -T postgres sh -c \
  'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d webaccess_preflight -At -f -' \
  <"$S/snapshot_schema.sql" > /root/webaccess-migration/preflight.schema
"${COMPOSE[@]}" --profile hermes exec -T postgres sh -c \
  'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d webaccess_preflight -At -f -' \
  <"$S/snapshot_invariants.sql" > /root/webaccess-migration/preflight.invariants
deploy/hermes/compare_preflight_snapshot.sh \
  --before /root/webaccess-migration/source-preflight.snapshot \
  --after /root/webaccess-migration/source-preflight-after.snapshot \
  --restored /root/webaccess-migration/preflight.snapshot \
  --schema-before /root/webaccess-migration/source-preflight.schema \
  --schema-after /root/webaccess-migration/source-preflight-after.schema \
  --schema-restored /root/webaccess-migration/preflight.schema \
  --invariants /root/webaccess-migration/preflight.invariants
```

Скрипт всегда требует совпадения schema source до/после и restored schema, а
также инвариантов (`alembic_version=0005`, отсутствие orphans/пустых key mask).
Exact logical diff он выполняет только при `before == after`; иначе печатает
`schema+invariants` и не выдаёт расхождения живого source за ошибку restore.
Если source schema изменилась во время dump — дождитесь стабильной схемы и
повторите preflight.

Один раз выполните миграции и проверки:

```bash
# host: hermes-orenda
cd /srv/webaccess-ai
COMPOSE=(docker compose --project-directory /srv/webaccess-ai \
  --project-name webaccess-ai-hermes \
  -f /srv/webaccess-ai/docker-compose.yml \
  -f /srv/webaccess-ai/deploy/hermes/docker-compose.hermes.yml)
"${COMPOSE[@]}" --profile hermes --profile preflight run --rm --no-deps gateway-preflight \
  uv run --no-dev alembic upgrade head
```

Preflight БД не принимает writers, поэтому после миграции повторный snapshot
обязан совпасть с restored snapshot точным `diff`:

```bash
# host: hermes-orenda
cd /srv/webaccess-ai
COMPOSE=(docker compose --project-directory /srv/webaccess-ai \
  --project-name webaccess-ai-hermes \
  -f /srv/webaccess-ai/docker-compose.yml \
  -f /srv/webaccess-ai/deploy/hermes/docker-compose.hermes.yml)
"${COMPOSE[@]}" --profile hermes exec -T postgres sh -c \
  'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d webaccess_preflight -At -f -' \
  < deploy/hermes/sql/snapshot.sql > /root/webaccess-migration/preflight-after-migration.snapshot
diff -u /root/webaccess-migration/preflight.snapshot \
  /root/webaccess-migration/preflight-after-migration.snapshot
```

`diff` должен быть пустым, `alembic_version` — `0005`. Любое расхождение —
блокер.

### 3.4 Preflight gateway и явная проверка preflight writers

```bash
# host: hermes-orenda
cd /srv/webaccess-ai
COMPOSE=(docker compose --project-directory /srv/webaccess-ai \
  --project-name webaccess-ai-hermes \
  -f /srv/webaccess-ai/docker-compose.yml \
  -f /srv/webaccess-ai/deploy/hermes/docker-compose.hermes.yml)
"${COMPOSE[@]}" --profile hermes --profile preflight up -d gateway-preflight
curl -fsS http://127.0.0.1:8001/healthz
```

Smoke на loopback `:8001` (токен — только через `0600` curl config или
одобренный клиент; не в аргументах):

- `/v1/search` с `provider: "searxng"`;
- один минимальный paid fallback (расходует реальную квоту, запишите side
  effect);
- `/v1/extract`, включая JS-страницу через Crawl4AI;
- `/v1/stats`;
- админка через `ssh -L 8001:127.0.0.1:8001 hermes-orenda`;
- существующий agent token и зашифрованные provider keys (значения не печатать).

Остановите preflight gateway и проверьте именно `webaccess_preflight`, а не
рабочую БД:

```bash
# host: hermes-orenda
cd /srv/webaccess-ai
COMPOSE=(docker compose --project-directory /srv/webaccess-ai \
  --project-name webaccess-ai-hermes \
  -f /srv/webaccess-ai/docker-compose.yml \
  -f /srv/webaccess-ai/deploy/hermes/docker-compose.hermes.yml)
"${COMPOSE[@]}" --profile hermes --profile preflight stop gateway-preflight
python3 deploy/hermes/preflight_guard.py preflight
```

Guard проверяет остановленный `gateway-preflight` и отсутствие non-idle
сессий в `webaccess_preflight`. Рабочая БД на этом шаге не используется.

## 4. Финальный cutover

Непосредственно перед 4.1 выполните DNS gate (раздел 2). Если gate не прошёл —
стоп.

### 4.1 Quiesce source: ingress, timers, services, дренаж

#### 4.1.1 Maintenance ingress

```bash
# host: code-factory
cd /srv/webaccess-ai
docker compose exec -T caddy sh -s <<'CADDY'
cat > /tmp/Caddyfile.maintenance <<'EOF'
{$SEARCH_DOMAIN} {
	respond "maintenance" 503
	header Retry-After 300
}
EOF
caddy reload --config /tmp/Caddyfile.maintenance
CADDY
```

```bash
# host: operator workstation
curl -sS -o /dev/null -w '%{http_code}\n' https://search-ai-1859.duckdns.org/healthz
```

Ожидается `503`. Временный файл живёт только в контейнере; restart вернёт
смонтированный оригинал.

#### 4.1.2 Drain

```bash
# host: code-factory
sleep 30
cd /srv/webaccess-ai
docker compose exec -T postgres sh -s <<'SQL'
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc \
  "select count(*) from pg_stat_activity
   where datname = current_database() and pid <> pg_backend_pid()
     and state in ('active','idle in transaction','idle in transaction (aborted)');"
SQL
```

Требуется `0`. Иначе посмотрите application/user/state (без query text),
остановите оставшийся writer и повторите.

#### 4.1.3 Остановка timers И соответствующих services

Одного `systemctl stop *.timer` недостаточно: уже запущенный oneshot или
сервис может дописать данные. Остановите и timers, и сервисы, затем дождитесь
завершения:

```bash
# host: code-factory
systemctl stop webaccess-crawl4ai-warmup.timer webaccess-crawl4ai-restart.timer
systemctl stop webaccess-crawl4ai-warmup.service webaccess-crawl4ai-restart.service || true
systemctl is-active --quiet webaccess-crawl4ai-warmup.timer && { echo "timer still active"; exit 1; } || true
systemctl is-active --quiet webaccess-crawl4ai-restart.timer && { echo "timer still active"; exit 1; } || true
cd /srv/webaccess-ai
docker compose stop gateway crawl4ai
docker compose ps gateway crawl4ai
```

`docker compose ps` не должен показывать `running` для `gateway`/`crawl4ai`.
Source Caddy остаётся включённым и отдаёт 503.

#### 4.1.4 Повторная проверка непосредственно перед dump

```bash
# host: code-factory
cd /srv/webaccess-ai
systemctl is-active --quiet webaccess-crawl4ai-warmup.service && { echo "warmup running"; exit 1; } || true
systemctl is-active --quiet webaccess-crawl4ai-restart.service && { echo "restart running"; exit 1; } || true
docker compose ps --status running --services | grep -E '^(gateway|crawl4ai)$' && { echo "writer running"; exit 1; } || true
docker compose exec -T postgres sh -s <<'SQL'
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc \
  "select count(*) from pg_stat_activity
   where datname = current_database() and pid <> pg_backend_pid()
     and state in ('active','idle in transaction','idle in transaction (aborted)');"
SQL
```

Требуется `0`. Сразу после этого — 4.2 без промежуточных действий.

### 4.2 Финальный dump (fixed path, SHA-256, проверка архива)

HTTP gate теперь ожидаемо 503; проверяйте DNS-only. Полный gate с `/healthz`
200 должен был пройти до 4.1.

```bash
# host: operator workstation
SKIP_HEALTH=1 deploy/hermes/check_dns_source.sh
```

Снимите source snapshot непосредственно перед dump, без промежуточных действий:

```bash
# host: operator workstation
set -euo pipefail
ssh code-factory "cd /srv/webaccess-ai && docker compose exec -T postgres sh -c 'exec psql -v ON_ERROR_STOP=1 -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -At -f -'" \
  < deploy/hermes/sql/snapshot.sql \
  | ssh hermes-orenda 'umask 077; cat > /root/webaccess-migration/source-final.snapshot'
```

Сразу после snapshot снимите dump:

```bash
# host: operator workstation
set -euo pipefail
ssh code-factory "cd /srv/webaccess-ai && docker compose exec -T postgres sh -c 'exec pg_dump -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -Fc --no-owner --no-privileges'" \
  | ssh hermes-orenda 'umask 077; install -d -m 0700 /root/webaccess-migration; \
      cat > /root/webaccess-migration/final.dump.partial; \
      test -s /root/webaccess-migration/final.dump.partial; \
      mv /root/webaccess-migration/final.dump.partial /root/webaccess-migration/final.dump; \
      chmod 0600 /root/webaccess-migration/final.dump; \
      sha256sum /root/webaccess-migration/final.dump > /root/webaccess-migration/final.dump.sha256; \
      chmod 0600 /root/webaccess-migration/final.dump.sha256'
```

```bash
# host: hermes-orenda
set -euo pipefail
FINAL_DUMP=/root/webaccess-migration/final.dump
test -s "$FINAL_DUMP"
sha256sum -c "$FINAL_DUMP.sha256"
cd /srv/webaccess-ai
COMPOSE=(docker compose --project-directory /srv/webaccess-ai \
  --project-name webaccess-ai-hermes \
  -f /srv/webaccess-ai/docker-compose.yml \
  -f /srv/webaccess-ai/deploy/hermes/docker-compose.hermes.yml)
"${COMPOSE[@]}" --profile hermes exec -T postgres pg_restore -l <"$FINAL_DUMP" >/dev/null
echo "archive_ok"
```

Запишите SHA-256, размер и `pg_restore -l` результат в migration record. При
любой ошибке удалите `final.dump` и повторите; частичный dump не
восстанавливается.

### 4.3 Guard обеих БД и пересоздание только рабочей БД

Перед drop проверяются обе БД и остановленные контейнеры. Неожиданные сессии
или данные — abort, без автоматического terminate/drop:

```bash
# host: hermes-orenda
cd /srv/webaccess-ai
COMPOSE=(docker compose --project-directory /srv/webaccess-ai \
  --project-name webaccess-ai-hermes \
  -f /srv/webaccess-ai/docker-compose.yml \
  -f /srv/webaccess-ai/deploy/hermes/docker-compose.hermes.yml)
python3 deploy/hermes/preflight_guard.py final
```

Guard требует: `gateway` и `gateway-preflight` остановлены; в `$POSTGRES_DB` и
`webaccess_preflight` нет active/idle-in-transaction сессий; рабочая БД пуста
(0 user tables). Только после успешного guard разрешено terminate известных
idle-сессий:

```bash
# host: hermes-orenda
cd /srv/webaccess-ai
python3 deploy/hermes/preflight_guard.py terminate-idle
```

Затем пересоздайте только рабочую БД, с guard от системных имён:

```bash
# host: hermes-orenda
cd /srv/webaccess-ai
COMPOSE=(docker compose --project-directory /srv/webaccess-ai \
  --project-name webaccess-ai-hermes \
  -f /srv/webaccess-ai/docker-compose.yml \
  -f /srv/webaccess-ai/deploy/hermes/docker-compose.hermes.yml)
"${COMPOSE[@]}" --profile hermes exec -T postgres sh -s <<'SQL'
case "$POSTGRES_DB" in
  postgres|template0|template1|"") echo "refusing to recreate $POSTGRES_DB" >&2; exit 1 ;;
esac
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres \
  -c "DROP DATABASE IF EXISTS \"$POSTGRES_DB\";" \
  -c "CREATE DATABASE \"$POSTGRES_DB\" OWNER \"$POSTGRES_USER\";"
SQL
```

Зафиксируйте `select datname from pg_database order by 1` до и после. Измениться
может только рабочая БД.

### 4.4 Restore и однократные миграции (fail-fast)

Абсолютные пути, `test -s`, SHA-256 и `pg_restore -l` проверяются в том же
блоке, где выполняется restore. Restore и Alembic разделены, чтобы ошибка
миграции не запускала повторный restore поверх данных:

```bash
# host: hermes-orenda
set -euo pipefail
cd /srv/webaccess-ai
COMPOSE=(docker compose --project-directory /srv/webaccess-ai \
  --project-name webaccess-ai-hermes \
  -f /srv/webaccess-ai/docker-compose.yml \
  -f /srv/webaccess-ai/deploy/hermes/docker-compose.hermes.yml)
FINAL_DUMP=/root/webaccess-migration/final.dump
test -s "$FINAL_DUMP"
sha256sum -c "$FINAL_DUMP.sha256"
"${COMPOSE[@]}" --profile hermes exec -T postgres pg_restore -l <"$FINAL_DUMP" >/dev/null

if ! "${COMPOSE[@]}" --profile hermes exec -T postgres sh -c \
    'exec pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --single-transaction --exit-on-error --no-owner --no-privileges' \
    <"$FINAL_DUMP"; then
  echo "STOP: restore failed; the transaction rolled back. Recreate the empty DB per 4.3 and restore again."
  exit 1
fi

if ! "${COMPOSE[@]}" --profile hermes --profile production run --rm --no-deps gateway \
    uv run --no-dev alembic upgrade head; then
  echo "STOP: migration failed after a verified restore. Retry the migration only; do not restore over the data."
  echo "Forced clean recreate is allowed only for the known failed cutover with owner approval, see 4.4.1."
  exit 1
fi
```

Ошибка restore и ошибка миграции разделены. Restore с
`--single-transaction` откатывает данные, после чего допустим только clean
recreate по 4.3 и новый restore. Ошибка Alembic после успешного restore **не
разрешает** повторный restore: сначала повторите только миграцию; если она
несовместима, используйте 4.4.1 с явным подтверждением.

Сравните мигрированную target БД с source snapshot, снятым перед dump:

```bash
# host: hermes-orenda
set -euo pipefail
cd /srv/webaccess-ai
COMPOSE=(docker compose --project-directory /srv/webaccess-ai \
  --project-name webaccess-ai-hermes \
  -f /srv/webaccess-ai/docker-compose.yml \
  -f /srv/webaccess-ai/deploy/hermes/docker-compose.hermes.yml)
"${COMPOSE[@]}" --profile hermes exec -T postgres sh -c \
  'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -f -' \
  < deploy/hermes/sql/snapshot.sql > /root/webaccess-migration/final.snapshot
diff -u /root/webaccess-migration/source-final.snapshot \
  /root/webaccess-migration/final.snapshot
```

`diff` должен быть пустым; `alembic_version` внутри snapshot обязан быть `0005`.
Запишите SHA-256 `final.dump`, размер, `pg_restore -l` и оба snapshot в
migration record.

#### 4.4.1 Forced clean recreate (только по owner approval)

Этот путь применим только к известной failed-cutover БД, dump которой уже
проверен. Default guard не ослабляется: без точного имени БД команда
отказывается работать.

```bash
# host: hermes-orenda
cd /srv/webaccess-ai
test -n "${CONFIRM_DROP_FAILED_CUTOVER:-}" || { echo "refusing: set CONFIRM_DROP_FAILED_CUTOVER=<db> after owner approval"; exit 1; }
COMPOSE=(docker compose --project-directory /srv/webaccess-ai \
  --project-name webaccess-ai-hermes \
  -f /srv/webaccess-ai/docker-compose.yml \
  -f /srv/webaccess-ai/deploy/hermes/docker-compose.hermes.yml)
"${COMPOSE[@]}" --profile hermes exec -T \
  -e CONFIRM_DROP_FAILED_CUTOVER="$CONFIRM_DROP_FAILED_CUTOVER" postgres sh -s <<'SQL'
test "$CONFIRM_DROP_FAILED_CUTOVER" = "$POSTGRES_DB" || { echo "refusing: confirmation does not match $POSTGRES_DB" >&2; exit 1; }
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres \
  -c "DROP DATABASE IF EXISTS \"$POSTGRES_DB\";" \
  -c "CREATE DATABASE \"$POSTGRES_DB\" OWNER \"$POSTGRES_USER\";"
SQL
```

После пересоздания повторите restore и миграцию ровно по 4.4 (restore из того же
проверенного `final.dump` в чистую БД, затем `alembic upgrade head`), затем
сравните target с source-final snapshot:

```bash
# host: hermes-orenda
cd /srv/webaccess-ai
COMPOSE=(docker compose --project-directory /srv/webaccess-ai \
  --project-name webaccess-ai-hermes \
  -f /srv/webaccess-ai/docker-compose.yml \
  -f /srv/webaccess-ai/deploy/hermes/docker-compose.hermes.yml)
"${COMPOSE[@]}" --profile hermes exec -T postgres sh -c \
  'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -f -' \
  < deploy/hermes/sql/snapshot.sql > /root/webaccess-migration/final.snapshot
diff -u /root/webaccess-migration/source-final.snapshot \
  /root/webaccess-migration/final.snapshot
```

`diff` должен быть пустым; `alembic_version` внутри snapshot обязан быть `0005`.

### 4.5 Запуск target gateway

```bash
# host: hermes-orenda
cd /srv/webaccess-ai
COMPOSE=(docker compose --project-directory /srv/webaccess-ai \
  --project-name webaccess-ai-hermes \
  -f /srv/webaccess-ai/docker-compose.yml \
  -f /srv/webaccess-ai/deploy/hermes/docker-compose.hermes.yml)
"${COMPOSE[@]}" --profile hermes --profile production up -d gateway
curl -fsS http://127.0.0.1:8000/healthz
```

Повторите полный smoke из 3.4 на `:8000`, включая browser extract, stats,
админку, существующий token и provider keys. **Не переключайте DNS**, пока
loopback smoke не зелёный.

### 4.6 Caddy и DNS: два сценария

Активация и rollback выполняются только через `deploy/hermes/caddy_site.sh`:
`prepare` сохраняет baseline, production managed block (`Caddyfile.production`)
и TLS mode (`state.tls` = `acme|custom`); скрипт строит candidate append-only,
проверяет записанные SHA-256 через `sha256sum -c`, валидирует Caddy до reload,
устанавливает файл атомарно с сохранением owner/mode и фиксирует state
(`state.sha256` + `state.kind`). `maintenance` и повторная активация используют
именно сохранённый production block, поэтому custom TLS не теряется.

Перед активацией, в том числе из maintenance, проверьте сохранённое
состояние:

```bash
# host: hermes-orenda
cd /srv/webaccess-ai
deploy/hermes/caddy_site.sh check-production
sha256sum -c /root/webaccess-migration/state.sha256
cat /root/webaccess-migration/state.kind   # activated или maintenance
cat /root/webaccess-migration/state.tls    # acme или custom
```

Ожидание TLS/health вынесено в `deploy/hermes/wait_target_health.sh` и всегда
запускается под внешним `timeout 180`. Не начинайте DNS switch или data
recovery, если Caddy state не достигнут.

#### Сценарий A — DNS-01 или заранее подготовленный сертификат

Сертификат уже выпущен (или задан вручную), поэтому ранний health 200 на
`:8000` возможен сразу после запуска gateway: сначала 4.5 (gateway на `:8000`),
затем активация Caddy, затем bounded wait на health 200 по production SNI через
`--resolve` — и только потом DNS switch.

Подготовьте **некоммитимую** копию snippet с `tls` внутри managed block
(`$STATE_DIR/Caddyfile.webaccess.dns01`, mode `0600`); credentials/private keys
в репозиторий не попадают.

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
deploy/hermes/caddy_site.sh check-production
sha256sum -c "$TARGET_STATE/state.sha256"
test "$(cat "$TARGET_STATE/state.kind")" = activated
timeout 180 deploy/hermes/wait_target_health.sh || {
  echo "STOP: TLS/health timeout; DNS still points at the source, do not switch it";
  deploy/hermes/recover_issuance_failure.sh cleanup;
  echo "next: shared issuance-failure recovery in 4.6 (mode source)";
  exit 1;
}
echo "target TLS and gateway are green before DNS switch"
```

Проверьте чужие Orenda/Hermes routes из migration record, затем владелец DNS
переключает A-запись. После switch — 4.7.

#### Сценарий B — HTTP-01/TLS-ALPN-01 после DNS switch (default)

До switch только `prepare`, без activation/reload: иначе ACME пойдёт против
старого DNS и может уйти в retry/backoff.

```bash
# host: hermes-orenda
set -euo pipefail
cd /srv/webaccess-ai
deploy/hermes/caddy_site.sh prepare
test -s /root/webaccess-migration/Caddyfile.candidate
sha256sum -c /root/webaccess-migration/Caddyfile.candidate.sha256
sha256sum -c /root/webaccess-migration/Caddyfile.production.sha256
test "$(cat /root/webaccess-migration/state.tls)" = acme
```

```bash
# host: operator workstation
for resolver in 1.1.1.1 8.8.8.8 9.9.9.9; do
  dig +short "@$resolver" A search-ai-1859.duckdns.org
done
```

Все resolver'ы должны отдать `185.250.181.70`; stale-ответы допустимы только до
истечения TTL. После подтверждения:

```bash
# host: hermes-orenda
set -euo pipefail
cd /srv/webaccess-ai
deploy/hermes/caddy_site.sh activate
deploy/hermes/caddy_site.sh check-production
sha256sum -c /root/webaccess-migration/state.sha256
test "$(cat /root/webaccess-migration/state.kind)" = activated
timeout 180 deploy/hermes/wait_target_health.sh || {
  echo "STOP: certificate/health timeout; removing managed block and stopping the gateway";
  deploy/hermes/recover_issuance_failure.sh cleanup;
  exit 1;
}
```

`recover_issuance_failure.sh cleanup` — единая guarded-команда: он **сначала**
пытается остановить `gateway` и `gateway-preflight` (независимо от Caddy), затем
выполняет `deploy/hermes/caddy_site.sh rollback` с `TLS_FAILURE=1`, собирает rc
обеих частей и только после этого проверяет инварианты. Ошибка Caddy/reload или
Compose не прерывает cleanup, но делает его non-zero; повторный запуск
безопасен. Успех возможен только когда `state.tls_failed` записан, managed block
удалён и оба gateway подтверждённо остановлены.

**Не вызывайте `maintenance` после issuance failure**: он снова добавит HTTPS
hostname и запустит ACME. Managed block остаётся удалённым, target gateway
остановлен, поэтому вместо 503 клиенты получают отказ соединения — для этого
состояния это ожидаемо.

#### Recovery после issuance failure (общий для A и B)

Порядок зависит только от того, куда указывает DNS, и не содержит ни одного
DNS switch до восстановления данных. `recover_issuance_failure.sh` проверяет
инварианты (`state.tls_failed`, managed block удалён, gateway остановлен) и
fail-closed артефакты в трёх точках:

| Когда | Команда | Что проверяет |
|---|---|---|
| сразу после failure | `recover_issuance_failure.sh cleanup` | сначала стоп обоих gateway, затем `TLS_FAILURE=1 rollback`; успех = marker, block удалён, gateway остановлены |
| после dump | `recover_issuance_failure.sh target` | то же + `rollback.dump`/`target-pre-rollback.snapshot` и sidecar-хэши |
| после DNS switch / при DNS на source | `recover_issuance_failure.sh source` | то же + входы или явный `RPO_MODE=smoke-only` |

**DNS на target (сценарий B, default).** Target-записи есть, поэтому до любого
переключения:

1. 6.2 **без** maintenance и без 503-проверки: freeze → snapshot → dump. Target
   уже не принимает трафик (hostname удалён, gateway остановлен), а 6.3 исходит
   из DNS на target.
2. `recover_issuance_failure.sh target` — проверка dump/snapshot и хэшей **до**
   начала restore.
3. 6.3 reverse restore в `webaccess_rollback`, сравнение с target snapshot,
   swap БД. Source не запускается.
4. Source readiness: `pg_isready`, `alembic_version`, healthz 200 по source IP.
5. **Только теперь** владелец возвращает A-запись на source, затем 6.4.

**DNS уже на source (сценарий A, или switch не выполнялся).** DNS switch не
выполняется вообще. Default RPO=0 сохраняется: 6.2 без maintenance → 6.3
reverse restore → source readiness → 6.4. После восстановления выполните
`recover_issuance_failure.sh source`, чтобы зафиксировать состояние.

**RPO=smoke-only.** Пропуск reverse restore и отбрасывание target DB допустимы
только с письменным owner approval и записью RPO в migration record; тогда
`RPO_MODE=smoke-only recover_issuance_failure.sh target|source` разрешает
отсутствие dump-артефактов. Provider quota всё равно считается потраченной.

#### Проверка DNS

```bash
# host: operator workstation
for resolver in 1.1.1.1 8.8.8.8 9.9.9.9; do
  dig +noall +answer "@$resolver" A search-ai-1859.duckdns.org
done
status="$(curl -sS -o /dev/null -w '%{http_code}' https://search-ai-1859.duckdns.org/healthz)"
test "$status" = 200 || { echo "STOP: public healthz is $status, expected 200"; exit 1; }
```

Имя уже переключали преждевременно: stale-кэши возможны до TTL. Не объявляйте
успех, пока хотя бы один resolver отдаёт source, и не запускайте source снова в
этот период.

### 4.7 Проверки после переключения

- public `/healthz` 200 по HTTPS минимум из двух сетей;
- все клиенты резолвят target;
- поиск через SearXNG и один минимальный paid fallback;
- extract через Crawl4AI;
- `/v1/stats`, админка, существующий token, provider keys;
- все прежние Orenda/Hermes Caddy routes отвечают;
- source endpoint отдаёт контролируемый 503, source gateway/timers остановлены;
- target logs чистые, память Crawl4AI стабильна;
- `python3 deploy/hermes/check_target_env.py check ...` проходит (раздел 2.6).

## 5. Target timers и verified backups

Таймеры включаются **только после** зелёного smoke и успешного restore свежего
target backup. Юниты используют полный Compose invocation (оба `-f`, project
`webaccess-ai-hermes`), warmup идёт через Compose network (порт `11235` на host
не публикуется), backup берёт `POSTGRES_USER`/`POSTGRES_DB` внутри postgres
container.

```bash
# host: hermes-orenda
cd /srv/webaccess-ai
install -m 0644 deploy/hermes/systemd/webaccess-ai-hermes-*.service /etc/systemd/system/
install -m 0644 deploy/hermes/systemd/webaccess-ai-hermes-*.timer /etc/systemd/system/
systemctl daemon-reload
systemctl start webaccess-ai-hermes-backup.service
LATEST="$(ls -1t /var/backups/webaccess-ai-hermes/gateway-*.dump | head -1)"
test -s "$LATEST"
sha256sum -c "$LATEST.sha256"
cd /srv/webaccess-ai
COMPOSE=(docker compose --project-directory /srv/webaccess-ai \
  --project-name webaccess-ai-hermes \
  -f /srv/webaccess-ai/docker-compose.yml \
  -f /srv/webaccess-ai/deploy/hermes/docker-compose.hermes.yml)
"${COMPOSE[@]}" --profile hermes exec -T postgres pg_restore -l <"$LATEST" >/dev/null
```

Тестовое восстановление в одноразовую БД (не в рабочую):

```bash
# host: hermes-orenda
set -euo pipefail
cd /srv/webaccess-ai
COMPOSE=(docker compose --project-directory /srv/webaccess-ai \
  --project-name webaccess-ai-hermes \
  -f /srv/webaccess-ai/docker-compose.yml \
  -f /srv/webaccess-ai/deploy/hermes/docker-compose.hermes.yml)
LATEST="$(ls -1t /var/backups/webaccess-ai-hermes/gateway-*.dump | head -1)"
"${COMPOSE[@]}" --profile hermes exec -T postgres sh -s <<'SQL'
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres \
  -c "DROP DATABASE IF EXISTS webaccess_backup_verify;" \
  -c "CREATE DATABASE webaccess_backup_verify OWNER \"$POSTGRES_USER\";"
SQL
"${COMPOSE[@]}" --profile hermes exec -T postgres sh -c \
  'exec pg_restore -U "$POSTGRES_USER" -d webaccess_backup_verify --single-transaction --exit-on-error --no-owner --no-privileges' \
  <"$LATEST" \
  && "${COMPOSE[@]}" --profile hermes exec -T postgres sh -c \
       'exec psql -U "$POSTGRES_USER" -d webaccess_backup_verify -Atc "select version_num from alembic_version"' \
  || { echo "STOP: backup verification failed; do not enable timers"; exit 1; }
"${COMPOSE[@]}" --profile hermes exec -T postgres sh -c \
  'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres -c "DROP DATABASE webaccess_backup_verify;"'
```

Только после успешного restore включите таймеры:

```bash
# host: hermes-orenda
systemctl enable --now webaccess-ai-hermes-crawl4ai-warmup.timer
systemctl enable --now webaccess-ai-hermes-crawl4ai-restart.timer
systemctl enable --now webaccess-ai-hermes-backup.timer
systemctl list-timers 'webaccess-ai-hermes-*'
```

## 6. Детерминированный rollback

Порядок фиксирован: target maintenance 503 → freeze → target snapshot → dump →
reverse restore на source (DNS всё ещё на target) → проверки и swap БД на
source → проверка source → только затем DNS switch → удаление target vhost.
DNS не переключается до успешного reverse restore, проверок и готовности source.

### 6.1 RPO и классификация target-записей

Production smoke уже пишет `usage_log` и расходует provider quota. Поэтому
«значимых записей нет» — неопределённое состояние и не используется. До окна
владелец выбирает одно:

| Ситуация | Default (RPO=0) | Допустимое исключение |
|---|---|---|
| Rollback до DNS switch | тот же reverse restore: smoke-записи `usage_log`/quota сохраняются | письменный owner approval `RPO=smoke-only` разрешает отбросить target DB; provider quota всё равно списана |
| Rollback после DNS switch | reverse dump/restore всех target-записей | roll-forward на target, если reverse restore не отрепетирован |
| Reverse restore невозможен | roll-forward на target; DNS остаётся на target | отбросить target-записи только с явным owner approval и записанным RPO |

Любая потеря данных требует явного owner approval и записи RPO в migration
record. Default rollback всегда включает reverse restore, в том числе до DNS
switch.

### 6.2 Target maintenance 503, freeze и dump

Сначала переведите managed block в maintenance: stale-клиенты ещё могут прийти
на target. Только после этого останавливайте writers — так ingress не пишет в
БД в момент freeze. В ветке issuance failure maintenance невозможен (hostname
уже удалён): gateway остановлен по 4.6, и 6.2 сразу переходит к freeze.

```bash
# host: hermes-orenda
set -euo pipefail
cd /srv/webaccess-ai
test -s /root/webaccess-migration/Caddyfile.production
test -s /root/webaccess-migration/state.tls
if [[ -e /root/webaccess-migration/state.tls_failed ]]; then
  # Issuance failure: maintenance would re-add the hostname and restart ACME.
  # The gateway is already stopped and the managed block removed.
  deploy/hermes/recover_issuance_failure.sh cleanup
  echo "issuance failure: maintenance and the 503 probe are skipped; continue with freeze/snapshot/dump"
else
  deploy/hermes/caddy_site.sh check-production
  deploy/hermes/caddy_site.sh maintenance
  test "$(cat /root/webaccess-migration/state.kind)" = maintenance
  status="$(curl -sS -o /dev/null -w '%{http_code}' \
    --resolve search-ai-1859.duckdns.org:443:185.250.181.70 \
    https://search-ai-1859.duckdns.org/healthz)"
  test "$status" = 503 || { echo "STOP: maintenance healthz is $status, expected 503"; exit 1; }
fi
```

`maintenance` разрешён только когда production block уже обслуживался
(сертификат получен) или задан custom TLS. После issuance failure он не
вызывается вообще: ветка выше сразу переходит к freeze. Если maintenance
построить нельзя по другой причине, не кладите старый baseline поверх чужого
файла: снимите diff и удалите только managed block через
`deploy/hermes/caddy_site.sh rollback`, затем повторите `maintenance` после
устранения причины.

```bash
# host: hermes-orenda
set -euo pipefail
cd /srv/webaccess-ai
COMPOSE=(docker compose --project-directory /srv/webaccess-ai \
  --project-name webaccess-ai-hermes \
  -f /srv/webaccess-ai/docker-compose.yml \
  -f /srv/webaccess-ai/deploy/hermes/docker-compose.hermes.yml)
"${COMPOSE[@]}" --profile hermes --profile production stop gateway || true
"${COMPOSE[@]}" --profile hermes --profile preflight stop gateway-preflight || true
python3 deploy/hermes/preflight_guard.py freeze
```

Guard `freeze` fail-closed: non-zero `compose ps` — ошибка, остановленный
сервис — только пустой stdout при rc=0. Non-idle сессии в любой из двух БД
прерывают guard; обычные `idle` сессии завершаются, после чего обе БД
перепроверяются на полное отсутствие client sessions. Не ослабляйте guard и не
убивайте non-idle сессии вручную «на удачу».

Snapshot target непосредственно перед dump:

```bash
# host: hermes-orenda
set -euo pipefail
cd /srv/webaccess-ai
COMPOSE=(docker compose --project-directory /srv/webaccess-ai \
  --project-name webaccess-ai-hermes \
  -f /srv/webaccess-ai/docker-compose.yml \
  -f /srv/webaccess-ai/deploy/hermes/docker-compose.hermes.yml)
umask 077
"${COMPOSE[@]}" --profile hermes exec -T postgres sh -c \
  'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -f -' \
  < deploy/hermes/sql/snapshot.sql > /root/webaccess-migration/target-pre-rollback.snapshot
chmod 0600 /root/webaccess-migration/target-pre-rollback.snapshot
sha256sum /root/webaccess-migration/target-pre-rollback.snapshot \
  > /root/webaccess-migration/target-pre-rollback.snapshot.sha256
chmod 0600 /root/webaccess-migration/target-pre-rollback.snapshot.sha256
```

Сразу после snapshot, без промежуточных действий, снимите dump:

```bash
# host: hermes-orenda
set -euo pipefail
cd /srv/webaccess-ai
COMPOSE=(docker compose --project-directory /srv/webaccess-ai \
  --project-name webaccess-ai-hermes \
  -f /srv/webaccess-ai/docker-compose.yml \
  -f /srv/webaccess-ai/deploy/hermes/docker-compose.hermes.yml)
ROLLBACK_DUMP=/root/webaccess-migration/rollback.dump
umask 077
"${COMPOSE[@]}" --profile hermes exec -T postgres sh -c \
  'exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc --no-owner --no-privileges' \
  >"$ROLLBACK_DUMP.partial"
test -s "$ROLLBACK_DUMP.partial"
"${COMPOSE[@]}" --profile hermes exec -T postgres pg_restore -l <"$ROLLBACK_DUMP.partial" >/dev/null
mv "$ROLLBACK_DUMP.partial" "$ROLLBACK_DUMP"
chmod 0600 "$ROLLBACK_DUMP"
sha256sum "$ROLLBACK_DUMP" >"$ROLLBACK_DUMP.sha256"
chmod 0600 "$ROLLBACK_DUMP.sha256"
```

### 6.3 Reverse restore (default; DNS ещё на target)

DNS остаётся на target до конца этого раздела. Source не принимает внешний
трафик, поэтому restore в отдельную `webaccess_rollback` безопасен и не
конкурирует с клиентами. При issuance failure ветка 6.2 пропустила maintenance:
target отвечает отказом соединения, hostname удалён, gateway остановлен, а DNS
всё ещё на target — reverse restore выполняется до DNS switch.

Если 6.2 шёл по issuance-failure ветке, проверьте входы до начала restore:

```bash
# host: hermes-orenda
set -euo pipefail
cd /srv/webaccess-ai
if [[ -e /root/webaccess-migration/state.tls_failed ]]; then
  deploy/hermes/recover_issuance_failure.sh target
fi
```

Сначала проверьте входные файлы **локально на operator workstation** (rehearsal
и реальное окно используют одни и те же проверки):

```bash
# host: operator workstation
set -euo pipefail
test -s deploy/hermes/sql/snapshot.sql
test -s deploy/hermes/swap_source_db.sh
bash -n deploy/hermes/swap_source_db.sh
SNAPSHOT_SQL_HASH="$(sha256sum deploy/hermes/sql/snapshot.sql | awk '{print $1}')"
SWAP_SCRIPT_HASH="$(sha256sum deploy/hermes/swap_source_db.sh | awk '{print $1}')"
```

Передача dump, target snapshot и **SQL вместе со swap-скриптом** в
`/root/webaccess-rollback` (`0700`/`0600`). SQL передаётся файлом, а не
угадывается на source: в source deployment нет `deploy/hermes/sql`.

```bash
# host: operator workstation
set -euo pipefail
TARGET_HASH="$(ssh hermes-orenda 'sha256sum /root/webaccess-migration/rollback.dump' | awk '{print $1}')"
TARGET_SNAPSHOT_HASH="$(ssh hermes-orenda 'sha256sum /root/webaccess-migration/target-pre-rollback.snapshot' | awk '{print $1}')"

ssh hermes-orenda 'cat /root/webaccess-migration/rollback.dump' \
  | ssh code-factory 'umask 077; install -d -m 0700 /root/webaccess-rollback; \
      cat > /root/webaccess-rollback/rollback.dump; \
      chmod 0600 /root/webaccess-rollback/rollback.dump'
ssh hermes-orenda 'cat /root/webaccess-migration/target-pre-rollback.snapshot' \
  | ssh code-factory 'umask 077; install -d -m 0700 /root/webaccess-rollback; \
      cat > /root/webaccess-rollback/target-pre-rollback.snapshot; \
      chmod 0600 /root/webaccess-rollback/target-pre-rollback.snapshot'
ssh code-factory 'umask 077; install -d -m 0700 /root/webaccess-rollback; \
    cat > /root/webaccess-rollback/snapshot.sql; chmod 0600 /root/webaccess-rollback/snapshot.sql' \
  < deploy/hermes/sql/snapshot.sql
ssh code-factory 'umask 077; install -d -m 0700 /root/webaccess-rollback; \
    cat > /root/webaccess-rollback/swap_source_db.sh; chmod 0600 /root/webaccess-rollback/swap_source_db.sh' \
  < deploy/hermes/swap_source_db.sh

ssh code-factory 'set -euo pipefail
  test -s /root/webaccess-rollback/rollback.dump
  test -s /root/webaccess-rollback/target-pre-rollback.snapshot
  test -s /root/webaccess-rollback/snapshot.sql
  test -s /root/webaccess-rollback/swap_source_db.sh
  bash -n /root/webaccess-rollback/swap_source_db.sh
  sha256sum /root/webaccess-rollback/rollback.dump \
            /root/webaccess-rollback/target-pre-rollback.snapshot \
            /root/webaccess-rollback/snapshot.sql \
            /root/webaccess-rollback/swap_source_db.sh > /root/webaccess-rollback/inputs.sha256
  chmod 0600 /root/webaccess-rollback/inputs.sha256
  sha256sum -c /root/webaccess-rollback/inputs.sha256'

SOURCE_HASH="$(ssh code-factory 'sha256sum /root/webaccess-rollback/rollback.dump' | awk '{print $1}')"
SOURCE_SNAPSHOT_HASH="$(ssh code-factory 'sha256sum /root/webaccess-rollback/target-pre-rollback.snapshot' | awk '{print $1}')"
SOURCE_SNAPSHOT_SQL_HASH="$(ssh code-factory 'sha256sum /root/webaccess-rollback/snapshot.sql' | awk '{print $1}')"
SOURCE_SWAP_SCRIPT_HASH="$(ssh code-factory 'sha256sum /root/webaccess-rollback/swap_source_db.sh' | awk '{print $1}')"
test "$TARGET_HASH" = "$SOURCE_HASH" || { echo "STOP: rollback dump hash mismatch"; exit 1; }
test "$TARGET_SNAPSHOT_HASH" = "$SOURCE_SNAPSHOT_HASH" || { echo "STOP: target snapshot hash mismatch"; exit 1; }
test "$SNAPSHOT_SQL_HASH" = "$SOURCE_SNAPSHOT_SQL_HASH" || { echo "STOP: snapshot.sql hash mismatch"; exit 1; }
test "$SWAP_SCRIPT_HASH" = "$SOURCE_SWAP_SCRIPT_HASH" || { echo "STOP: swap_source_db.sh hash mismatch"; exit 1; }
```

Сравниваются только hash-поля: пути в `sha256sum` на двух хостах разные.
Все дальнейшие команды на source используют абсолютный
`/root/webaccess-rollback/snapshot.sql`.

```bash
# host: code-factory
set -euo pipefail
cd /srv/webaccess-ai
ROLLBACK_DUMP=/root/webaccess-rollback/rollback.dump
test -s "$ROLLBACK_DUMP"
sha256sum -c /root/webaccess-rollback/inputs.sha256
docker compose exec -T postgres pg_restore -l <"$ROLLBACK_DUMP" >/dev/null
docker compose exec -T postgres sh -s <<'SQL'
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres \
  -c "DROP DATABASE IF EXISTS webaccess_rollback;" \
  -c "CREATE DATABASE webaccess_rollback OWNER \"$POSTGRES_USER\";"
SQL
docker compose exec -T postgres sh -c \
  'exec pg_restore -U "$POSTGRES_USER" -d webaccess_rollback --single-transaction --exit-on-error --no-owner --no-privileges' \
  <"$ROLLBACK_DUMP"
```

Сверьте восстановленную БД с **target snapshot**, из которого сделан dump:

```bash
# host: code-factory
set -euo pipefail
cd /srv/webaccess-ai
docker compose exec -T postgres sh -c \
  'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d webaccess_rollback -At -f -' \
  < /root/webaccess-rollback/snapshot.sql > /root/webaccess-rollback/restored.snapshot
diff -u /root/webaccess-rollback/target-pre-rollback.snapshot \
  /root/webaccess-rollback/restored.snapshot
```

`diff` должен быть пустым. Это покрывает `alembic_version`, providers,
api_keys (mask/status/exhausted_until), agent_tokens и usage_log counts. Любое
расхождение — стоп до swap БД.

Замените рабочую БД только после успешного сравнения. Скрипт под `set -e`
проверяет контейнер, existence обеих БД, отсутствие конфликтующего
`gateway_pre_rollback` и sessions. Non-idle sessions — стоп; только plain
`idle` завершаются и перепроверяются. Второй rename при ошибке немедленно
компенсируется обратным rename, source не запускается:

```bash
# host: code-factory
set -euo pipefail
WAI_ROOT=/srv/webaccess-ai bash /root/webaccess-rollback/swap_source_db.sh
```

При любом non-zero (включая failure второго rename) source gateway, Crawl4AI и
timers остаются остановленными. Проверьте фактическое состояние БД, не
запускайте source и разберите `gateway_pre_rollback` вручную.

Только после успешного swap проверьте рабочую БД и поднимите source, не трогая
DNS:

```bash
# host: code-factory
set -euo pipefail
cd /srv/webaccess-ai
docker compose exec -T postgres sh -c \
  'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc \
     "select version_num from alembic_version;"'
docker compose exec -T postgres sh -c \
  'exec pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
docker compose start gateway crawl4ai
systemctl start webaccess-crawl4ai-warmup.timer webaccess-crawl4ai-restart.timer
docker compose exec -T caddy caddy reload --config /etc/caddy/Caddyfile
```

```bash
# host: operator workstation
curl -fsS --resolve search-ai-1859.duckdns.org:443:185.221.23.231 \
  https://search-ai-1859.duckdns.org/healthz
```

Source обслуживает production снова, DNS ещё на target. Если проверка не
прошла — не переключайте DNS: target остаётся в maintenance (при issuance
failure — с удалённым hostname и остановленным gateway), разберите source.
DNS возвращается только после зелёного source либо по явному `RPO=smoke-only`
approval. Если DNS уже на source (сценарий A или switch не выполнялся), switch
не выполняется: сразу переходите к 6.4.

### 6.4 DNS switch и удаление target vhost

Владелец DNS переключает A-запись на source — только после зелёного source из
6.3. Если DNS уже указывает на source (сценарий A issuance failure или switch
не выполнялся), переключение пропускается: сразу переходите к проверке ниже.
До схождения кэшей target (в обычном rollback) остаётся в maintenance 503; при
issuance failure hostname уже удалён, gateway остановлен.

```bash
# host: operator workstation
for resolver in 1.1.1.1 8.8.8.8 9.9.9.9; do
  dig +noall +answer "@$resolver" A search-ai-1859.duckdns.org
done
deploy/hermes/check_dns_source.sh
```

После истечения TTL и успешного `check_dns_source.sh` подтвердите recovery
(при issuance failure) и уберите target vhost. Если owner утвердил
`RPO=smoke-only`, передайте `RPO_MODE=smoke-only` в вызов ниже:

```bash
# host: hermes-orenda
set -euo pipefail
cd /srv/webaccess-ai
if [[ -e /root/webaccess-migration/state.tls_failed ]]; then
  deploy/hermes/recover_issuance_failure.sh source
fi
deploy/hermes/caddy_site.sh rollback
systemctl is-active caddy
COMPOSE=(docker compose --project-directory /srv/webaccess-ai \
  --project-name webaccess-ai-hermes \
  -f /srv/webaccess-ai/docker-compose.yml \
  -f /srv/webaccess-ai/deploy/hermes/docker-compose.hermes.yml)
"${COMPOSE[@]}" --profile hermes --profile production stop gateway || true
"${COMPOSE[@]}" --profile hermes --profile preflight stop gateway-preflight || true
```

Rollback завершён только после: source `/healthz` 200; DNS проверен с
нескольких resolver'ов с учётом кэшей; target vhost удалён, Caddy активен;
target БД не повышалась; инцидент и проверки записаны; потраченная provider
quota зафиксирована (она необратима).

### 6.5 Roll-forward (если reverse restore нерепетирован/несовместим)

Roll-forward означает, что target остаётся production, source не
восстанавливается, а target-записи сохраняются. DNS остаётся на target; target
находится в maintenance после 6.2, gateway остановлен. Не начинайте
roll-forward, пока не зафиксированы RPO и сохраняемые target-записи.

#### 6.5.1 Source закрыт, target ещё в maintenance

```bash
# host: code-factory
set -euo pipefail
SOURCE_COMPOSE=(docker compose --project-directory /srv/webaccess-ai \
  -f /srv/webaccess-ai/docker-compose.yml)
# Never pipe Compose into grep: capture the output, check the exit code, then
# inspect the captured text.
if ! running="$("${SOURCE_COMPOSE[@]}" ps --status running --services)"; then
  echo "STOP: docker compose ps failed; refusing to assume the source is closed"
  exit 1
fi
for service in gateway crawl4ai; do
  if printf '%s\n' "$running" | grep -Fxq "$service"; then
    echo "STOP: source writer is running: $service; stop it and restore source 503 first"
    exit 1
  fi
done
for timer in webaccess-crawl4ai-warmup.timer webaccess-crawl4ai-restart.timer; do
  rc=0
  state="$(systemctl is-active "$timer" 2>/dev/null)" || rc=$?
  if [[ "$rc" == 0 ]]; then
    echo "STOP: $timer is active ($state)"
    exit 1
  fi
  if [[ "$rc" != 3 ]]; then
    echo "STOP: cannot determine $timer state (rc=$rc, output='$state'); refusing to assume it is inactive"
    exit 1
  fi
  if [[ "$state" != inactive ]]; then
    echo "STOP: $timer state is '$state', expected inactive"
    exit 1
  fi
done
echo "source gateway/writers stopped and timers inactive"
```

Ошибка `docker compose ps` и любой статус таймера, кроме точного `inactive`
(rc=3), блокируют roll-forward: `failed`, `activating`, `unknown` и ошибка
systemd не считаются остановленным состоянием.

Source ingress обязан оставаться закрытым (503 из 4.1.1):

```bash
# host: operator workstation
status="$(curl -sS -o /dev/null -w '%{http_code}' \
  --resolve search-ai-1859.duckdns.org:443:185.221.23.231 \
  https://search-ai-1859.duckdns.org/healthz)"
test "$status" = 503 || { echo "STOP: source ingress is $status, expected 503"; exit 1; }
```

Если source случайно уже запущен, сначала остановите его и верните maintenance
503 по 4.1.1. Не активируйте target, пока source может писать в старую БД.

#### 6.5.2 Запуск target gateway под maintenance

Maintenance 503 продолжает отвечать, пока gateway поднимается:

```bash
# host: hermes-orenda
set -euo pipefail
cd /srv/webaccess-ai
test "$(cat /root/webaccess-migration/state.kind)" = maintenance
COMPOSE=(docker compose --project-directory /srv/webaccess-ai \
  --project-name webaccess-ai-hermes \
  -f /srv/webaccess-ai/docker-compose.yml \
  -f /srv/webaccess-ai/deploy/hermes/docker-compose.hermes.yml)
"${COMPOSE[@]}" --profile hermes --profile production up -d gateway
curl -fsS http://127.0.0.1:8000/healthz
```

Если loopback health не зелёный — не активируйте production block:
`maintenance` уже стоит, gateway можно разбирать без влияния на DNS.

#### 6.5.3 Активация production block и проверки

```bash
# host: hermes-orenda
set -euo pipefail
cd /srv/webaccess-ai
deploy/hermes/caddy_site.sh check-production
sha256sum -c /root/webaccess-migration/Caddyfile.production.sha256
# Сценарий A: custom TLS обязан сохраниться; mismatch — блокер.
test "$(cat /root/webaccess-migration/state.tls)" = custom || {
  echo "STOP: roll-forward expected custom TLS; refusing to activate";
  exit 1;
}
deploy/hermes/caddy_site.sh activate
deploy/hermes/caddy_site.sh check-production
sha256sum -c /root/webaccess-migration/state.sha256
test "$(cat /root/webaccess-migration/state.kind)" = activated
timeout 180 deploy/hermes/wait_target_health.sh || {
  echo "STOP: TLS/health failed; returning target to a safe stopped state";
  deploy/hermes/rollforward_failure.sh;
  exit 1;
}
```

Handler запускается в новом shell и не наследует `COMPOSE` из 6.5.2:
`rollforward_failure.sh` сам собирает полный Compose invocation, сначала
переводит Caddy в `maintenance` (или в `rollback` при `state.tls_failed`), затем
останавливает gateway/gateway-preflight и возвращает non-zero, если безопасное
состояние не достигнуто. Поэтому `set -u` больше не может прервать handler до
остановки gateway.

Сертификат к этому моменту уже был выпущен (site был activated до 6.2),
поэтому возврат в `maintenance` не запускает новый ACME. Если health упал во
время первой активации до выпуска сертификата, используйте путь issuance
failure из 4.6, а не `maintenance`. Если source уже запущен — сначала
остановите его и верните source 503 по 6.5.1, затем повторите 6.5.2.

Для сценария B строку `test ... = custom` замените на `= acme`. Для сценария A
`check-production` и сравнение `state.tls` блокируют roll-forward при любом
mismatch сохранённого production block или TLS mode.

Проверьте TLS/state и чужие Orenda/Hermes routes из migration record:

```bash
# host: operator workstation
for resolver in 1.1.1.1 8.8.8.8 9.9.9.9; do
  dig +noall +answer "@$resolver" A search-ai-1859.duckdns.org
done
status="$(curl -sS -o /dev/null -w '%{http_code}' https://search-ai-1859.duckdns.org/healthz)"
test "$status" = 200 || { echo "STOP: public healthz is $status"; exit 1; }
```

Все resolver'ы должны отдавать `185.250.181.70`; DNS остаётся на target. Затем
выполните 4.7 и включите target timers по разделу 5.

### 6.6 Rollback до DNS switch

DNS ещё указывает на source, но target smoke уже пишет `usage_log` и расходует
provider quota. Поэтому default для этого случая — тот же путь 6.2 → 6.4:
maintenance 503 на target, freeze, snapshot/dump, reverse restore на source,
проверки, swap БД и только затем удаление target vhost. DNS при этом не
переключается (он и так на source).

Пропуск reverse restore и простой перезапуск source допустимы только при
письменно зафиксированном owner approval `RPO=smoke-only`: target DB
отбрасывается, provider quota остаётся потраченной. Guard ниже требует явный
`RPO_MODE`; без него команда отказывается работать.

```bash
# host: hermes-orenda
set -euo pipefail
cd /srv/webaccess-ai
test "${RPO_MODE:-}" = "smoke-only" || {
  echo "refusing: default is reverse restore per 6.2-6.4; RPO_MODE=smoke-only requires recorded owner approval";
  exit 1;
}
deploy/hermes/caddy_site.sh rollback
COMPOSE=(docker compose --project-directory /srv/webaccess-ai \
  --project-name webaccess-ai-hermes \
  -f /srv/webaccess-ai/docker-compose.yml \
  -f /srv/webaccess-ai/deploy/hermes/docker-compose.hermes.yml)
"${COMPOSE[@]}" --profile hermes --profile production stop gateway || true
"${COMPOSE[@]}" --profile hermes --profile preflight stop gateway-preflight || true
python3 deploy/hermes/preflight_guard.py freeze
ROLLBACK_DUMP=/root/webaccess-migration/rollback.dump
umask 077
"${COMPOSE[@]}" --profile hermes exec -T postgres sh -c \
  'exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc --no-owner --no-privileges' \
  >"$ROLLBACK_DUMP.partial"
test -s "$ROLLBACK_DUMP.partial"
mv "$ROLLBACK_DUMP.partial" "$ROLLBACK_DUMP"
chmod 0600 "$ROLLBACK_DUMP"
sha256sum "$ROLLBACK_DUMP" >"$ROLLBACK_DUMP.sha256"
chmod 0600 "$ROLLBACK_DUMP.sha256"
```

Evidence dump сохраняется даже при отбрасывании target DB. Target остаётся
остановленным, его БД не повышается. Source не восстанавливается и не
перезапускается с target-данными:

```bash
# host: code-factory
set -euo pipefail
cd /srv/webaccess-ai
docker compose start gateway crawl4ai
systemctl start webaccess-crawl4ai-warmup.timer webaccess-crawl4ai-restart.timer
docker compose exec -T caddy caddy reload --config /etc/caddy/Caddyfile
docker compose exec -T postgres sh -c \
  'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc \
     "select version_num from alembic_version;"'
```

Проверьте source `pg_isready`, `alembic_version`, counts и public `/healthz`
200 (DNS уже на source). В migration record запишите `RPO=smoke-only`, что
target DB отброшена и какие записи потеряны.

## 7. Открытые вопросы и решения владельца

1. **ACME-сценарий.** Системный Caddy не имеет проверенного DNS-01-модуля;
   default — сценарий B. Для A нужна некоммитимая конфигурация и bounded wait
   (4.6).
2. **RPO и rollback rehearsal.** Default — RPO=0 reverse restore, в том числе
   при rollback до DNS switch; roll-forward только как исключение. Отрепетируйте
   до окна. Smoke пишет `usage_log`/quota, поэтому пропуск reverse restore
   (`RPO_MODE=smoke-only`) и отбрасывание target DB требуют письменного owner
   approval.
3. **Ёмкость target.** 5,8 GiB RAM, 1,7 GiB занято; Compose ceilings ~3,9 GiB.
   Проверьте Crawl4AI peak/OOM в preflight.
4. **Воспроизводимость gateway.** Только `docker save/load`; rebuild требует
   digest-pinned base и отдельной проверки.
5. **SearXNG secret.** Deployed-файл содержит secret в комментарии. Решите:
   перевыпустить secret или удалить комментарий; не копируйте файл дословно.
6. **Передача секретов.** `FERNET_KEY` неизменен, fingerprints совпадают;
   `POSTGRES_USER`/`POSTGRES_DB` совместимы с dump; канал передачи одобрен.
7. **Admin password / Crawl4AI token.** Решение о ротации; при ротации обновите
   обе стороны и запишите.
8. **DNS/TTL ownership.** A-запись уже переключали преждевременно; подтвердите
   команду владельца DNS, TTL 60 с и multi-resolver проверку. Gate-скрипт
   обязателен.
9. **Target backup retention.** `KEEP_DAYS=14` по умолчанию; подтвердите policy
   и внешнее хранение копий.
