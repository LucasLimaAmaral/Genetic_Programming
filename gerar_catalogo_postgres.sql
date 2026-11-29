-- gerar_catalogo_postgres.sql
-- Gera o catálogo (JSON) usado pelo otimizador_ra.py a partir das
-- estatísticas que o próprio PostgreSQL mantém para o seu otimizador.
--
-- Uso (troque "loja" pelo nome do banco):
--     psql -d Ecoomerce -At -f gerar_catalogo_postgres.sql -o catalogo.json
--
-- Outro schema (o padrão é public):
--     psql -d Ecoomerce -At -v schema=vendas -f gerar_catalogo_postgres.sql -o catalogo.json
--
-- Inclui tabelas comuns, tabelas particionadas (somando as partições) e
-- materialized views. Colunas sem estatística (ex.: tabela vazia) entram
-- com V(A,r) = nº de linhas, para não sumirem do catálogo.

\set QUIET on
\if :{?schema}
\else
  \set schema public
\endif

ANALYZE;

WITH rel AS (
  SELECT c.oid, c.relname, c.relkind,
         CASE WHEN c.relkind = 'p' THEN
                (SELECT COALESCE(SUM(GREATEST(p.reltuples, 0)), 0)
                 FROM pg_inherits i JOIN pg_class p ON p.oid = i.inhrelid
                 WHERE i.inhparent = c.oid)
              ELSE GREATEST(c.reltuples, 0)
         END AS n
  FROM pg_class c
  JOIN pg_namespace ns ON ns.oid = c.relnamespace
  WHERE ns.nspname = :'schema'
    AND c.relkind IN ('r', 'p', 'm')   -- tabela, particionada, materialized view
    AND NOT c.relispartition           -- partições entram pela tabela-mãe
),
col AS (
  SELECT r.relname, r.n, a.attnum, a.attname,
         CASE WHEN s.n_distinct IS NULL THEN r.n
              WHEN s.n_distinct >= 0    THEN s.n_distinct
              ELSE -s.n_distinct * r.n
         END AS v,
         s.avg_width
  FROM rel r
  JOIN pg_attribute a ON a.attrelid = r.oid AND a.attnum > 0 AND NOT a.attisdropped
  LEFT JOIN pg_stats s ON s.schemaname = :'schema'
                      AND s.tablename = r.relname
                      AND s.attname = a.attname
                      AND s.inherited = (r.relkind = 'p')
),
tab AS (
  SELECT relname,
         GREATEST(n, 1)::bigint AS linhas,
         json_object_agg(attname, GREATEST(1, ROUND(v))::bigint ORDER BY attnum) AS colunas
  FROM col
  GROUP BY relname, n
)
SELECT json_build_object(
  'bytes_por_atributo', (SELECT GREATEST(1, ROUND(AVG(avg_width)))::int FROM col),
  'tamanho_bloco',      current_setting('block_size')::int,
  'tabelas',            (SELECT json_object_agg(relname,
                                  json_build_object('linhas', linhas, 'colunas', colunas)
                                  ORDER BY relname)
                         FROM tab));
