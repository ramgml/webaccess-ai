# Аудит drift source — webaccess-ai на code-factory

Дата: 2026-11-24. Область: read-only сравнение deployed source в
`/srv/webaccess-ai` с коммитом
`49ecf9f943e1ebd9aa0f2e5f26ae9c37767af353` (база ветки
`chore/hermes-migration`, `main`). Секреты не читались и не копировались.

## Вывод

Не найдено drift кода или конфигурации, который блокирует миграцию с
сохранением идентичности. Файлы deployed source совпадают с проверенным
коммитом; отличия — только environment-specific сгенерированные данные
(SearXNG secret) и игнорируемые runtime-артефакты (`__pycache__`).

В source нет `.git`, поэтому коммит установлен по совпадению хэшей файлов, а не
по метаданным Git.

## Метод

1. На source захэшировать каждый не-скрытый обычный файл вне `backups/` и те
   dotfiles, которые безопасно сравнивать. `.env` и другие dotenv-файлы
   исключены из набора; значения секретов не читались.
2. Захэшировать те же файлы в чистом checkout `49ecf9f` и сравнить по
   относительному пути и SHA-256.
3. Сравнить файлы внутри работающего gateway-контейнера в `/srv/app` (без
   `__pycache__`) с checkout.
4. Прочитать image ID и RepoDigests через `docker image inspect`; локальный ID
   gateway не считать публично pullable registry digest.
5. Прочитать ревизию Alembic из PostgreSQL read-only запросом.

Репрезентативные read-only команды (`.env` не открывается):

```bash
ssh code-factory 'cd /srv/webaccess-ai && \
  find . -type f -not -path "./backups/*" | grep -v "/\." | sort | xargs sha256sum'

docker exec webaccess-ai-gateway-1 sh -c \
  'cd /srv/app && find app migrations -type f -not -path "*/__pycache__/*" \
   | sort | xargs sha256sum'

docker image inspect postgres:16-alpine searxng/searxng:latest \
  unclecode/crawl4ai:latest webaccess-ai-gateway \
  --format '{{.Id}}|{{json .RepoDigests}}|{{json .RepoTags}}'
```

## Результаты

### Файлы

- Сравнено 85 не-скрытых tracked-файлов; 84 совпадают побайтово.
- `.dockerignore`, `.gitignore`, `.pre-commit-config.yaml` и `.env.example`
  тоже совпадают побайтово. `.env` не читался.
- `searxng/settings.yml` — единственный отличающийся файл. Если исключить
  сгенерированную строку `server.secret_key`, оставшееся отличие — комментарий
  с подсказкой деплоя, содержащий тот же сгенерированный секрет. Функциональные
  настройки идентичны. Считайте файл environment-specific; не копируйте его на
  target как есть (см. замечание по безопасности ниже).
- В работающем gateway-контейнере 52 файла в `app/` и `migrations/`; все
  совпадают с checkout. Контейнер работает на Python 3.13.11, что соответствует
  зафиксированному base в `Dockerfile`.
- На хосте есть `app/**/__pycache__/*.cpython-314.pyc`, но контейнер их не
  использует (Python 3.13); это игнорируемый runtime-артефакт.

### Образы

| Сервис | Проверенная ссылка | Image ID |
|---|---|---|
| PostgreSQL | `postgres@sha256:0cefaabd882e42bcb2a2f3dc56d3ce4770560ba62fd7f197f1a2e008fd5731ab` | `sha256:0cefaabd882e42bcb2a2f3dc56d3ce4770560ba62fd7f197f1a2e008fd5731ab` |
| SearXNG | `searxng/searxng@sha256:64936ab0847aae6494d37edf688ce792b262e8467d48ad844c0bf3f899a45249` | `sha256:64936ab0847aae6494d37edf688ce792b262e8467d48ad844c0bf3f899a45249` |
| Crawl4AI | `unclecode/crawl4ai@sha256:0b05666882bfb67f45d559a5b827839c54127b74aedd723f8ab338a3571b5fc9` | `sha256:0b05666882bfb67f45d559a5b827839c54127b74aedd723f8ab338a3571b5fc9` |
| Gateway | `webaccess-ai-gateway:sha-49ecf9f` (локальный, не pullable) | `sha256:b0ca3362cdf9ec98dae4595d637f4e41515f90da7ec0a35f70a48e1f237a57c0` |

Gateway нужно переносить через `docker save/load`; это не registry digest, и его
нельзя пересобирать из mutable base во время миграции.

### База данных

`alembic_version` на source — `0005`, совпадает с head репозитория
(`20261028_0005_http_extractor`). Незавершённых миграций не обнаружено.

## Замечания и границы

1. **Секрет продублирован в комментарии деплоя.** В deployed
   `searxng/settings.yml` сгенерированный `server.secret_key` присутствует и в
   закомментированном примере `sed`, и в активной строке. Значение здесь не
   воспроизводится. При подготовке target сгенерируйте новый secret или
   удалите комментарий до установки файла; не копируйте deployed-файл дословно
   в отчёты, тикеты или репозиторий. Перевыпуск секрета SearXNG инвалидирует
   только существующие cookies/сессии настроек SearXNG; подтвердите влияние в
   рамках согласованной процедуры секретов.
2. **В source нет Git-метаданных.** Идентичность установлена по хэшам. Любое
   будущее изменение source вне Git проявится как drift; повторите аудит перед
   финальным cutover.
3. **Environment-значения вне области аудита.** `.env`, provider keys, agent
   tokens, `FERNET_KEY` и пароли намеренно не читались. Совместимость
   `POSTGRES_USER`/`POSTGRES_DB`/`FERNET_KEY` подтверждает release operator
   через согласованный секретный канал.
4. **Live source может измениться.** Аудит — это снимок. Повторите сравнение
   хэшей непосредственно перед финальным дампом; если файлы source изменились
   после `49ecf9f`, остановитесь и пересмотрите решение, а не предполагайте
   идентичность.
