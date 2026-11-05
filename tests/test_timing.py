import io
import json
import os
import shutil

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from harness.bench import timing
from harness.engines.prep import prepare
from harness.ingest.export import SCHEMA, run_to_row
from tests.test_engines import corpus


@pytest.fixture(scope="module")
def data_root(tmp_path_factory):
    root = tmp_path_factory.mktemp("tm")
    for src in ("nebius_sweagent", "swegym_openhands"):
        d = root / "unified" / src
        d.mkdir(parents=True)
        rows = [run_to_row(r) for r in corpus() if r["source"] == src]
        pq.write_table(pa.Table.from_pylist(rows, schema=SCHEMA), d / "part-0000.parquet")
    prepare(str(root / "unified"), str(root / "dev" / "prep"))
    ids = sorted(r["run_id"] for r in corpus())
    (root / "dev_split.json").write_text(json.dumps({"sources": {"all": {"dev": ids}}}))
    return root


def test_blocks_produce_jsonl_with_matching_digests(data_root, tmp_path):
    out = str(tmp_path / "t.jsonl")
    cores = ",".join(str(c) for c in sorted(os.sched_getaffinity(0))[:2])
    timing.main(["--data-root", str(data_root), "--scales", "dev", "--out", out, "--cores", cores, "--build",
                 "--dev-split", str(data_root / "dev_split.json"),
                 "--engines", "duckdb/L2,sqlite/L2,parquet/L2,jsonl_zstd/L1", "--queries", "Q01,Q03,Q05",
                 "--timed", "2", "--warm", "1", "--rounds", "2", "--load-limit", "1000"])
    rows = [json.loads(l) for l in open(out)]
    assert rows[0]["record"] == "env" and rows[0]["affinity"] == sorted(int(c) for c in cores.split(","))
    q = [r for r in rows if r["record"] == "query"]
    assert len(q) == 2 * 4 * 3 * 4  # rounds x runs x queries x engines
    assert {r["kind"] for r in q} == {"cold", "warmup", "timed"}
    assert all(r["status"] == "ok" and r["wall_ms"] > 0 and r["peak_rss_mb"] > 0 for r in q)
    # every engine returns the same answer
    for qid in ("Q01", "Q03", "Q05"):
        assert len({r["digest"] for r in q if r["query_id"] == qid}) == 1
    blocks = [r for r in rows if r["record"] == "block" and r["phase"] == "before"]
    assert len(blocks) == 8 and all("load1" in b and "other_tenant_cpu_pct" in b for b in blocks)
    assert all(r["engine_version"] for r in q)
    assert all(r["disk_read_mb"] is None or r["disk_read_mb"] >= 0 for r in q) and "disk_io_ms" in q[0]
    assert all(b["engine_settings"] for b in blocks if b["engine"] != "jsonl_zstd")
    assert rows[0]["engine_settings_configured"]["sqlite_cache_size_kib"] == 8 * 1024 * 1024
    assert all(b["busiest_other_processes"] is not None and "numa_before" in b and "mem_available_gb" in b for b in blocks)
    ro = timing.readout(out)
    assert len(ro) == 4 * 3 and all(x["n_timed"] == 4 for x in ro)  # 2 rounds x 2 timed runs


def test_non_dev_scale_is_refused_without_prereg(data_root, tmp_path, monkeypatch):
    monkeypatch.delenv("PREREG_MERGED", raising=False)
    with pytest.raises(SystemExit):
        timing.main(["--data-root", str(data_root), "--scales", "s001", "--out", str(tmp_path / "x.jsonl"), "--cores", "0"])


def test_dev_scale_with_a_run_outside_the_split_is_refused(data_root, tmp_path, monkeypatch):
    """A directory named dev that holds a non-development run must not be timed without PREREG_MERGED."""
    monkeypatch.delenv("PREREG_MERGED", raising=False)
    short = tmp_path / "short.json"
    short.write_text(json.dumps({"sources": {"all": {"dev": ["nebius_sweagent:000"]}}}))
    with pytest.raises(SystemExit, match="not development runs"):
        timing.main(["--data-root", str(data_root), "--scales", "dev", "--out", str(tmp_path / "y.jsonl"), "--cores", "0",
                     "--dev-split", str(short)])


def test_timeout_is_recorded_once(data_root, tmp_path):
    from harness.engines.duck import DuckEngine
    from harness.engines.sqlite_e import SqliteEngine
    prep = str(data_root / "dev" / "prep")
    heavy = {"duckdb": "SELECT count(*) FROM range(100000000000)",
             "sqlite": "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c WHERE x < 100000000000) SELECT count(*) FROM c"}
    for E in (DuckEngine, SqliteEngine):
        eng = E("L2", str(tmp_path / ("w_" + E.name)))
        eng.timed_load(prep)
        eng.close()
        eng = E("L2", str(tmp_path / ("w_" + E.name)))
        eng.open()
        out = io.StringIO()
        qdef = ("QX", "A", "heavy", lambda d, P, h=heavy[E.name]: h, None)
        timing.run_block(eng, E, "L2", "dev", "", prep, {}, [qdef], out, {"engine": E.name, "layout": "L2", "scale": "dev"}, timeout=1.0)
        recs = [json.loads(l) for l in out.getvalue().splitlines()]
        assert len(recs) == 1 and recs[0]["status"] == "timeout" and 900 < recs[0]["wall_ms"] < 5000, recs
        # the engine still works after the interrupt
        assert eng.query("SELECT 1")[0][0] == 1
        eng.close()


def test_hostguard_checkpoint_blocks_and_releases(tmp_path, monkeypatch):
    from harness import hostguard
    monkeypatch.setenv("HOSTGUARD_ROOT", str(tmp_path))
    monkeypatch.setenv("HOSTGUARD_MIN_FREE_GB", "0")
    monkeypatch.setenv("HOSTGUARD_MAX_DIR_GB", "0.0000001")
    (tmp_path / "f.bin").write_bytes(b"x" * 4096)
    monkeypatch.setattr(hostguard.time, "sleep", lambda s: (_ for _ in ()).throw(RuntimeError("would wait")))
    with pytest.raises(RuntimeError, match="would wait"):
        hostguard.checkpoint(poll=0.01)
    monkeypatch.setenv("HOSTGUARD_MAX_DIR_GB", "10")
    hostguard.reset_cache()
    hostguard.checkpoint()  # passes


def test_digest_ignores_integral_float_typing():
    assert timing.digest([(1, 2.0, "x")]) == timing.digest([(1.0, 2, "x")])
    assert timing.digest([(1, 2.5)]) != timing.digest([(1, 2.6)])


def test_a_failing_block_is_recorded_and_the_schedule_continues(data_root, tmp_path, monkeypatch):
    """F9: an engine that cannot be opened is closed, recorded, and the next block still runs."""
    closed = []
    real = timing.engine_class

    def patched(name):
        E = real(name)
        if name != "duckdb":
            return E

        class Broken(E):
            def open(self):
                super().open()
                raise RuntimeError("boom")

            def close(self):
                closed.append(self.name)
                super().close()

        return Broken

    monkeypatch.setattr(timing, "engine_class", patched)
    out = str(tmp_path / "f.jsonl")
    cores = ",".join(str(c) for c in sorted(os.sched_getaffinity(0))[:2])
    timing.main(["--data-root", str(data_root), "--scales", "dev", "--out", out, "--cores", cores, "--build",
                 "--dev-split", str(data_root / "dev_split.json"), "--engines", "duckdb/L2,sqlite/L2", "--queries", "Q01",
                 "--timed", "1", "--warm", "0", "--load-limit", "1000"])
    rows = [json.loads(l) for l in open(out)]
    after = {r["engine"]: r for r in rows if r["record"] == "block" and r["phase"] == "after"}
    assert after["duckdb"]["status"].startswith("error: RuntimeError: boom")
    assert after["sqlite"]["status"] == "done"
    assert closed == ["duckdb"]
    assert [r["engine"] for r in rows if r["record"] == "query"] == ["sqlite"] * 2


def test_the_premerge_gate_looks_at_the_scales_of_the_plan(data_root, tmp_path, monkeypatch):
    """R2-2: a plan file with an s100 block must not run without PREREG_MERGED, whatever --scales says."""
    monkeypatch.delenv("PREREG_MERGED", raising=False)
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"schema": 1, "blocks": [{"engine": "duckdb", "layout": "L2", "scale": "dev"},
                                                       {"engine": "duckdb", "layout": "L2", "scale": "s100"}]}))
    out = tmp_path / "g.jsonl"
    cores = ",".join(str(c) for c in sorted(os.sched_getaffinity(0))[:2])
    with pytest.raises(SystemExit, match="plan scales: \\['dev', 's100'\\]"):
        timing.main(["--data-root", str(data_root), "--plan", str(plan), "--out", str(out), "--cores", cores, "--scales", "dev",
                     "--dev-split", str(data_root / "dev_split.json")])
    assert not out.exists()
    # a plan with dev blocks only goes through the dev check and runs
    plan.write_text(json.dumps({"schema": 1, "blocks": [{"engine": "sqlite", "layout": "L2", "scale": "dev"}]}))
    timing.main(["--data-root", str(data_root), "--plan", str(plan), "--out", str(out), "--cores", cores, "--build", "--queries", "Q01",
                 "--timed", "1", "--warm", "0", "--load-limit", "1000", "--dev-split", str(data_root / "dev_split.json")])
    assert any(json.loads(l).get("status") == "done" for l in open(out))


def test_the_resume_signature_ignores_the_head_commit_but_not_the_harness_tree():
    base = {"git": {"commit": "a" * 40, "harness_tree": "t" * 40}, "warm": 1, "a0": {"code_id": "c", "k": {"duckdb": 4}}}
    doc_only = {**base, "git": {"commit": "b" * 40, "harness_tree": "t" * 40}}
    code = {**base, "git": {"commit": "c" * 40, "harness_tree": "u" * 40}}
    k_changed = {**base, "a0": {"code_id": "c", "k": {"duckdb": 3}}}
    assert timing.env_signature(base) == timing.env_signature(doc_only)
    assert timing.env_signature(base) != timing.env_signature(code)
    assert timing.env_signature(base) != timing.env_signature(k_changed)
