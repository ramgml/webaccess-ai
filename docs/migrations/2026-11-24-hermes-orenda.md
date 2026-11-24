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
| Migration record | не-секретный файл вне репозитория: SHA, image ID, хэши дампов, проверки DNS/Caddy, результаты smoke |

Ссылки на образы зафиксированы в `deploy/hermes/docker-compose.hermes.yml`.
Gateway — локальный образ (`webaccess-ai-gateway:sha-49ecf9f`, ID
`sha256:b0ca3362cdf9ec98dae4595d637f4e41515f90da7ec0a35f70a48e1f237a57c0`)
и переносится через `docker save/load`, а не пересборкой.

Все target-сниппеты предполагают подготовленный shell (повторите после
переподключения):

```bash
cd /srv/webaccess-ai
COMPOSE=(docker compose -f docker-compose.yml -f deploy/hermes/docker-compose.hermes.yml)
```

Source-сниппеты используют базовый source deployment и его собственный
`docker compose`; `deploy/hermes/` там не применяется.

## 2. Обязательные gates

Каждый gate блокирующий. Зафиксируйте результат в migration record; не
продолжайте при warning.

1. **Owner approval** на maintenance window, выбранный ACME-сценарий и
   rollback/RPO policy. По умолчанию потеря данных запрещена.
2. **DNS gate — до cutover имя должно оставаться на source.** Это обязательно,
   потому что A-запись уже один раз преждевременно переключали на target и
   вернули обратно. Не полагайтесь на текущее состояние:

   ```bash
   deploy/hermes/check_dns_source.sh
   # и из сети target:
   ssh hermes-orenda 'cd /srv/webaccess-ai && deploy/hermes/check_dns_source.sh'
   ```

   Скрипт должен вывести `OK` по каждому resolver'у и public `/healthz` 200,
   затем `gate: DNS is on the source host`. Если хотя бы один resolver отдаёт
   target или health check не 200 — **остановитесь**: не начинайте cutover, не
   активируйте target Caddy site и не меняйте DNS. Зафиксируйте наблюдение и
   дождитесь истечения TTL/кэшей resolver'ов.
3. **Идентичность source.** Повторите метод аудита из source-audit документа.
   Если файлы изменились после `49ecf9f` — остановитесь и пересмотрите решение.
4. **Образы.** На target после pull/load:

   ```bash
   deploy/hermes/check_images.sh
   ```

   Должно быть `images: OK`. Не подставляйте `latest` и не пересобирайте
   gateway из mutable base.
5. **Конфигурация.** Локально и на target:

   ```bash
   python3 deploy/hermes/check_config.py
   ssh hermes-orenda 'caddy validate --config - --adapter caddyfile' \
     < deploy/hermes/Caddyfile.webaccess
   ```

6. **Backup и candidate Caddy.** Сохраните точный системный Caddyfile, создайте
   candidate добавлением только `deploy/hermes/Caddyfile.webaccess`, проверьте
   его и просмотрите diff. Процедура — в `deploy/hermes/README.md`.
7. **Ёмкость и порты.** На target убедитесь, что `8000`, `8001`, `5432`, `8080`,
   `11235` свободны, системный Caddy активен, а свободной памяти/диска хватает
   на лимиты вместе с текущей нагрузкой Orenda/Mission Control. Сейчас лимиты
   дают суммарно 3,9 GiB потолка на хосте с 5,8 GiB; следите за Crawl4AI во
   время preflight.
8. **Секреты.** `.env`, `FERNET_KEY`, DB credentials и provider keys передаются
   по согласованному секретному каналу. Никогда не копируйте `.env` в
   репозиторий, отчёт, тикет или history. `FERNET_KEY` должен остаться
   неизменным, иначе старые provider keys не расшифруются.
9. **Backups.** Есть свежий source dump, успешно восстановленный в чистую
   preflight-БД. Финальный dump делается только после quiesce.

## 3. Preflight: production cutover ещё не выполняется

### 3.1 Подготовка target

1. Разместите этот коммит в `/srv/webaccess-ai` на `hermes-orenda` и передайте
   `.env` по секретному каналу.
2. Перенесите gateway через `docker save/load`, скачайте pinned внешние digest'ы,
   выполните `deploy/hermes/check_images.sh`.
3. Перенесите конфигурацию SearXNG безопасно. **Не** копируйте deployed-файл
   дословно: в его комментарии есть сгенерированный секрет. Сгенерируйте новый
   `server.secret_key` или удалите комментарий и зафиксируйте последствия для
   сессий SearXNG.
4. Подтвердите совместимость `POSTGRES_USER`/`POSTGRES_DB` с source dump и что
   никакие другие БД/сервисы target не затрагиваются.

Запустите только data-сервисы target:

```bash
cd /srv/webaccess-ai
COMPOSE=(docker compose -f docker-compose.yml -f deploy/hermes/docker-compose.hermes.yml)
"${COMPOSE[@]}" --profile hermes up -d postgres searxng crawl4ai
"${COMPOSE[@]}" --profile hermes ps
```

Не запускайте `caddy` (profile `builtin-caddy`) и production gateway.

### 3.2 Создание отдельной чистой preflight-БД

`webaccess_preflight` одноразовая и выделенная. Другие БД target вне области
операции.

```bash
"${COMPOSE[@]}" --profile hermes exec -T postgres sh -s <<'SQL'
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres \
  -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = 'webaccess_preflight' AND pid <> pg_backend_pid();" \
  -c "DROP DATABASE IF EXISTS webaccess_preflight;" \
  -c "CREATE DATABASE webaccess_preflight OWNER \"$POSTGRES_USER\";"
SQL
```

### 3.3 Preflight dump и restore

Сделайте consistent snapshot работающего source (writers не останавливаются).
Дамп — секрет: он передаётся по SSH в каталог `0700`, никогда в репозиторий.

```bash
# на рабочей станции operator'а
set -o pipefail
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
ssh code-factory "cd /srv/webaccess-ai && docker compose exec -T postgres sh -c 'exec pg_dump -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -Fc --no-owner --no-privileges'" \
  | ssh hermes-orenda "umask 077; install -d -m 0700 /root/webaccess-migration; cat > /root/webaccess-migration/preflight-$STAMP.dump"
```

Проверьте архив и восстановите его атомарно:

```bash
ssh hermes-orenda "cd /srv/webaccess-ai && docker compose -f docker-compose.yml -f deploy/hermes/docker-compose.hermes.yml --profile hermes exec -T postgres pg_restore -l < /root/webaccess-migration/preflight-$STAMP.dump > /dev/null && echo archive_ok"
ssh hermes-orenda "sha256sum /root/webaccess-migration/preflight-$STAMP.dump"

ssh hermes-orenda "cd /srv/webaccess-ai && docker compose -f docker-compose.yml -f deploy/hermes/docker-compose.hermes.yml --profile hermes exec -T postgres sh -c 'exec pg_restore -U \"\$POSTGRES_USER\" -d webaccess_preflight --single-transaction --no-owner --no-privileges' < /root/webaccess-migration/preflight-$STAMP.dump"
```

`--single-transaction` не оставляет частичных данных при ошибке. Если restore
упал, не повторяйте поверх частичной БД: пересоздайте `webaccess_preflight` по
шагу 3.2 и восстановите заново.

Один раз выполните миграции и проверки:

```bash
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

Ожидается `0005` и счётчики, совпадающие со snapshot source (снимите счётчики
source тем же запросом непосредственно перед dump). Расхождение — блокер; не
«исправляйте» его редактированием строк.

### 3.4 Preflight gateway

```bash
"${COMPOSE[@]}" --profile hermes --profile preflight up -d gateway-preflight
curl -fsS http://127.0.0.1:8001/healthz
```

Smoke на loopback `:8001` с существующим agent token через curl config `0600`
или одобренный клиент (никогда не передавайте токен аргументом командной
строки):

- `/v1/search` с `provider: "searxng"`;
- один минимальный запрос с fallback на платный провайдер (это расходует
  реальную квоту; зафиксируйте side effect);
- `/v1/extract`, включая JS-страницу, которая доходит до Crawl4AI;
- `/v1/stats`;
- вход в админку через SSH tunnel:
  `ssh -L 8001:127.0.0.1:8001 hermes-orenda`, затем
  `http://127.0.0.1:8001/admin`;
- существующий agent token работает;
- зашифрованные provider keys работают через платный запрос; значения ключей
  не печатать.

Сценарий A (DNS-01/заранее подготовленный сертификат) может активировать
production Caddy site уже сейчас и проверить TLS через `--resolve` на IP target,
пока DNS ещё указывает на source. Сценарий B **не должен** активировать site до
переключения DNS. См. `deploy/hermes/README.md`.

В конце остановите preflight gateway и проверьте отсутствие target DB writers:

```bash
"${COMPOSE[@]}" --profile hermes --profile preflight stop gateway-preflight
"${COMPOSE[@]}" --profile hermes exec -T postgres sh -s <<'SQL'
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc \
  "select count(*) from pg_stat_activity
   where datname = current_database() and pid <> pg_backend_pid()
     and state in ('active','idle in transaction','idle in transaction (aborted)');"
SQL
```

Результат должен быть `0`. Preflight-БД не является рабочей и никогда не
повышается до рабочей.

## 4. Финальный cutover

Выполните `deploy/hermes/check_dns_source.sh` непосредственно перед шагом 4.1.
Если gate не прошёл — остановитесь.

### 4.1 Quiesce source

#### 4.1.1 Maintenance ingress и drain

Переведите source ingress в maintenance и дождитесь завершения in-flight
запросов:

```bash
ssh code-factory 'cd /srv/webaccess-ai && docker compose exec -T caddy sh -s' <<'CADDY'
cat > /tmp/Caddyfile.maintenance <<'EOF'
{$SEARCH_DOMAIN} {
	respond "maintenance" 503
	header Retry-After 300
}
EOF
caddy reload --config /tmp/Caddyfile.maintenance
CADDY
```

Временный файл живёт только в контейнере; после restart контейнера снова
используется смонтированный оригинал. Подтвердите, что публичный endpoint
отдаёт 503:

```bash
curl -sS -o /dev/null -w '%{http_code}\n' https://search-ai-1859.duckdns.org/healthz
```

#### 4.1.2 Проверка drain

```bash
sleep 30
ssh code-factory 'cd /srv/webaccess-ai && docker compose exec -T postgres sh -s' <<'SQL'
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc \
  "select count(*) from pg_stat_activity
   where datname = current_database() and pid <> pg_backend_pid()
     and state in ('active','idle in transaction','idle in transaction (aborted)');"
SQL
```

Требуется `0`. Иначе посмотрите `pg_stat_activity` (application/user/state, без
текста запросов), остановите оставшийся writer и повторите.

#### 4.1.3 Остановка source writers и timers

```bash
ssh code-factory 'systemctl stop webaccess-crawl4ai-warmup.timer webaccess-crawl4ai-restart.timer'
ssh code-factory 'cd /srv/webaccess-ai && docker compose stop gateway crawl4ai'
```

Source Caddy остаётся включённым и отдаёт 503. Source gateway и Crawl4AI
остаются остановленными на всё окно наблюдения.

Повторно проверьте active writers (`0`) и зафиксируйте счётчики source/ревизию
Alembic:

```bash
ssh code-factory 'cd /srv/webaccess-ai && docker compose exec -T postgres sh -s' <<'SQL'
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc \
  "select version_num from alembic_version;"
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c \
  "select 'providers' as table_name, count(*) from providers
   union all select 'api_keys', count(*) from api_keys
   union all select 'agent_tokens', count(*) from agent_tokens
   union all select 'usage_log', count(*) from usage_log;"
SQL
```

### 4.2 Финальный dump

Только после quiesce. HTTP gate теперь ожидаемо отдаёт 503, поэтому проверяем
только DNS; полный gate с `/healthz` 200 должен был пройти до шага 4.1.

```bash
SKIP_HEALTH=1 deploy/hermes/check_dns_source.sh
```

```bash
set -o pipefail
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
ssh code-factory "cd /srv/webaccess-ai && docker compose exec -T postgres sh -c 'exec pg_dump -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -Fc --no-owner --no-privileges'" \
  | ssh hermes-orenda "umask 077; install -d -m 0700 /root/webaccess-migration; cat > /root/webaccess-migration/final-$STAMP.dump"
```

Проверьте список архива и зафиксируйте размер/SHA-256 на target. Если pipe или
проверка упали, удалите частичный файл и повторите; не восстанавливайте
частичный dump.

### 4.3 Пересоздание только выделенной рабочей БД

Рабочая БД target должна быть чистой. Никогда не восстанавливайте поверх
preflight-БД или БД, принимавшей target-записи. Guard ниже отказывается от
системных БД и работает только с настроенной `$POSTGRES_DB`; другие БД не
затрагиваются.

```bash
"${COMPOSE[@]}" --profile hermes exec -T postgres sh -s <<'SQL'
case "$POSTGRES_DB" in
  postgres|template0|template1|"") echo "refusing to recreate $POSTGRES_DB" >&2; exit 1 ;;
esac
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres \
  -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '$POSTGRES_DB' AND pid <> pg_backend_pid();" \
  -c "DROP DATABASE IF EXISTS \"$POSTGRES_DB\";" \
  -c "CREATE DATABASE \"$POSTGRES_DB\" OWNER \"$POSTGRES_USER\";"
SQL
```

Зафиксируйте `select datname from pg_database order by 1` до и после; исчезнуть
и появиться снова может только выделенная рабочая БД. Если изменилась любая
другая БД — остановитесь.

### 4.4 Restore и однократные миграции

```bash
"${COMPOSE[@]}" --profile hermes exec -T postgres sh -c \
  'exec pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --single-transaction --no-owner --no-privileges' \
  < /root/webaccess-migration/final-$STAMP.dump

"${COMPOSE[@]}" --profile hermes --profile production run --rm --no-deps gateway \
  uv run --no-dev alembic upgrade head
```

При любой ошибке restore не продолжайте поверх частичных данных. Пересоздайте
чистую БД по 4.3 и восстановите снова. Проверьте `alembic_version = 0005`,
счётчики и состояние provider/token относительно quiesced snapshot source.

### 4.5 Запуск target gateway

```bash
"${COMPOSE[@]}" --profile hermes --profile production up -d gateway
curl -fsS http://127.0.0.1:8000/healthz
```

Выполните полный smoke из 3.4 на `:8000`, включая browser extract path, stats,
админку, существующий token и зашифрованные provider keys. Не переключайте DNS,
пока loopback smoke не зелёный.

### 4.6 Активация Caddy / переключение DNS

Следуйте выбранному сценарию в `deploy/hermes/README.md`.

- **Сценарий A:** vhost уже активирован, production TLS проверен через
  `--resolve` до переключения. Переключите DNS у владельца DNS и проверьте.
- **Сценарий B (текущий default, если DNS-01 не подтверждён):**
  1. Переключите A-запись у владельца DNS на `185.250.181.70`.
  2. Проверьте распространение с нескольких resolver'ов.
  3. Активируйте проверенный Caddy candidate и перезагрузите системный Caddy.
  4. Дождитесь выпуска сертификата с явным timeout (180 с), затем проверьте TLS.
  5. При сбое немедленно верните сохранённый Caddyfile и выполните DNS
     rollback; не оставляйте Caddy в retry.

Изменение DNS — действие владельца/DNS-провайдера; в репозитории нет DNS
credentials и автоматизации. Проверяйте минимум тремя resolver'ами и из второй
сети:

```bash
for r in 1.1.1.1 8.8.8.8 9.9.9.9; do dig +short @$r A search-ai-1859.duckdns.org; done
curl -fsS https://search-ai-1859.duckdns.org/healthz
```

Поскольку имя уже переключали преждевременно, ожидайте stale cached answers до
истечения TTL. Смотрите фактический TTL через `dig +noall +answer`. Не
объявляйте успех, пока хотя бы один resolver отдаёт source; не запускайте source
снова в этот период.

### 4.7 Проверки после переключения

- public `/healthz` 200 по HTTPS минимум из двух сетей;
- все браузеры/клиенты резолвят target;
- поиск через SearXNG и один минимальный платный fallback;
- extract через Crawl4AI;
- `/v1/stats`, админка, существующий token, provider keys;
- все существовавшие маршруты Orenda/Hermes в Caddy отвечают;
- source endpoint по-прежнему отдаёт контролируемый 503, source gateway/timers
  остановлены;
- логи target чистые, память Crawl4AI стабильна, backup job настроен только
  сейчас.

## 5. Наблюдение и вывод source

- Держите source gateway, Crawl4AI и timers остановленными 24–72 ч
  (согласованное окно), а source Caddy отдающим 503 только пока DNS-кэши могут
  указывать туда.
- Следите за ошибками target, памятью Crawl4AI, квотами провайдеров, HTTPS и
  backups.
- После приёмки и истечения DNS TTL: остановите source Caddy, удалите старые
  контейнеры, освободите `80/443` на `code-factory` и уберите source
  cron/timers, которые могут снова запустить writers.
- Храните source dumps и deployment files до конца rollback window; затем
  удалите по backup policy.
- Внешняя квота провайдеров, потраченная на smoke, необратима; зафиксируйте её.

## 6. Детерминированный rollback

Сначала заморозьте target writers; одновременная запись в оба контура
запрещена. До выбора пути зафиксируйте точное состояние target DB и внешние
side effects.

### До переключения DNS

```bash
# target: остановить gateways, данные оставить для разбора
cd /srv/webaccess-ai
COMPOSE=(docker compose -f docker-compose.yml -f deploy/hermes/docker-compose.hermes.yml)
"${COMPOSE[@]}" --profile hermes --profile production stop gateway || true
"${COMPOSE[@]}" --profile hermes --profile preflight stop gateway-preflight || true

# target Caddy: восстановить сохранённый pre-activation файл, если использовался
# сценарий A (команды в deploy/hermes/README.md)

# source: поднять writers, затем вернуть ingress
ssh code-factory 'cd /srv/webaccess-ai && docker compose start gateway crawl4ai'
ssh code-factory 'systemctl start webaccess-crawl4ai-warmup.timer webaccess-crawl4ai-restart.timer'
ssh code-factory 'cd /srv/webaccess-ai && docker compose exec -T caddy caddy reload --config /etc/caddy/Caddyfile'
```

Проверьте готовность source PostgreSQL через
`docker compose exec -T postgres pg_isready`, ревизию `0005`, счётчики и public
`/healthz` 200 (DNS всё ещё на source). Target остаётся остановленным; его БД не
повышается.

### После переключения DNS, значимых target-записей нет

1. Остановите target gateway/preflight; подтвердите отсутствие target writers.
   Оставьте target DB для разбора.
2. Восстановите target Caddy backup или оставьте site отдающим 5xx; не
   принимайте target-записи.
3. Верните A-запись на `185.221.23.231` у владельца DNS.
4. Проверьте целостность source DB (read-only
   `docker compose exec postgres pg_isready`, `alembic_version`, счётчики),
   запустите source gateway/Crawl4AI/timers, верните исходный source Caddyfile и
   проверьте `/healthz` 200.
5. Дождитесь истечения DNS-кэшей; проверьте с нескольких resolver'ов. Target
   остаётся остановленным на время propagation.

### После переключения DNS, target-записи есть

- Заморозьте target writers и сделайте проверенный target dump.
- Выполните **отрепетированный** обратный dump/restore в чистую
  source-совместимую БД, затем проверьте schema, `alembic_version`, счётчики,
  token/provider state и usage/quota state. Не открывайте source на запись до
  успешной проверки.
- Только после этого верните DNS и запустите source.
- Если обратный restore несовместим или не был отрепетирован — **roll-forward на
  target**, без импровизированного DNS rollback.
- Любая потеря target-данных требует явного owner approval и зафиксированного
  RPO. Политика по умолчанию запрещает потерю данных.

Rollback не завершён, пока DNS не проверен с нескольких resolver'ов с учётом
кэшей, старый target Caddy config не восстановлен (или site намеренно отдаёт
5xx), а инцидент и проверки не записаны. Квота провайдеров, потраченная во время
инцидента, необратима и должна быть зафиксирована.

## 7. Открытые вопросы и решения владельца

1. **ACME-сценарий ещё не выбран.** У системного Caddy нет проверенного
   DNS-01-модуля/credentials; до подтверждения владельцем считайте сценарием по
   умолчанию B (HTTP-01/TLS-ALPN-01 после switch). Для заранее подготовленного
   сертификата нужно отдельное решение о безопасной доставке без секретов в
   репозитории.
2. **Ёмкость target.** 5,8 GiB RAM, из них 1,7 GiB уже занято; потолки Compose
   дают ~3,9 GiB. Проверьте пик Crawl4AI и поведение при OOM во время
   preflight, при необходимости настройте лимиты до production-трафика.
3. **Воспроизводимость gateway.** Только `docker save/load` сохраняет
   проверенный образ. Для пересборки нужен base, зафиксированный по digest, и
   отдельная проверка воспроизводимости.
4. **Утечка секрета SearXNG.** В deployed-файле секрет продублирован в
   комментарии (см. source audit). Решите, перевыпускать секрет или удалять
   комментарий при подготовке target; не копируйте файл дословно.
5. **Передача секретов и совместимость БД.** Подтвердите неизменность
   `FERNET_KEY`, совместимость `POSTGRES_USER`/`POSTGRES_DB` с дампом и
   одобренный канал передачи. Ни одно из этих значений не должно попадать в
   репозиторий.
6. **Ротация admin password / Crawl4AI token.** Решение владельца; при ротации
   обновите обе стороны внутреннего канала и зафиксируйте изменение.
7. **Владение DNS/TTL и stale caches.** A-запись уже переключали преждевременно.
   Подтвердите команду владельца DNS, TTL (сейчас 60 с) и способ проверки
   resolver'ов; gate-скрипт обязателен, а не опционален.
8. **Репетиция rollback.** Выберите и отрепетируйте либо обратный
   dump/restore, либо roll-forward до окна; миграция не принимается без
   отрепетированного data-bearing rollback.
