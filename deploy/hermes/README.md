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
| `Caddyfile.webaccess` | Append-only production site для системного Caddy |
| `check_config.py` | Проверяет все целевые profiles и (если доступно) синтаксис Caddy |
| `check_dns_source.sh` | Read-only gate: production-имя всё ещё указывает на source |
| `check_images.sh` | Read-only gate: image ID на target совпадают с аудитом source |

## Compose profiles

Всегда используйте базовый файл вместе с этим override. Запускать базовый файл
на target отдельно запрещено: в нём есть встроенный Caddy и mutable-теги.

```bash
cd /srv/webaccess-ai
COMPOSE=(docker compose -f docker-compose.yml -f deploy/hermes/docker-compose.hermes.yml)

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
COMPOSE=(docker compose -f docker-compose.yml -f deploy/hermes/docker-compose.hermes.yml)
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

Проверить snippet собственным Caddy target, не создавая там файл, можно через
stdin (read-only):

```bash
ssh hermes-orenda 'caddy validate --config - --adapter caddyfile' \
  < deploy/hermes/Caddyfile.webaccess
```

## Активация и rollback Caddy

В системном Caddyfile есть другие production-маршруты. Никогда не заменяйте
его файлом `Caddyfile.webaccess`: добавьте snippet в копию, проверьте весь файл,
просмотрите diff и только потом устанавливайте атомарно.

Задайте пути на `hermes-orenda`:

```bash
TS="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP="/root/webaccess-migration/Caddyfile.pre-webaccess-$TS"
CANDIDATE="/root/webaccess-migration/Caddyfile.candidate-$TS"
install -d -m 0700 /root/webaccess-migration
cp -a /etc/caddy/Caddyfile "$BACKUP"
cp -a /etc/caddy/Caddyfile "$CANDIDATE"
cat /srv/webaccess-ai/deploy/hermes/Caddyfile.webaccess >> "$CANDIDATE"
caddy validate --config "$CANDIDATE" --adapter caddyfile
diff -u "$BACKUP" "$CANDIDATE"   # только добавленный site, ничего больше
```

Активация зависит от сценария. Выберите один сценарий до окна миграции и
зафиксируйте его в migration record.

### Сценарий A — DNS-01 или заранее подготовленный сертификат

Сертификат получают/загружают до переключения DNS. Используйте этот сценарий,
только если в системном Caddy уже работает DNS-01-модуль с credentials или
сертификаты подготовлены локально. Не кладите DNS credentials и приватные ключи
в этот репозиторий.

1. Добавьте нужную директиву `tls` в локальную, некоммитимую копию candidate
   (например, `tls { dns <provider> }` или
   `tls /path/fullchain.pem /path/key.pem`).
2. Проверьте и сравните весь candidate, как выше.
3. Активируйте до переключения DNS:

   ```bash
   cp "$CANDIDATE" /etc/caddy/Caddyfile.new
   chmod 0644 /etc/caddy/Caddyfile.new
   mv /etc/caddy/Caddyfile.new /etc/caddy/Caddyfile
   systemctl reload caddy
   systemctl is-active caddy
   ```

4. Докажите production TLS прямым обращением к IP target с production
   SNI/Host, пока DNS ещё указывает на source:

   ```bash
   curl -fsS --resolve search-ai-1859.duckdns.org:443:185.250.181.70 \
     https://search-ai-1859.duckdns.org/healthz
   ```

5. Проверьте чужие маршруты, перечисленные в migration record, и только потом
   продолжайте.

### Сценарий B — HTTP-01 / TLS-ALPN-01 после переключения DNS

Это сценарий по умолчанию для текущего системного Caddy, пока DNS-01 не
подтверждён.

1. До cutover только создайте, проверьте и сравните candidate. **Не**
   устанавливайте его и не перезагружайте Caddy: это запустит ACME против
   старого DNS target и может уйти в retry/backoff.
2. После подтверждения переключения DNS на нескольких resolver'ах
   активируйте candidate так же, как в сценарии A, затем дождитесь выпуска
   сертификата с явным timeout:

   ```bash
   timeout 180 bash -c '
     until curl -fsS --resolve search-ai-1859.duckdns.org:443:185.250.181.70 \
       https://search-ai-1859.duckdns.org/healthz >/dev/null; do sleep 5; done'
   ```

3. При timeout или ошибке сертификата немедленно верните backup и
   перезагрузите Caddy (см. rollback ниже), затем выполните выбранный в runbook
   DNS/data rollback.

### Rollback изменения Caddy

```bash
cp "$BACKUP" /etc/caddy/Caddyfile.new
chmod 0644 /etc/caddy/Caddyfile.new
mv /etc/caddy/Caddyfile.new /etc/caddy/Caddyfile
systemctl reload caddy
systemctl is-active caddy
caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
```

Восстановленный конфиг убирает только site webaccess-ai и сохраняет все
существовавшие маршруты. После reload повторно проверьте чужие маршруты из
migration record. В сценарии B не активируйте site снова, пока не решены вопросы
DNS и data rollback.

## Граница production

Эти файлы только подготовлены, проверены и закоммичены. При подготовке не
останавливались контейнеры, не менялись DNS-записи, не выполнялись
`pg_dump`/restore и не копировались секреты.
