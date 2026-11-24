-- Deterministic schema snapshot for webaccess-ai preflight.
--
-- Captures only schema objects (no row data, no sequence counters, no query
-- text). Run it against the source before/after the preflight dump and against
-- the restored preflight database; compare the results with
-- deploy/hermes/compare_preflight_snapshot.sh.
--
-- Usage:
--   psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -f - \
--     < deploy/hermes/sql/snapshot_schema.sql
\pset tuples_only on
\pset format unaligned
\pset fieldsep '|'

select 'table', table_name
from information_schema.tables
where table_schema = 'public'
order by table_name;

select 'column',
       table_name || '|' || column_name || '|' || data_type || '|' ||
       is_nullable || '|' || coalesce(column_default, '')
from information_schema.columns
where table_schema = 'public'
order by table_name, ordinal_position;

select 'index', schemaname || '|' || tablename || '|' || indexname
from pg_indexes
where schemaname = 'public'
order by tablename, indexname;

select 'constraint',
       c.relname || '|' || con.conname || '|' || pg_get_constraintdef(con.oid)
from pg_constraint con
join pg_class c on c.oid = con.conrelid
join pg_namespace n on n.oid = c.relnamespace
where n.nspname = 'public'
order by c.relname, con.conname;

select 'sequence', sequence_name
from information_schema.sequences
where sequence_schema = 'public'
order by sequence_name;

select 'alembic_version', version_num from alembic_version;
