"""Tests of check T1 (scripts/t1_*.py). No database server and no registered data: engines run on a synthetic corpus."""
import copy
import importlib.util
import json
import os
import subprocess
import sys
import types

import pytest

from tests.test_timing import data_root  # noqa: F401  (fixture)

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PRED = os.path.join(ROOT, "results", "v1", "predictions.json")
sys.path.insert(0, os.path.join(ROOT, "scripts"))


def _load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, "scripts", name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


import t1_units  # noqa: E402
t1_timing = _load("t1_timing")
t1_readout = _load("t1_readout")
t1_preflight = _load("t1_preflight")

UNITS = t1_units.load_units(PRED)


# ---- units --------------------------------------------------------------------------------------------------
def test_units_come_from_predictions():
    assert len(UNITS) == 11 and [u["prediction"] for u in UNITS].count("P1") == 8
    assert t1_units.blocks(UNITS) == [
        ("duckdb", "L2", ["Q05", "Q06", "Q08", "Q09", "Q10", "Q13", "Q14", "Q17", "Q18"]), ("clickhouse", "L2", ["Q07", "Q19"])]
    p = json.load(open(PRED))["predictions"]["P1"]["units"][0]
    assert UNITS[0]["num_ms"] == p["num"]["ms"] and UNITS[0]["den_cell"] == p["den"]["cell"]


def test_tampered_predictions_are_refused(tmp_path):
    d = json.load(open(PRED))
    d["predictions"]["P1"]["units"][0]["den"]["cell"] = "duckdb/L2/s010/Q05"
    p = tmp_path / "p.json"
    p.write_text(json.dumps(d))
    with pytest.raises(ValueError, match="not a s100 cell"):
        t1_units.load_units(str(p))


def test_deadline_is_the_registered_instant():
    import datetime
    assert t1_units.DEADLINE_EPOCH == datetime.datetime(2026, 11, 7, 20, 0, tzinfo=datetime.timezone.utc).timestamp()


# ---- the thread setting reaches both engines ------------------------------------------------------------------
def test_duckdb_threads_follow_the_setting(data_root, tmp_path, monkeypatch):
    from harness.engines import settings
    from harness.engines.duck import ParquetEngine
    for k in (3, 1):
        monkeypatch.setenv("ENGINE_THREADS", str(k))
        eng = ParquetEngine("L2", str(tmp_path / ("w%d" % k)))
        eng.load(str(data_root / "dev" / "prep"))
        try:
            assert eng.settings()["threads"] == k
            assert settings.check_live("parquet", eng.settings()) == []
        finally:
            eng.close()
    monkeypatch.setenv("ENGINE_THREADS", "16")  # a live value of 1 against a configured 16 is a problem
    assert settings.check_live("parquet", {"memory_limit": "29.8 GiB", "threads": 1})


def test_clickhouse_threads_reach_config_and_queries(tmp_path, monkeypatch):
    from harness.engines import ch_e
    monkeypatch.setenv("ENGINE_THREADS", "3")
    started = {}

    class FakeProc:
        pid = 1

        def poll(self):
            return None

    monkeypatch.setattr(ch_e, "port_answers", lambda *a, **k: False)
    monkeypatch.setattr(ch_e.subprocess, "Popen", lambda *a, **k: started.setdefault("proc", FakeProc()))

    class Client:
        def __init__(self, eng):
            self.eng, self.settings = eng, []

        def command(self, sql):
            return self.eng.token

        def query(self, sql, settings=None):
            self.settings.append(settings)
            return types.SimpleNamespace(result_rows=[(1,)])

    eng = ch_e.ClickHouseEngine("L2", str(tmp_path))
    monkeypatch.setattr(ch_e.clickhouse_connect, "get_client", lambda **k: Client(eng))
    eng._start()
    cfg = open(os.path.join(eng.dir, "config.xml")).read()
    assert "<max_threads>3</max_threads>" in cfg and eng.threads == 3
    eng.query("SELECT 1")
    assert eng.cl.settings[-1]["max_threads"] == 3
    eng.proc = None


# ---- wrappers: guard, stop rule, query filter, threads field -----------------------------------------------------
class Clock:
    def __init__(self, t):
        self.t = t

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


def fake_timing():
    calls = []
    t = types.SimpleNamespace(run_block=lambda *a, **k: calls.append(("run_block", a[7])), execute_block=lambda ctl, key, att: (calls.append(("execute_block", key)) or ("done", {})),
                              wait_for_load=lambda *a, **k: (0, True))
    return t, calls


class Out:
    def __init__(self):
        self.lines = []

    def write(self, s):
        self.lines.append(json.loads(s))

    def flush(self):
        pass


KEY = types.SimpleNamespace(engine="duckdb", layout="L2", variant=None, scale="s100", round=1)


def patches(tmp_path, clock, pre, deadline=1000.0, **kw):
    t, calls = fake_timing()
    p = t1_timing.Patches(t, 3, UNITS, str(tmp_path / "timing_t1_k3.jsonl"), deadline=deadline, precheck_fn=lambda ctl: pre(clock), sleep=clock.sleep,
                          now=clock.now, **kw)
    p._saved = {"run_block": t.run_block, "execute_block": t.execute_block}
    return p, t, calls


def rec(ok, t=0.0, cpu=1.0):
    return {"record": "t1_precheck", "seconds": 10.0, "foreign_cpu_cores_node0": cpu, "foreign_cpu_cores_claimed": 0.1, "disk_mbps": 1.0,
            "mem_available_gb": 70.0, "ok": ok, "why": [] if ok else ["foreign CPU on node 0 6.00 cores > 4.00"], "ts": t}


def test_precheck_passes_then_block_runs(tmp_path, capsys):
    c = Clock(0.0)
    p, t, calls = patches(tmp_path, c, lambda c: rec(True, c.t))
    ctl = types.SimpleNamespace(out=Out())
    assert p._execute_block(ctl, KEY, 1) == ("done", {})
    assert [x[0] for x in calls] == ["execute_block"]
    assert ctl.out.lines[0]["record"] == "t1_precheck" and ctl.out.lines[0]["engine"] == "duckdb"
    assert "T1 precheck" in capsys.readouterr().out


def test_no_block_starts_after_the_deadline(tmp_path):
    c = Clock(1000.0)
    p, t, calls = patches(tmp_path, c, lambda c: rec(True, c.t))
    ctl = types.SimpleNamespace(out=Out())
    assert p._execute_block(ctl, KEY, 1) == ("skipped", None)
    assert calls == [] and ctl.out.lines[0]["record"] == "t1_stop"
    assert p._wait_for_load(0.0) == (0, False)  # load average is above 0: the wait ends at the deadline


def test_precheck_failing_for_two_hours_stops_the_run(tmp_path):
    c = Clock(0.0)
    p, t, calls = patches(tmp_path, c, lambda c: rec(False, c.t), deadline=1e9)
    ctl = types.SimpleNamespace(out=Out())
    with pytest.raises(SystemExit) as e:
        p._execute_block(ctl, KEY, 1)
    assert e.value.code == t1_timing.EXIT_PRECHECK_STOPPED and calls == []
    assert c.t >= 7200 and os.path.exists(p.marker)
    assert json.load(open(p.marker))["block"]["engine"] == "duckdb"
    assert sum(1 for x in ctl.out.lines if x["record"] == "t1_precheck") >= 120  # one reading a minute
    assert ctl.out.lines[-1]["record"] == "t1_stop"


def test_precheck_recovering_before_two_hours_runs_the_block(tmp_path):
    c = Clock(0.0)
    p, t, calls = patches(tmp_path, c, lambda c: rec(c.t > 3600, c.t), deadline=1e9)
    ctl = types.SimpleNamespace(out=Out())
    assert p._execute_block(ctl, KEY, 1)[0] == "done" and not os.path.exists(p.marker)


def test_run_block_runs_only_the_units_queries(tmp_path):
    from harness.queries.defs import QUERIES
    c = Clock(0.0)
    p, t, calls = patches(tmp_path, c, lambda c: rec(True))
    p._run_block(None, None, "L2", "s100", "w", "p", {}, list(QUERIES), None, {"engine": "clickhouse"})
    assert [q[0] for q in calls[-1][1]] == ["Q07", "Q19"]
    p._run_block(None, None, "L2", "s100", "w", "p", {}, list(QUERIES), None, {"engine": "duckdb"})
    assert [q[0] for q in calls[-1][1]] == ["Q05", "Q06", "Q08", "Q09", "Q10", "Q13", "Q14", "Q17", "Q18"]
    with pytest.raises(RuntimeError, match="not a T1 block"):
        p._run_block(None, None, "L1", "s100", "w", "p", {}, list(QUERIES), None, {"engine": "duckdb"})


def test_inject_writer_adds_threads(tmp_path):
    f = open(tmp_path / "x", "w")
    w = t1_timing.InjectWriter(f, 3)
    w.write(json.dumps({"b": 1, "a": 2}, sort_keys=True) + "\n")
    w.flush()
    assert json.loads(open(tmp_path / "x").read()) == {"a": 2, "b": 1, "threads": 3}


def test_registered_path_runs_with_threads_guard_and_rerun(data_root, tmp_path, monkeypatch):
    """The real timing.main (blocks, digests, interference monitor, rerun of an invalid block) with the T1 wrappers."""
    from harness.bench import timing
    monkeypatch.delenv("PREREG_MERGED", raising=False)
    monkeypatch.setenv("ENGINE_THREADS", "3")
    out = str(tmp_path / "timing_t1_k3.jsonl")
    units = [{"engine": "duckdb", "layout": "L2", "query": q} for q in ("Q01", "Q05")]
    c = Clock(0.0)
    p = t1_timing.Patches(timing, 3, units, out, deadline=1e12, precheck_fn=lambda ctl: rec(True, 1.0), sleep=c.sleep, now=lambda: 1.0)
    cores = ",".join(str(x) for x in sorted(os.sched_getaffinity(0))[:2])
    with p.installed():
        timing.main(["--data-root", str(data_root), "--scales", "dev", "--out", out, "--cores", cores, "--build", "--unload",
                     "--dev-split", str(data_root / "dev_split.json"), "--engines", "duckdb/L2", "--queries", "Q01,Q05",
                     "--timed", "2", "--warm", "1", "--load-limit", "1000", "--max-foreign-cpu-cores", "-1", "--rerun-invalid"])
    assert not hasattr(timing, "open")  # wrappers are removed
    rows = [json.loads(l) for l in open(out)]
    assert all(r["threads"] == 3 for r in rows)
    assert rows[0]["engine_settings_configured"]["threads"] == 3
    before = [r for r in rows if r["record"] == "block" and r["phase"] == "before"]
    assert before and all(b["engine_settings"]["threads"] == 3 for b in before)
    q = [r for r in rows if r["record"] == "query"]
    assert {r["query_id"] for r in q} == {"Q01", "Q05"} and {r["kind"] for r in q} == {"cold", "warmup", "timed"}
    assert any(r["record"] == "block_invalid" for r in rows) and any(r["record"] == "block_flagged" for r in rows)  # guard applied
    assert sum(1 for r in rows if r["record"] == "t1_precheck") == 2  # the first attempt and the rerun


def test_checker_refuses_wrong_threads_and_registered_plan(tmp_path, monkeypatch):
    A0 = {"plan": {"path": "docs/prereg/plan_v1.json"}}
    pa = types.SimpleNamespace(REGISTERED={"threads": 16, "n_cores": 16}, check_registered_run=lambda repo, **kw: dict(A0), load=lambda p: dict(A0),
                               A0Error=SystemExit)
    plan = tmp_path / "plan_t1.json"
    plan.write_text(json.dumps(t1_units.plan_json(UNITS)))
    monkeypatch.setattr(os, "sched_getaffinity", lambda pid: set(range(16)))
    chk = t1_timing.checker_for(pa, 3, "x")
    kw = {"a0_path": "a0", "plan_path": str(plan)}
    monkeypatch.setenv("ENGINE_THREADS", "3")
    assert chk(str(ROOT), **kw)
    monkeypatch.setenv("ENGINE_THREADS", "16")
    with pytest.raises(SystemExit, match="ENGINE_THREADS must be 3"):
        chk(str(ROOT), **kw)
    monkeypatch.setenv("ENGINE_THREADS", "3")
    with pytest.raises(SystemExit, match="not the registered plan"):
        chk(str(ROOT), a0_path="a0", plan_path=os.path.join(ROOT, "docs/prereg/plan_v1.json"))


# ---- readout --------------------------------------------------------------------------------------------------
def write_run(path, threads, med, digests=None, skip_blocks=(), flagged=(), extra=None):
    """Synthetic T1 records. med: {query: median_ms}; units whose block is in skip_blocks have no records."""
    ref = digests or {}
    rows = [{"record": "t1_meta", "threads": threads},
            {"record": "env", "threads": threads, "warm": 1, "timed": 5, "max_foreign_io_mbps": 20.0, "max_foreign_cpu_cores": 4.0}]
    for e, l, qs in t1_units.blocks(UNITS):
        if (e, l) in skip_blocks:
            continue
        key = {"engine": e, "layout": l, "variant": None, "scale": "s100", "round": 1, "attempt": 1, "threads": threads}
        rows.append({"record": "block", "phase": "start", **key, "ts": 1.0})
        for q in qs:
            for i in range(7):
                kind = "cold" if i == 0 else ("warmup" if i == 1 else "timed")
                rows.append({"record": "query", **key, "query_id": q, "run_index": i, "kind": kind, "status": "ok",
                             "wall_ms": med[q] * (3.0 if kind == "cold" else 1.0) + (i - 4) * 0.001 * (kind == "timed"),
                             "digest": ref.get(q, "d_" + q)})
        rows.append({"record": "block", "phase": "after", **key, "ts": 2.0, "status": "done",
                     "foreign_cpu_cores_node0": 9.0 if (e, l) in flagged else 0.5, "foreign_io_mbps": 1.0})
    rows += extra or []
    with open(path, "w") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")


def med_for(ratios):
    """Median column times (ms) that give the wanted ratio r = num.ms / time for each query."""
    return {u["query"]: u["num_ms"] / ratios[u["query"]] for u in UNITS}


REF = {"s100/" + u["query"]: "d_" + u["query"] for u in UNITS}


def readout(tmp_path, k3_kw, k1_kw=None):
    k3, k1 = str(tmp_path / "k3.jsonl"), str(tmp_path / "k1.jsonl")
    write_run(k3, 3, **k3_kw)
    if k1_kw is not None:
        write_run(k1, 1, **k1_kw)
    return t1_readout.build(PRED, k3, k1, REF, PRED)


def ratios(p1_met, p7_met, value=10.0, below=2.0):
    r = {}
    for u in UNITS:
        group = [x for x in UNITS if x["prediction"] == u["prediction"]]
        n_met = p1_met if u["prediction"] == "P1" else p7_met
        r[u["query"]] = value if group.index(u) < n_met else below
    return r


def check_boundary(tmp_path):
    """The rule at its boundaries. Raises AssertionError when the implementation deviates."""
    for p1, p7, p1_reading, p7_reading in ((8, 3, "matched", "matched"), (6, 2, "matched", "matched"),
                                           (5, 2, "as_configured", "matched"), (6, 1, "matched", "as_configured")):
        out = readout(tmp_path, {"med": med_for(ratios(p1, p7))})
        assert out["reading_k3"]["P1"]["n_met"] == p1 and out["reading_k3"]["P1"]["reading"] == p1_reading
        assert out["reading_k3"]["P7"]["n_met"] == p7 and out["reading_k3"]["P7"]["reading"] == p7_reading
    # a ratio of exactly 5 is met ("at least 5 times")
    u0 = UNITS[0]
    r = ratios(6, 2, below=2.0)
    r[u0["query"]] = 5.0
    out = readout(tmp_path, {"med": {**med_for(r), u0["query"]: u0["num_ms"] / 5.0}})
    assert out["units"][0]["k3"]["ratio"] == 5.0 and out["units"][0]["k3"]["met"]
    assert out["reading_k3"]["P1"]["reading"] == "matched"


def test_reading_at_the_boundaries(tmp_path):
    check_boundary(tmp_path)


def test_a_wrong_threshold_is_caught(tmp_path, monkeypatch):
    """Must fail: with the threshold at 5.5 the boundary case (ratio exactly 5) is no longer met."""
    monkeypatch.setattr(t1_units, "THRESHOLD", 5.5)
    with pytest.raises(AssertionError):
        check_boundary(tmp_path)


def test_k1_is_counted_but_has_no_reading(tmp_path):
    out = readout(tmp_path, {"med": med_for(ratios(8, 3))}, {"med": med_for(ratios(2, 1))})
    assert out["counts_k1"]["P1"]["n_met"] == 2 and out["reading_k3"]["P1"]["n_met"] == 8
    assert out["units"][0]["k1"]["ratio"] == pytest.approx(out["units"][0]["num_ms"] / out["units"][0]["k1"]["median_ms"])


def test_open_units_do_not_count_and_are_reported(tmp_path):
    out = readout(tmp_path, {"med": med_for(ratios(8, 3)), "skip_blocks": [("clickhouse", "L2")]})
    # Q07 (P1) and Q19 (P7) belong to the skipped block
    assert out["reading_k3"]["P1"]["n_met"] == 7 and out["reading_k3"]["P1"]["n_not_run"] == 1
    assert out["reading_k3"]["P7"]["n_met"] == 2 and out["reading_k3"]["P7"]["reading"] == "matched"
    out = readout(tmp_path, {"med": med_for(ratios(6, 1)), "skip_blocks": [("clickhouse", "L2")]})
    p1 = out["reading_k3"]["P1"]
    assert p1["reading"] == "as_configured" and p1["reading_if_open_met"] == "matched" and p1["n_not_run"] == 1


def test_wrong_digest_gives_no_result(tmp_path):
    bad = {"Q05": "other"}
    out = readout(tmp_path, {"med": med_for(ratios(8, 3)), "digests": bad})
    assert out["units"][0]["k3"]["status"] == "wrong_result" and not out["units"][0]["k3"]["met"]


def test_flagged_blocks_stay_in_the_numbers(tmp_path):
    out = readout(tmp_path, {"med": med_for(ratios(8, 3)), "flagged": [("duckdb", "L2")]})
    assert out["units"][0]["k3"]["flagged"] is True and out["units"][0]["k3"]["met"]
    assert out["blocks"]["3"]["duckdb/L2"]["flag_reasons"]


def test_records_of_another_thread_setting_are_refused(tmp_path):
    k3, k1 = str(tmp_path / "k3.jsonl"), str(tmp_path / "k1.jsonl")
    write_run(k3, 1, med_for(ratios(8, 3)))
    with pytest.raises(SystemExit, match="threads"):
        t1_readout.build(PRED, k3, k1, REF, PRED)


def test_readout_files_are_reproducible_and_verifiable(tmp_path):
    k3, k1 = str(tmp_path / "k3.jsonl"), str(tmp_path / "k1.jsonl")
    write_run(k3, 3, med_for(ratios(6, 2)))
    write_run(k1, 1, med_for(ratios(3, 1)))
    ref = tmp_path / "ref.json"
    ref.write_text(json.dumps(REF))
    argv = ["--predictions", PRED, "--k3", k3, "--k1", k1, "--reference", str(ref), "--out", str(tmp_path / "o.json"),
            "--macros", str(tmp_path / "m.tex")]
    assert t1_readout.main(argv) == 0
    first = (open(tmp_path / "o.json").read(), open(tmp_path / "m.tex").read())
    assert t1_readout.main(argv) == 0 and first == (open(tmp_path / "o.json").read(), open(tmp_path / "m.tex").read())
    assert t1_readout.main(argv + ["--verify"]) == 0
    with open(tmp_path / "m.tex", "a") as f:
        f.write("x\n")
    assert t1_readout.main(argv + ["--verify"]) == 1
    import re
    names = re.findall(r"\\newcommand\{\\([^}]*)\}", first[1])
    assert names and all(re.fullmatch(r"[A-Za-z]+", n) for n in names) and len(names) == len(set(names))
    assert "\\newcommand{\\tOnePOneKThreeReading}{matched}" in first[1]


# ---- preflight and launch ---------------------------------------------------------------------------------------
RULING_SECTION = ["## 2026-11-03T00:35:55-08:00 — " + t1_preflight.RULING + " (main session)",
                  "- AW3 is pinned to node 1 CPUs 20-39,60-79 by its executor (taskset), without a restart."]
PIN = "- 2026-11-03T00:36:21-08:00 — pin done (AW3 / another project executor): pinned with `taskset -a -p -c 20-39,60-79` (NUMA node 1)"


def test_start_condition_needs_the_aw3_entry_after_the_ruling():
    assert t1_preflight.find_aw3_pin(RULING_SECTION) is None  # the ruling's plan is not the pin
    assert t1_preflight.find_aw3_pin(RULING_SECTION + [PIN])[0] == "2026-11-03T00:36:21-08:00"
    old = PIN.replace("00:36:21", "00:30:00")
    assert t1_preflight.find_aw3_pin(RULING_SECTION + [old]) is None
    assert t1_preflight.find_aw3_pin([PIN]) is None  # no ruling at all


def test_launch_refuses_without_the_pin_timestamp(tmp_path):
    env = {k: v for k, v in os.environ.items() if k != "T1_AW3_PIN_TS"}
    r = subprocess.run(["bash", os.path.join(ROOT, "scripts", "t1_launch.sh"), "start", "abc"], env=env, capture_output=True, text=True)
    assert r.returncode == 3 and "T1_AW3_PIN_TS" in r.stderr
    assert subprocess.run(["bash", "-n", os.path.join(ROOT, "scripts", "t1_launch.sh")]).returncode == 0
