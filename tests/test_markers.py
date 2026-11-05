"""F1: exists() is true only for a complete load, proven by a marker whose counts equal the prep manifest."""
import json
import os
import shutil

import pytest

from harness.engines import marker
from tests.test_engines import prepared  # noqa: F401  (fixture)


def _engines():
    from harness.engines import ch_e
    from harness.engines.duck import DuckEngine
    from harness.engines.jsonl_e import JsonlZstdEngine
    from harness.engines.sqlite_e import SqliteEngine
    out = [("duckdb", DuckEngine, "L2"), ("sqlite", SqliteEngine, "L2"), ("jsonl", JsonlZstdEngine, "L1")]
    try:
        import pgserver  # noqa: F401
        from harness.engines.pg_e import PgEngine
        out.append(("postgres", PgEngine, "L2"))
    except ImportError:
        pass
    if os.path.exists(ch_e.CH_BIN):
        out.append(("clickhouse", ch_e.ClickHouseEngine, "L2"))
    return out


def _interrupt(monkeypatch, name):
    """Make the load of engine `name` fail after it has created its files."""
    n = {"c": 0}

    def boom_after_first(orig):
        def f(*a, **k):
            n["c"] += 1
            if n["c"] >= 2:
                raise KeyboardInterrupt("interrupted load")
            return orig(*a, **k)
        return f

    if name == "duckdb":
        from harness.engines.duck import DuckEngine
        monkeypatch.setattr(DuckEngine, "_mk", boom_after_first(DuckEngine._mk))
    elif name == "sqlite":
        from harness.engines import sqlite_e
        monkeypatch.setattr(sqlite_e, "_batches", lambda path, size=20000: (_ for _ in ()).throw(KeyboardInterrupt("interrupted load")))
    elif name == "jsonl":
        from harness.engines import jsonl_e
        monkeypatch.setattr(jsonl_e, "dumps", lambda r: (_ for _ in ()).throw(KeyboardInterrupt("interrupted load")))
    elif name == "postgres":
        from harness.engines.pg_e import PgEngine
        monkeypatch.setattr(PgEngine, "_copy", boom_after_first(PgEngine._copy))
    elif name == "clickhouse":
        from harness.engines.ch_e import ClickHouseEngine
        monkeypatch.setattr(ClickHouseEngine, "_insert_parquet", boom_after_first(ClickHouseEngine._insert_parquet))


@pytest.mark.parametrize("name", [e[0] for e in _engines()])
def test_an_interrupted_load_does_not_exist(prepared, tmp_path, monkeypatch, name):  # noqa: F811
    root, P, ref = prepared
    _, E, layout = next(e for e in _engines() if e[0] == name)
    prep = str(root / "prep")
    wd = str(tmp_path / "w")
    eng = E(layout, wd)
    eng.prep_dir = prep
    with monkeypatch.context() as m:
        _interrupt(m, name)
        with pytest.raises(BaseException, match="interrupted load"):
            eng.timed_load(prep)
    try:
        eng.close()
    except Exception:
        pass
    assert eng._data_present(), "the interrupted load left files behind (the situation of the finding)"
    assert not eng.exists()
    assert "no completion marker" in eng.exists_reason


@pytest.mark.parametrize("name", [e[0] for e in _engines()])
def test_a_complete_load_exists_until_the_marker_or_the_prep_changes(prepared, tmp_path, name):  # noqa: F811
    root, P, ref = prepared
    _, E, layout = next(e for e in _engines() if e[0] == name)
    prep = str(root / "prep")
    wd = str(tmp_path / "w")
    eng = E(layout, wd)
    eng.prep_dir = prep
    eng.timed_load(prep)
    eng.close()
    eng = E(layout, wd)
    eng.prep_dir = prep
    assert eng.exists() and eng.loaded_info()["counts"] == eng.expected_counts(prep)
    # the marker names the counts; tamper with them
    m = json.load(open(eng.marker_file()))
    m["counts"] = {k: v - 1 for k, v in m["counts"].items()}
    json.dump(m, open(eng.marker_file(), "w"))
    assert not eng.exists() and "differ" in eng.exists_reason
    # another prep directory (different manifest) invalidates a correct marker
    m["counts"] = m["expected_counts"]
    json.dump(m, open(eng.marker_file(), "w"))
    assert eng.exists()
    other = tmp_path / "other_prep"
    shutil.copytree(prep, other)
    import pyarrow.parquet as pq
    t = pq.read_table(other / "runs.parquet")
    pq.write_table(t.slice(0, t.num_rows - 1), other / "runs.parquet")
    assert not eng.exists(str(other))
    # a development override of a PREREG setting at load time invalidates the marker
    m["settings"] = dict(m["settings"], postgres_work_mem="64MB")
    json.dump(m, open(eng.marker_file(), "w"))
    assert not eng.exists() and "settings" in eng.exists_reason


def test_verify_loaded_detects_a_changed_table(prepared, tmp_path):  # noqa: F811
    root, P, ref = prepared
    from harness.engines.sqlite_e import SqliteEngine
    prep = str(root / "prep")
    eng = SqliteEngine("L2", str(tmp_path / "w"))
    eng.timed_load(prep)
    assert eng.verify_loaded(prep) == eng.expected_counts(prep)
    eng.con.execute("DELETE FROM steps WHERE rowid IN (SELECT rowid FROM steps LIMIT 3)")
    eng.con.commit()
    with pytest.raises(marker.LoadError):
        eng.verify_loaded(prep)
    eng.close()


def test_timing_refuses_or_rebuilds_a_partial_load(prepared, tmp_path, monkeypatch):  # noqa: F811
    """A block over a partial directory is skipped without --build and rebuilt, with full row counts, with it."""
    from harness.bench import timing
    from harness.engines import sqlite_e
    root, P, ref = prepared
    data_root = tmp_path / "dr"
    shutil.copytree(root / "prep", data_root / "dev" / "prep")
    ids = sorted(r["run_id"] for r in __import__("tests.test_engines", fromlist=["corpus"]).corpus())
    split = tmp_path / "split.json"
    split.write_text(json.dumps({"sources": {"all": {"dev": ids}}}))
    wd = data_root / "dev" / "engines" / "sqlite_L2"
    eng = sqlite_e.SqliteEngine("L2", str(wd))
    with monkeypatch.context() as m:
        m.setattr(sqlite_e, "_batches", lambda path, size=20000: (_ for _ in ()).throw(KeyboardInterrupt("interrupted load")))
        with pytest.raises(KeyboardInterrupt):
            eng.timed_load(str(data_root / "dev" / "prep"))
    cores = ",".join(str(c) for c in sorted(os.sched_getaffinity(0))[:2])
    base = ["--data-root", str(data_root), "--scales", "dev", "--cores", cores, "--dev-split", str(split), "--engines", "sqlite/L2",
            "--queries", "Q01,Q05", "--timed", "1", "--warm", "0", "--load-limit", "1000"]
    out1 = str(tmp_path / "a.jsonl")
    timing.main(base + ["--out", out1])
    rows = [json.loads(l) for l in open(out1)]
    blk = [r for r in rows if r["record"] == "block" and r["phase"] == "after"]
    assert len(blk) == 1 and blk[0]["status"].startswith("skipped: partial or invalid load") and not [r for r in rows if r["record"] == "query"]
    out2 = str(tmp_path / "b.jsonl")
    timing.main(base + ["--out", out2, "--build"])
    rows = [json.loads(l) for l in open(out2)]
    before = [r for r in rows if r["record"] == "block" and r["phase"] == "before"][0]
    assert before["verified_counts"] == before["load_marker"]["counts"] and before["rebuilt_because"]
    q = [r for r in rows if r["record"] == "query"]
    assert len(q) == 4 and all(r["status"] == "ok" for r in q)
    assert {r["digest"] for r in q if r["query_id"] == "Q05"} == {timing.digest(timing.norm_rows(ref["Q05"]))}
