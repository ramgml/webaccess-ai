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

Дамп — секрет: каталог `0700`, файл `0600`, fixed absolute path. Сначала
снимите source-счётчики (см. 4.1), затем дамп:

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
восстановите заново.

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

"${COMPOSE[@]}" --profile hermes exec -T postgres sh -s <<'SQL'
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d webaccess_preflight -Atc \
  "select version_num from alembic_version;"
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d webaccess_preflight -c \
  "select 'providers' as table_name, count(*) from providers
   union all select 'api_keys', count(*) from api_keys
   union all select 'agent_tokens', count(*) from agent_tokens
   union all select 'usage_log', count(*) from usage_log;"
SQL
```

Ожидается `0005` и счётчики source snapshot. Расхождение — блокер.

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
блоке, где выполняется restore:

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

"${COMPOSE[@]}" --profile hermes exec -T postgres sh -c \
  'exec pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --single-transaction --exit-on-error --no-owner --no-privileges' \
  <"$FINAL_DUMP" \
  && "${COMPOSE[@]}" --profile hermes --profile production run --rm --no-deps gateway \
       uv run --no-dev alembic upgrade head \
  || { echo "STOP: restore or migration failed; recreate the clean DB per 4.3 and restore again"; exit 1; }
```

При ошибке restore `--single-transaction` откатывает данные. Alembic в этом
случае **не запускается** (`&&`). Не мигрируйте поверх частичного restore:
только остановка, повторный guard/clean recreate по 4.3 и новый restore.

Проверьте `alembic_version = 0005`, счётчики и provider/token/usage/quota
состояние относительно quiesced source snapshot:

```bash
# host: hermes-orenda
cd /srv/webaccess-ai
COMPOSE=(docker compose --project-directory /srv/webaccess-ai \
  --project-name webaccess-ai-hermes \
  -f /srv/webaccess-ai/docker-compose.yml \
  -f /srv/webaccess-ai/deploy/hermes/docker-compose.hermes.yml)
"${COMPOSE[@]}" --profile hermes exec -T postgres sh -s <<'SQL'
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc \
  "select version_num from alembic_version;"
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c \
  "select 'providers' as table_name, count(*) from providers
   union all select 'api_keys', count(*) from api_keys
   union all select 'agent_tokens', count(*) from agent_tokens
   union all select 'usage_log', count(*) from usage_log;"
SQL
```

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
он сверяет SHA-256 baseline/candidate, валидирует Caddy до reload и
устанавливает файл атомарно.

#### Сценарий A — DNS-01 или заранее подготовленный сертификат

Ранний health 200 на `:8000` невозможен, пока production gateway не запущен;
кроме того, preflight gateway слушает `:8001`. Поэтому схема такая: сначала
4.5 (gateway на `:8000`), затем активация Caddy, затем bounded wait на
сертификат и health 200 по production SNI через `--resolve` — и только потом
DNS switch.

Если нужен DNS-01 или локальный сертификат, подготовьте **некоммитимую** копию
snippet с `tls` внутри managed block (`$STATE_DIR/Caddyfile.webaccess.dns01`,
mode `0600`); credentials/private keys в репозиторий не попадают.

```bash
# host: hermes-orenda
set -euo pipefail
cd /srv/webaccess-ai
TARGET_STATE=/root/webaccess-migration
SNIPPET="$TARGET_STATE/Caddyfile.webaccess.dns01" deploy/hermes/caddy_site.sh prepare
deploy/hermes/caddy_site.sh activate
test -s "$TARGET_STATE/Caddyfile.candidate"
sha256sum -c "$TARGET_STATE/Caddyfile.candidate.sha256"

deadline=$((SECONDS + 180))
until curl -fsS --resolve search-ai-1859.duckdns.org:443:185.250.181.70 \
    https://search-ai-1859.duckdns.org/healthz >/dev/null; do
  (( SECONDS < deadline )) || { echo "STOP: TLS/health timeout"; deploy/hermes/caddy_site.sh rollback; exit 1; }
  sleep 5
done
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
deadline=$((SECONDS + 180))
until curl -fsS --resolve search-ai-1859.duckdns.org:443:185.250.181.70 \
    https://search-ai-1859.duckdns.org/healthz >/dev/null; do
  (( SECONDS < deadline )) || {
    echo "STOP: certificate/health timeout; rolling back Caddy";
    deploy/hermes/caddy_site.sh rollback;
    exit 1;
  }
  sleep 5
done
```

При timeout/ошибке сертификата — немедленно `caddy_site.sh rollback`, затем DNS
и data rollback по разделу 6. Не оставляйте Caddy в retry.

#### Проверка DNS

```bash
# host: operator workstation
for resolver in 1.1.1.1 8.8.8.8 9.9.9.9; do
  dig +noall +answer "@$resolver" A search-ai-1859.duckdns.org
done
curl -fsS https://search-ai-1859.duckdns.org/healthz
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

Сначала заморозьте target writers; одновременная запись в оба контура
запрещена. Зафиксируйте точное состояние target DB и внешние side effects.

### 6.1 RPO и классификация target-записей

Production smoke уже пишет `usage_log` и расходует provider quota. Поэтому
«значимых записей нет» — неопределённое состояние и не используется. До окна
владелец выбирает одно:

| Ситуация | Default (RPO=0) | Допустимое исключение |
|---|---|---|
| Rollback до DNS switch | target не видит внешних клиентов; smoke-записи всё равно сохраняются reverse restore | owner может письменно принять `RPO=smoke-only` и отбросить target DB; provider quota всё равно списана |
| Rollback после DNS switch | reverse dump/restore всех target-записей | roll-forward на target, если reverse restore не отрепетирован |
| Reverse restore невозможен | roll-forward на target; DNS остаётся на target | отбросить target-записи только с явным owner approval и записанным RPO |

Любая потеря данных требует явного owner approval и записи RPO в migration
record.

### 6.2 Freeze target и сохранение dump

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

Guard `freeze` требует остановленные gateways и отсутствие non-idle сессий, но
не требует пустой рабочей БД: на target уже есть production-данные. Если guard не
прошёл — не продолжайте; разберите сессии вручную, не убивайте их
автоматически.

### 6.3 Target maintenance 503 до схождения DNS

Не убирайте vhost сразу: stale-клиенты ещё могут прийти на target. Переведите
managed block в maintenance и держите 503, пока DNS-кэши не сойдутся:

```bash
# host: hermes-orenda
cd /srv/webaccess-ai
deploy/hermes/caddy_site.sh maintenance
curl -fsS -o /dev/null -w '%{http_code}\n' --resolve search-ai-1859.duckdns.org:443:185.250.181.70 \
  https://search-ai-1859.duckdns.org/healthz || true
```

Ожидается `503`. Если maintenance candidate нельзя построить из-за дрейфа
Caddyfile, не восстанавливайте старый baseline поверх чужого файла: сначала
снимите diff и удалите только managed block (`caddy_site.sh rollback` с
`ALLOW_NEIGHBOR_DRIFT=1` после review).

### 6.4 Reverse restore (default)

Сначала верните DNS на source у владельца DNS и дождитесь, что source снова
принимает трафик; target остаётся в maintenance. Затем перенесите target dump
на source в каталог `0700`, проверьте SHA-256 и восстановите в чистую
`webaccess_rollback` (не в рабочую БД):

```bash
# host: operator workstation
set -euo pipefail
ssh hermes-orenda 'sha256sum /root/webaccess-migration/rollback.dump' > /tmp/rollback.sha
ssh hermes-orenda 'cat /root/webaccess-migration/rollback.dump' \
  | ssh code-factory 'umask 077; install -d -m 0700 /root/webaccess-rollback; \
      cat > /root/webaccess-rollback/rollback.dump; chmod 0600 /root/webaccess-rollback/rollback.dump'
ssh code-factory 'sha256sum /root/webaccess-rollback/rollback.dump' > /tmp/rollback.sha.remote
diff -u /tmp/rollback.sha /tmp/rollback.sha.remote
```

```bash
# host: code-factory
set -euo pipefail
cd /srv/webaccess-ai
ROLLBACK_DUMP=/root/webaccess-rollback/rollback.dump
test -s "$ROLLBACK_DUMP"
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

Проверьте схему и данные до открытия source на запись:

```bash
# host: code-factory
cd /srv/webaccess-ai
docker compose exec -T postgres sh -s <<'SQL'
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d webaccess_rollback -Atc \
  "select version_num from alembic_version;"
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d webaccess_rollback -c \
  "select 'providers' as table_name, count(*) from providers
   union all select 'api_keys', count(*) from api_keys
   union all select 'agent_tokens', count(*) from agent_tokens
   union all select 'usage_log', count(*) from usage_log;"
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d webaccess_rollback -c \
  "select status, count(*) from api_keys group by status order by status;
   select id, type, capability, monthly_quota, reset_day from providers order by id;
   select count(*) as usage_rows, max(created_at) as latest_usage from usage_log;
   select count(*) as exhausted_keys from api_keys where exhausted_until > now();"
SQL
```

Сверяйте не с устаревшим source snapshot, а с **target dump**, из которого
сделан rollback: schema и `alembic_version` обязаны быть source-compatible
(`0005`), а counts/token/provider state/`api_keys.status`/`exhausted_until`/
`usage_log` (из него выводится quota) — совпадать с target dump. Расхождение
между restored DB и target dump — стоп. Только после успеха остановите source
writers (они уже остановлены) и замените рабочую БД:

```bash
# host: code-factory
cd /srv/webaccess-ai
docker compose exec -T postgres sh -s <<'SQL'
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres -c \
  "select pg_terminate_backend(pid) from pg_stat_activity
   where datname = '$POSTGRES_DB' and pid <> pg_backend_pid() and state = 'idle';"
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres -c \
  "ALTER DATABASE \"$POSTGRES_DB\" RENAME TO gateway_pre_rollback;"
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres -c \
  "ALTER DATABASE webaccess_rollback RENAME TO \"$POSTGRES_DB\";"
SQL
```

Проверьте `alembic_version`, counts и `pg_isready` на рабочей БД, затем
запустите source:

```bash
# host: code-factory
cd /srv/webaccess-ai
docker compose start gateway crawl4ai
systemctl start webaccess-crawl4ai-warmup.timer webaccess-crawl4ai-restart.timer
docker compose exec -T caddy caddy reload --config /etc/caddy/Caddyfile
docker compose exec -T postgres pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB"
```

```bash
# host: operator workstation
deploy/hermes/check_dns_source.sh
```

До истечения DNS TTL target Caddy остаётся в maintenance 503. После схождения
кэшей на всех resolver'ах уберите target vhost:

```bash
# host: hermes-orenda
cd /srv/webaccess-ai
deploy/hermes/caddy_site.sh rollback
systemctl is-active caddy
```

Rollback завершён только после: DNS проверен с нескольких resolver'ов с учётом
кэшей; target vhost удалён; source `/healthz` 200; инцидент и проверки записаны;
потраченная provider quota зафиксирована (она необратима).

### 6.5 Roll-forward (если reverse restore нерепетирован/несовместим)

- Оставьте DNS на target и target gateway запущенным; maintenance 503 уберите
  только после решения roll-forward.
- Не восстанавливайте старую source DB поверх target-записей.
- Зафиксируйте в migration record, какие target-записи сохраняются и какой RPO
  принят; source остаётся остановленным.
- Если позже понадобится reverse restore, он выполняется только по 6.4 после
  отдельной репетиции.

### 6.6 Rollback до DNS switch

```bash
# host: hermes-orenda
cd /srv/webaccess-ai
deploy/hermes/caddy_site.sh rollback   # если сценарий A уже активировал site
cd /srv/webaccess-ai
COMPOSE=(docker compose --project-directory /srv/webaccess-ai \
  --project-name webaccess-ai-hermes \
  -f /srv/webaccess-ai/docker-compose.yml \
  -f /srv/webaccess-ai/deploy/hermes/docker-compose.hermes.yml)
"${COMPOSE[@]}" --profile hermes --profile production stop gateway || true
"${COMPOSE[@]}" --profile hermes --profile preflight stop gateway-preflight || true

# host: code-factory
cd /srv/webaccess-ai
docker compose start gateway crawl4ai
systemctl start webaccess-crawl4ai-warmup.timer webaccess-crawl4ai-restart.timer
docker compose exec -T caddy caddy reload --config /etc/caddy/Caddyfile
```

Target остаётся остановленным, его БД не повышается. Проверьте source
`pg_isready`, `alembic_version`, counts и public `/healthz` 200 (DNS ещё на
source).

## 7. Открытые вопросы и решения владельца

1. **ACME-сценарий.** Системный Caddy не имеет проверенного DNS-01-модуля;
   default — сценарий B. Для A нужна некоммитимая конфигурация и bounded wait
   (4.6).
2. **RPO и rollback rehearsal.** Выберите default RPO=0 reverse restore или
   roll-forward; отрепетируйте до окна. Smoke пишет `usage_log`/quota, поэтому
   отбрасывание target DB требует письменного owner approval.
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
