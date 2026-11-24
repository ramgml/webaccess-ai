-- Read-only migration snapshot for webaccess-ai.
--
-- Run against the source, the restored preflight/rollback database and the
-- target working database. The output is deterministic and contains no search
-- query text, token hashes, encrypted provider keys or secrets.
--
-- Usage:
--   psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -f - \
--     < deploy/hermes/sql/snapshot.sql
\pset tuples_only on
\pset format unaligned
\pset fieldsep '|'

select 'alembic_version', version_num from alembic_version;
select 'providers_count', count(*)::text from providers;
select 'providers_quota_sum', coalesce(sum(monthly_quota), 0)::text from providers;
select 'provider:' || id,
       type || '|' || capability || '|' || coalesce(monthly_quota::text, '') ||
       '|' || reset_day || '|' || enabled
from providers
order by id;
select 'api_keys_count', count(*)::text from api_keys;
select 'api_key:' || id,
       provider_id || '|' || status || '|' || coalesce(exhausted_until::text, '') ||
       '|' || key_mask
from api_keys
order by id;
select 'agent_tokens_count', count(*)::text from agent_tokens;
select 'agent_token:' || id,
       enabled || '|' || created_at::text
from agent_tokens
order by id;
select 'usage_log_count', count(*)::text from usage_log;
select 'usage_log_latest', coalesce(max(created_at)::text, '') from usage_log;
select 'usage_by_status:' || status, count(*)::text
from usage_log
group by status
order by status;
select 'usage_by_provider:' || coalesce(provider_id::text, 'null'), count(*)::text
from usage_log
group by provider_id
order by 1;
