-- Absolute integrity invariants for the restored webaccess-ai database.
--
-- Unlike snapshot.sql this is not compared with the source: every line is an
-- expected value that must hold in the restored/preflight database. It keeps
-- the live preflight useful when source writers changed rows during the dump.
--
-- Usage:
--   psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d webaccess_preflight -At -f - \
--     < deploy/hermes/sql/snapshot_invariants.sql
\pset tuples_only on
\pset format unaligned
\pset fieldsep '|'

select 'alembic_rows', count(*)::text from alembic_version;
select 'alembic_version', version_num from alembic_version;
select 'orphan_api_keys', count(*)::text
from api_keys k left join providers p on p.id = k.provider_id
where p.id is null;
select 'orphan_usage_provider', count(*)::text
from usage_log u left join providers p on p.id = u.provider_id
where u.provider_id is not null and p.id is null;
select 'orphan_usage_token', count(*)::text
from usage_log u left join agent_tokens t on t.id = u.agent_token_id
where u.agent_token_id is not null and t.id is null;
select 'empty_key_mask', count(*)::text from api_keys where key_mask = '';
select 'duplicate_provider_type', count(*)::text
from (select type from providers group by type having count(*) > 1) duplicates;
