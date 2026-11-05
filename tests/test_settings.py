"""PREREG engine settings are in force in each engine (read back from the running engine)."""
import os

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from harness.engines import settings
from harness.engines.prep import prepare
from harness.ingest.export import SCHEMA, run_to_row
from tests.test_engines import corpus

GIB = 2 ** 30


@pytest.fixture(autouse=True)
def prereg_env(monkeypatch):
    for k in ("ENGINE_MEM", "CH_MAX_MEMORY", "PG_SHARED_BUFFERS", "PG_EFFECTIVE_CACHE_SIZE", "PG_WORK_MEM", "SQLITE_CACHE_KIB"):
        monkeypatch.delenv(k, raising=False)


@pytest.fixture(scope="module")
def prep(tmp_path_factory):
    root = tmp_path_factory.mktemp("st")
    d = root / "unified" / "nebius_sweagent"
    d.mkdir(parents=True)
    pq.write_table(pa.Table.from_pylist([run_to_row(r) for r in corpus()], schema=SCHEMA), d / "part-0000.parquet")
    prepare(str(root / "unified"), str(root / "prep"))
    return root


def test_constants_match_the_prereg_text():
    p = settings.PREREG
    assert p["duckdb_memory_limit"] == "32GB" and p["clickhouse_max_server_memory_usage_query"] == 32 * GIB
    assert p["clickhouse_max_server_memory_usage_load"] == 40 * GIB
    assert (p["postgres_shared_buffers"], p["postgres_effective_cache_size"], p["postgres_work_mem"]) == ("8GB", "24GB", "256MB")
    assert p["sqlite_cache_size_kib"] == 8 * 1024 * 1024  # 8 GiB
    settings.check_registered()


def test_an_override_is_detected(monkeypatch):
    """A check that can fail: any development override makes check_registered stop."""
    monkeypatch.setenv("PG_WORK_MEM", "64MB")
    with pytest.raises(SystemExit, match="differ from PREREG"):
        settings.check_registered()


def test_sqlite_cache(prep):
    from harness.engines.sqlite_e import SqliteEngine
    e = SqliteEngine("L2", str(prep / "w_s"))
    e.timed_load(str(prep / "prep"))
    assert e.settings()["cache_size_pages_or_neg_kib"] == -8 * 1024 * 1024
    e.close()
    e = SqliteEngine("L2", str(prep / "w_s"))
    e.open()
    assert e.settings()["cache_size_pages_or_neg_kib"] == -8 * 1024 * 1024
    e.close()


def test_duckdb_memory(prep):
    from harness.engines.duck import DuckEngine
    e = DuckEngine("L2", str(prep / "w_d"))
    e.timed_load(str(prep / "prep"))
    lim = e.settings()["memory_limit"]
    assert lim.endswith("GiB") and 29.5 < float(lim.split()[0]) < 30.0  # 32 GB = 29.8 GiB
    assert e.settings()["threads"] == len(os.sched_getaffinity(0))
    e.close()


def test_postgres_settings_survive_a_restart(prep):
    pytest.importorskip("pgserver")
    from harness.engines.pg_e import PgEngine
    want = {"shared_buffers": "8GB", "effective_cache_size": "24GB", "work_mem": "256MB"}
    e = PgEngine("L2", str(prep / "w_p"))
    e.timed_load(str(prep / "prep"))
    got = e.settings()
    assert {k: got[k] for k in want} == want
    e.close()
    e = PgEngine("L2", str(prep / "w_p"))
    e.open()
    got = e.settings()
    assert {k: got[k] for k in want} == want
    e.close()


def test_clickhouse_memory_load_then_query(prep):
    from harness.engines import ch_e
    if not os.path.exists(ch_e.CH_BIN):
        pytest.skip("ClickHouse binary not installed")
    import psutil
    if psutil.virtual_memory().total < 64 * GIB:
        pytest.skip("ClickHouse clamps max_server_memory_usage to 0.9 x RAM on a small machine")
    e = ch_e.ClickHouseEngine("L2", str(prep / "w_c"))
    e.timed_load(str(prep / "prep"))
    assert e.settings()["max_server_memory_usage"] == 40 * GIB
    e.close()
    e = ch_e.ClickHouseEngine("L2", str(prep / "w_c"))
    e.open()
    s = e.settings()
    assert s["max_server_memory_usage"] == 32 * GIB and s["max_threads"] == len(os.sched_getaffinity(0))
    e.close()


def test_check_live_compares_the_live_settings_with_prereg(prep):
    n = len(os.sched_getaffinity(0))
    ok = {"duckdb": {"memory_limit": "29.8 GiB", "threads": n}, "sqlite": {"cache_size_pages_or_neg_kib": -8 * 1024 * 1024},
          "postgres": {"shared_buffers": "8GB", "effective_cache_size": "24GB", "work_mem": "256MB"},
          "clickhouse": {"max_server_memory_usage": 32 * GIB, "max_threads": n}, "jsonl_zstd": {}}
    for engine, live in ok.items():
        assert settings.check_live(engine, live) == [], engine
    assert settings.check_live("parquet", ok["duckdb"]) == []
    bad = {"duckdb": {"memory_limit": "5.0 GiB", "threads": n}, "sqlite": {"cache_size_pages_or_neg_kib": -2000},
           "postgres": {"shared_buffers": "128MB", "effective_cache_size": "24GB", "work_mem": "256MB"},
           "clickhouse": {"max_server_memory_usage": 40 * GIB, "max_threads": n}}
    for engine, live in bad.items():
        assert len(settings.check_live(engine, live)) == 1, engine
    assert settings.check_live("duckdb", {"memory_limit": "29.8 GiB", "threads": n + 1})
    # a real engine opened with a development override is caught
    from harness.engines.duck import DuckEngine
    os.environ["ENGINE_MEM"] = "2GB"
    try:
        e = DuckEngine("L2", str(prep / "w_live"))
        e.timed_load(str(prep / "prep"))
        assert settings.check_live("duckdb", e.settings())
        e.close()
    finally:
        del os.environ["ENGINE_MEM"]
