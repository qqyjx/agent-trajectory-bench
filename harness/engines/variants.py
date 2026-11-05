"""Ablation variants (PREREG v1 section 4) as scheduled block variants.

A block key carries (engine, layout, variant). The base block (variant None) is the registered system without
the ablated feature, so "index off" and "LZ4 / zstd Parquet" are the base blocks of the same cells.

 X2 full-text index on  : sqlite/L2/fts       SQLite FTS5 (trigram tokenizer) over the observation texts
                          postgres/L2/trgm    GIN index with gin_trgm_ops (extension pg_trgm) on the observation texts
                          clickhouse/L2/skipidx   ngrambf_v1 data-skipping indexes on ifNull(text, '') and lower(ifNull(text, '')) (not allowed on Nullable)
 X3 compression         : parquet/L2/snappy, parquet/L2/none     Parquet files written with that codec
                          clickhouse/L2/zstd                     every column CODEC(ZSTD(1)); base = default LZ4
 X4 PostgreSQL jsonb GIN: postgres/L1/gin     GIN (jsonb_path_ops) on the `steps` column

Only Q11 and Q12 use the full-text indexes (`rewrite`); every other query runs unchanged. Parquet variants
read `<scale>/prep_<variant>/` (written by `python -m harness.engines.prep ... --compression`), which holds
the same rows as `<scale>/prep/`.
"""
from __future__ import annotations

ABLATIONS = [("sqlite", "L2", "fts"), ("postgres", "L2", "trgm"), ("clickhouse", "L2", "skipidx"),
             ("parquet", "L2", "snappy"), ("parquet", "L2", "none"), ("clickhouse", "L2", "zstd"),
             ("postgres", "L1", "gin")]

PREP_COMPRESSION = {"snappy": "SNAPPY", "none": "UNCOMPRESSED", "zstd": "ZSTD"}


def prep_subdir(engine: str, variant) -> str:
    """Directory (under <data-root>/<scale>/) with the prepared Parquet files this block reads."""
    if engine == "parquet" and variant in ("snappy", "none"):
        return "prep_" + variant
    return "prep"


def _lit(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def sqlite_fts(qid: str, sql: str, P: dict):
    if qid == "Q11":
        return ("SELECT r.source AS src, COUNT(*) AS n_obs FROM steps s JOIN runs r ON r.run_id = s.run_id "
                "WHERE s.rowid IN (SELECT rowid FROM steps_fts WHERE steps_fts MATCH '\"Traceback\"') "
                "AND s.kind = 'observation' AND instr(s.text, 'Traceback') > 0 GROUP BY r.source ORDER BY src")
    if qid == "Q12":
        return ("SELECT s.run_id AS run_id, COUNT(*) AS n_err FROM steps s "
                "WHERE s.rowid IN (SELECT rowid FROM steps_fts WHERE steps_fts MATCH '\"error\"') "
                "AND s.kind = 'observation' AND instr(lower(s.text), 'error') > 0 GROUP BY s.run_id "
                "ORDER BY n_err DESC, s.run_id LIMIT 20")
    return None


def postgres_trgm(qid: str, sql: str, P: dict):
    if qid == "Q11":
        return ("SELECT r.source AS src, COUNT(*) AS n_obs FROM steps s JOIN runs r ON r.run_id = s.run_id "
                "WHERE s.kind = 'observation' AND s.text LIKE '%Traceback%' GROUP BY r.source ORDER BY src")
    if qid == "Q12":
        return ("SELECT run_id, COUNT(*) AS n_err FROM steps WHERE kind = 'observation' AND text ILIKE '%error%' "
                "GROUP BY run_id ORDER BY n_err DESC, run_id LIMIT 20")
    return None


def clickhouse_skipidx(qid: str, sql: str, P: dict):
    if qid == "Q11":
        return ("SELECT r.source AS src, COUNT(*) AS n_obs FROM steps s JOIN runs r ON r.run_id = s.run_id "
                "WHERE s.kind = 'observation' AND ifNull(s.text, '') LIKE '%Traceback%' GROUP BY r.source ORDER BY src")
    if qid == "Q12":
        return ("SELECT run_id, COUNT(*) AS n_err FROM steps WHERE kind = 'observation' AND lower(ifNull(text, '')) LIKE '%error%' "
                "GROUP BY run_id ORDER BY n_err DESC, run_id LIMIT 20")
    return None


REWRITE = {("sqlite", "fts"): sqlite_fts, ("postgres", "trgm"): postgres_trgm, ("clickhouse", "skipidx"): clickhouse_skipidx}


def rewrite(engine: str, variant, qid: str, sql: str, P: dict) -> str:
    """The SQL to run for query `qid` on this engine variant: the rewrite that uses the index, else `sql`."""
    f = REWRITE.get((engine, variant))
    new = f(qid, sql, P) if f else None
    return sql if new is None else new
