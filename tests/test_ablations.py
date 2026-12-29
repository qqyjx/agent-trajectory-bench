"""F12: the ablation variants X2 (full-text index), X3 (compression), X4 (jsonb GIN) give the reference results."""
import os

import pytest

from harness.bench.timing import run_query
from harness.engines import variants
from harness.engines.prep import prepare
from harness.queries.defs import QUERIES, norm_rows
from tests.test_engines import prepared  # noqa: F401  (fixture)


def check_all(E, layout, variant, prepared, root_prep=None, wd="w"):  # noqa: F811
    root, P, ref = prepared
    eng = E(layout, str(root / wd), variant)
    prep = str(root_prep or root / "prep")
    eng.prep_dir = prep
    eng.timed_load(prep)
    assert eng.exists() or not eng.persists  # Parquet blocks have no engine files
    for qdef in QUERIES:
        got = norm_rows(run_query(eng, qdef, P, 0))
        assert got == ref[qdef[0]], (E.name, variant, qdef[0], got[:3], ref[qdef[0]][:3])
    return eng


def test_sqlite_fts5_gives_reference_results_and_uses_the_index(prepared):  # noqa: F811
    from harness.engines.sqlite_e import SqliteEngine
    root, P, ref = prepared
    eng = check_all(SqliteEngine, "L2", "fts", prepared, wd="w_fts")
    assert ref["Q11"] and ref["Q12"], "the corpus must have Traceback and error observations"
    sql = variants.rewrite("sqlite", "fts", "Q11", "", P)
    plan = " ".join(str(r) for r in eng.con.execute("EXPLAIN QUERY PLAN " + sql).fetchall())
    assert "steps_fts" in plan and "VIRTUAL TABLE INDEX" in plan
    # the base block (index off) has no FTS table and runs the original SQL
    base = SqliteEngine("L2", str(root / "w_fts_base"))
    base.timed_load(str(root / "prep"))
    assert not base.con.execute("SELECT name FROM sqlite_master WHERE name = 'steps_fts'").fetchall()
    assert variants.rewrite("sqlite", None, "Q11", "SELECT 1", P) == "SELECT 1"
    assert variants.rewrite("sqlite", "fts", "Q05", "SELECT 5", P) == "SELECT 5"  # only Q11, Q12 change
    eng.close()
    base.close()


def test_fts_rewrites_equal_the_original_on_awkward_texts(tmp_path):
    """Case and punctuation: the trigram index narrows, the exact predicate decides."""
    import sqlite3
    c = sqlite3.connect(str(tmp_path / "t.db"))
    c.execute("CREATE TABLE steps (run_id TEXT, step_idx INTEGER, kind TEXT, text TEXT, PRIMARY KEY (run_id, step_idx))")
    c.execute("CREATE TABLE runs (run_id TEXT, source TEXT)")
    texts = ["Traceback (most recent call last)", "traceback lower", "no match", "Error: x", "an ERROR", "eRRor", "err or", "ünï error",
             None, "Tracebac", "xTracebackx", "100% error_rate", "O'Brien error"]
    for i, t in enumerate(texts):
        c.execute("INSERT INTO runs VALUES (?, 's')", ("r%d" % i,))
        c.execute("INSERT INTO steps VALUES (?, 0, 'observation', ?)", ("r%d" % i, t))
    c.execute("CREATE VIEW steps_text AS SELECT * FROM steps")
    c.execute("CREATE VIRTUAL TABLE steps_fts USING fts5(text, content='steps', content_rowid='rowid', tokenize='trigram')")
    c.execute("INSERT INTO steps_fts(rowid, text) SELECT rowid, text FROM steps WHERE kind = 'observation' AND text IS NOT NULL")
    from harness.engines.base import SQLITE
    from harness.queries import defs
    for qid, fn in (("Q11", defs.q11), ("Q12", defs.q12)):
        orig = c.execute(fn(SQLITE, {})).fetchall()
        new = c.execute(variants.rewrite("sqlite", "fts", qid, "", {})).fetchall()
        assert new == orig and orig, qid


@pytest.mark.parametrize("compression", ["snappy", "none"])
def test_parquet_compression_variants_hold_the_same_rows(prepared, tmp_path, compression):  # noqa: F811
    from harness.engines.duck import ParquetEngine
    import pyarrow.parquet as pq
    root, P, ref = prepared
    out = str(tmp_path / ("prep_" + compression))
    prepare(str(root / "unified"), out, compression=compression)
    for f in ("runs", "steps_l2", "steps_l3", "blobs", "nested"):
        a, b = pq.ParquetFile(str(root / "prep" / (f + ".parquet"))), pq.ParquetFile(os.path.join(out, f + ".parquet"))
        assert a.metadata.num_rows == b.metadata.num_rows
        want = {"snappy": "SNAPPY", "none": "UNCOMPRESSED"}[compression]
        assert b.metadata.row_group(0).column(0).compression == want
        assert a.metadata.row_group(0).column(0).compression == "ZSTD"
    assert variants.prep_subdir("parquet", compression) == "prep_" + compression
    check_all(ParquetEngine, "L2", compression, prepared, root_prep=out, wd="w_pq_" + compression)


def test_postgres_jsonb_gin_variant(prepared):  # noqa: F811
    pytest.importorskip("pgserver")
    from harness.engines.pg_e import PgEngine
    eng = check_all(PgEngine, "L1", "gin", prepared, wd="w_gin")
    idx = eng.query("SELECT indexname FROM pg_indexes WHERE tablename = 'runs_nested'")
    assert ("runs_nested_steps_gin",) in idx
    eng.close()
    base = PgEngine("L1", str(prepared[0] / "w_gin_base"))
    base.timed_load(str(prepared[0] / "prep"))
    assert ("runs_nested_steps_gin",) not in base.query("SELECT indexname FROM pg_indexes WHERE tablename = 'runs_nested'")
    base.close()


def test_postgres_trigram_variant(prepared):  # noqa: F811
    pytest.importorskip("pgserver")
    from harness.engines.pg_e import PgEngine
    import pgserver
    ctl = os.path.join(os.path.dirname(pgserver.__file__), "pginstall", "share", "postgresql", "extension", "pg_trgm.control")
    if not os.path.exists(ctl):
        eng = PgEngine("L2", str(prepared[0] / "w_trgm_missing"), "trgm")
        with pytest.raises(RuntimeError, match="pg_trgm"):
            eng.timed_load(str(prepared[0] / "prep"))
        eng.close()
        pytest.skip("the pgserver 0.1.4 bundle has no pg_trgm extension: the code path refuses with a clear error; "
                    "it cannot be run here (registration question, see the report)")
    eng = check_all(PgEngine, "L2", "trgm", prepared, wd="w_trgm")
    # On these 331 steps the planner prefers a sequential scan or a scan of the primary key, so both are off. The index
    # is partial (observations only) and can also be read whole, without a condition on the text. The index condition
    # shows that the rewritten predicate uses the trigrams.
    eng.con.cursor().execute("SET enable_seqscan = off")
    eng.con.cursor().execute("SET enable_indexscan = off")
    cur = eng.con.cursor()
    cur.execute("EXPLAIN " + variants.rewrite("postgres", "trgm", "Q11", "", prepared[1]))
    plan = " ".join(r[0] for r in cur.fetchall())
    assert "steps_text_trgm" in plan and "Index Cond: (text ~~ '%Traceback%'::text)" in plan
    eng.close()


def test_clickhouse_variants(prepared):  # noqa: F811
    from harness.engines import ch_e
    if not os.path.exists(ch_e.CH_BIN):
        pytest.skip("ClickHouse binary not installed")
    root, P, ref = prepared
    eng = check_all(ch_e.ClickHouseEngine, "L2", "skipidx", prepared, wd="w_ch_skip")
    idx = eng.cl.query("SELECT name, type FROM system.data_skipping_indices WHERE table = 'steps'").result_rows
    assert {n for n, _ in idx} == {"idx_text", "idx_lower"} and all(t == "ngrambf_v1" for _, t in idx)
    for qid in ("Q11", "Q12"):
        plan = "\n".join(r[0] for r in eng.cl.query("EXPLAIN indexes = 1 " + variants.rewrite("clickhouse", "skipidx", qid, "", P)).result_rows)
        assert "Skip" in plan and "idx_" in plan, plan
    eng.close()
    eng = check_all(ch_e.ClickHouseEngine, "L2", "zstd", prepared, wd="w_ch_zstd")
    codecs = {r[0] for r in eng.cl.query("SELECT compression_codec FROM system.columns WHERE table = 'steps'").result_rows}
    assert codecs == {"CODEC(ZSTD(1))"}
    eng.close()
    base = ch_e.ClickHouseEngine("L2", str(root / "w_ch_lz4"))
    base.timed_load(str(root / "prep"))
    assert {r[0] for r in base.cl.query("SELECT compression_codec FROM system.columns WHERE table = 'steps'").result_rows} == {""}
    base.close()


def test_variant_blocks_are_scheduled_by_the_timing_driver(prepared, tmp_path, monkeypatch):  # noqa: F811
    import json
    import shutil

    from harness.bench import timing
    from tests.test_engines import corpus
    root, P, ref = prepared
    dr = tmp_path / "dr"
    shutil.copytree(root / "prep", dr / "dev" / "prep")
    prepare(str(root / "unified"), str(dr / "dev" / "prep_snappy"), compression="snappy")
    split = tmp_path / "split.json"
    split.write_text(json.dumps({"sources": {"all": {"dev": sorted(r["run_id"] for r in corpus())}}}))
    cores = ",".join(str(c) for c in sorted(os.sched_getaffinity(0))[:2])
    out = tmp_path / "v.jsonl"
    monkeypatch.delenv("HOSTGUARD_EVENTS", raising=False)
    timing.main(["--data-root", str(dr), "--scales", "dev", "--out", str(out), "--cores", cores, "--build", "--dev-split", str(split),
                 "--engines", "sqlite/L2,sqlite/L2/fts,parquet/L2,parquet/L2/snappy", "--queries", "Q01,Q11,Q12", "--timed", "1",
                 "--warm", "0", "--load-limit", "1000", "--unload"])
    rows = [json.loads(l) for l in open(out)]
    after = [(r["engine"], r["variant"], r["status"]) for r in rows if r["record"] == "block" and r["phase"] == "after"]
    assert sorted(after, key=str) == sorted([("sqlite", None, "done"), ("sqlite", "fts", "done"), ("parquet", None, "done"),
                                             ("parquet", "snappy", "done")], key=str)
    q = [r for r in rows if r["record"] == "query"]
    for qid in ("Q11", "Q12"):
        assert len({r["digest"] for r in q if r["query_id"] == qid}) == 1  # index on/off and compression change no answer
    assert all(r["variant"] in (None, "fts", "snappy") for r in q)
