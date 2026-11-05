"""Tests of scripts/predictions.py on synthetic aggregates (no registered data)."""
import copy
import importlib.util
import json
import os

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def _load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, "scripts", name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


pr = _load("predictions")

POL = {"flagged": "include", "timeout": "directional", "undetermined": "fail", "p6_unit": "pooled"}
LAYOUT_ENGINES = [(e, l) for e in ("duckdb", "parquet", "clickhouse", "postgres", "sqlite") for l in ("L1", "L2", "L3")] + [("jsonl_zstd", "L1")]
VARIANTS = [("sqlite", "fts"), ("postgres", "trgm"), ("clickhouse", "skipidx")]


class World:
    """A complete aggregate: every base cell at s010 and s100 takes 100 ms; the variant blocks at s100 too."""

    def __init__(self):
        self.rows = {}
        for sc in ("s010", "s100"):
            for e, l in LAYOUT_ENGINES:
                for q in pr.Q_ALL:
                    self._add(e, l, None, sc, q)
        for e, v in VARIANTS:
            for q in pr.Q_ALL:
                self._add(e, "L2", v, "s100", q)

    def _add(self, e, l, v, sc, q):
        self.rows[(e, l, v, sc, q)] = {"engine": e, "layout": l, "variant": v, "scale": sc, "query": q, "status": "ok",
                                       "median_ms": 100.0, "interference_flagged": False}

    def set(self, e, l, sc, qs, ms=None, status=None, flagged=None, variant=None):
        for q in ([qs] if isinstance(qs, str) else qs):
            r = self.rows[(e, l, variant, sc, q)]
            if ms is not None:
                r["median_ms"] = float(ms)
            if status is not None:
                r["status"] = status
                if status != "ok":
                    r["median_ms"] = None if status in ("error",) else r["median_ms"]
            if flagged is not None:
                r["interference_flagged"] = flagged
        return self

    def drop(self, e, l, sc, q, variant=None):
        del self.rows[(e, l, variant, sc, q)]
        return self

    def agg(self):
        return list(self.rows.values())


def holds_all():
    """A world where P1, P2, P3, P5, P6 and P7 all hold."""
    w = World()
    for e in ("postgres", "sqlite"):
        w.set(e, "L1", "s100", pr.Q_ALL, ms=2000)                    # P3 slow side: L1/L2 = 20 where L2 = 100
        w.set(e, "L2", "s100", pr.Q_COL + pr.Q_H, ms=1000)           # P1, P7: row 10x slower than column
        w.set(e, "L1", "s100", pr.Q_COL + pr.Q_H, ms=20000)          # L1/L2 = 20 where L2 = 1000
    for e, v in VARIANTS:
        w.set(e, "L2", "s100", pr.Q_TEXT, ms=5, variant=v)           # P5: 20x
    return w


def verdicts(w, pol=POL):
    res = pr.judge_all(w.agg(), pol)
    return {k: v["verdict"] for k, v in res.items()}


def test_all_hold_world():
    assert verdicts(holds_all()) == {k: "holds" for k in pr.PREDICTIONS}


def test_p1_boundary_and_failure():
    w = holds_all()
    # exactly 5.0 counts (">= 5"); 6 of 8 queries are enough
    for q in pr.Q_COL[:6]:
        w.set("postgres", "L2", "s100", q, ms=500)
        w.set("sqlite", "L2", "s100", q, ms=500)
    for q in pr.Q_COL[6:]:
        w.set("postgres", "L2", "s100", q, ms=499)
        w.set("sqlite", "L2", "s100", q, ms=499)
    r = pr.judge_all(w.agg(), POL)["P1"]
    assert (r["n_true"], r["verdict"]) == (6, "holds")
    # one more query just under 5x: 5 of 8 -> fails
    w.set("postgres", "L2", "s100", pr.Q_COL[0], ms=499)
    w.set("sqlite", "L2", "s100", pr.Q_COL[0], ms=499)
    r = pr.judge_all(w.agg(), POL)["P1"]
    assert (r["n_true"], r["verdict"]) == (5, "fails")


def test_p1_uses_fastest_column_and_fastest_row():
    w = holds_all()
    w.set("duckdb", "L2", "s100", "Q05", ms=900)       # duckdb slow, clickhouse (100 ms) still the fastest column
    w.set("postgres", "L2", "s100", "Q05", ms=3000)    # postgres slow, sqlite (1000 ms) still the fastest row
    u = pr.judge_all(w.agg(), POL)["P1"]["units"][0]
    assert u["unit"] == "Q05" and u["num"]["cell"].startswith("sqlite/L2") and u["den"]["cell"].startswith("clickhouse/L2")
    assert u["ratio"] == 10.0


def test_p2_holds_and_fails():
    w = World()
    assert pr.judge_all(w.agg(), POL)["P2"]["verdict"] == "holds"          # all 100 ms: ratio 1
    w.set("sqlite", "L2", "s100", "Q02", ms=200)
    w.set("postgres", "L2", "s100", "Q02", ms=250)
    assert pr.judge_all(w.agg(), POL)["P2"]["verdict"] == "holds"          # 200 / 100 = 2.0 is within "2x"
    w.set("sqlite", "L2", "s100", "Q02", ms=201)
    assert pr.judge_all(w.agg(), POL)["P2"]["verdict"] == "fails"          # 2.01 > 2


def test_p2_reference_set_is_every_engine_and_layout():
    w = World()
    w.set("postgres", "L2", "s100", pr.Q_POINT, ms=150)
    w.set("sqlite", "L2", "s100", pr.Q_POINT, ms=150)
    assert pr.judge_all(w.agg(), POL)["P2"]["verdict"] == "holds"          # 150 / 100 = 1.5
    w.set("parquet", "L3", "s100", pr.Q_POINT, ms=40)                       # a non-L2 combination of another engine is faster
    r = pr.judge_all(w.agg(), POL)["P2"]
    assert r["verdict"] == "fails" and r["units"][0]["den"]["cell"].startswith("parquet/L3")   # 150 / 40 = 3.75


def test_p3_both_sides_needed():
    w = holds_all()
    assert pr.judge_all(w.agg(), POL)["P3"]["verdict"] == "holds"
    # nesting costs DuckDB and ClickHouse too: 19 of 38 pairs needed within 2x; make 20 pairs 5x slower
    for q in pr.Q_ALL[:19]:
        w.set("duckdb", "L1", "s100", q, ms=500)
    for q in pr.Q_ALL[:1]:
        w.set("clickhouse", "L1", "s100", q, ms=500)
    r = pr.judge_all(w.agg(), POL)["P3"]
    assert r["col_engines_l1_within_2x"]["n_true"] == 18 and r["verdict"] == "fails"
    # the slow side alone fails: Postgres and SQLite L1 equal to L2 (ratio 1)
    w = holds_all()
    for e in ("postgres", "sqlite"):
        for q in pr.Q_ALL:
            w.set(e, "L1", "s100", q, ms=w.rows[(e, "L2", None, "s100", q)]["median_ms"])
    r = pr.judge_all(w.agg(), POL)["P3"]
    assert r["row_engines_l1_10x_slower"]["n_true"] == 0 and r["verdict"] == "fails"


def test_p3_half_is_enough():
    w = holds_all()
    for e in ("postgres", "sqlite"):
        for q in pr.Q_ALL[:10]:        # 10 + 10 = 20 of 38 pairs lose the 10x gap
            w.set(e, "L1", "s100", q, ms=w.rows[(e, "L2", None, "s100", q)]["median_ms"] * 9.99)
    assert pr.judge_all(w.agg(), POL)["P3"]["row_engines_l1_10x_slower"]["n_true"] == 18
    assert pr.judge_all(w.agg(), POL)["P3"]["verdict"] == "fails"          # 18 / 38 < 1/2
    w = holds_all()
    for e, qs in (("postgres", pr.Q_ALL[:10]), ("sqlite", pr.Q_ALL[:9])):   # 19 pairs lost, 19 kept = exactly 50%
        for q in qs:
            w.set(e, "L1", "s100", q, ms=w.rows[(e, "L2", None, "s100", q)]["median_ms"] * 9.99)
    r = pr.judge_all(w.agg(), POL)["P3"]
    assert r["row_engines_l1_10x_slower"]["n_true"] == 19 and r["verdict"] == "holds"


def test_p5_universal_over_six_pairs():
    w = holds_all()
    assert pr.judge_all(w.agg(), POL)["P5"]["n_true"] == 6
    w.set("clickhouse", "L2", "s100", "Q12", ms=11, variant="skipidx")     # 100 / 11 = 9.09x
    r = pr.judge_all(w.agg(), POL)["P5"]
    assert (r["n_true"], r["verdict"]) == (5, "fails")
    w.set("clickhouse", "L2", "s100", "Q12", ms=10, variant="skipidx")     # exactly 10x
    assert pr.judge_all(w.agg(), POL)["P5"]["verdict"] == "holds"


def test_p5_missing_variant_cell_is_undetermined():
    w = holds_all().drop("postgres", "L2", "s100", "Q11", variant="trgm")
    r = pr.judge_all(w.agg(), POL)["P5"]
    assert r["n_undetermined"] == 1 and r["verdict"] == "fails"            # "fail" policy
    r = pr.judge_all(w.agg(), dict(POL, undetermined="drop"))["P5"]
    assert r["verdict"] == "holds"                                          # 5 of 5 decided


def test_p6_pooled_versus_per_engine():
    w = holds_all()
    for q in pr.Q_COL[:4]:
        w.set("clickhouse", "L2", "s100", q, ms=100)
        w.set("clickhouse", "L2", "s010", q, ms=5)                          # ratio 20 > 12
    r = pr.judge_all(w.agg(), POL)["P6"]
    assert r["pooled"]["n_true"] == 12 and r["verdict"] == "holds"          # 12/16 = 75%
    r = pr.judge_all(w.agg(), dict(POL, p6_unit="per_engine"))["P6"]
    assert r["per_engine"]["clickhouse"]["verdict"] == "fails" and r["verdict"] == "fails"
    w.set("clickhouse", "L2", "s100", pr.Q_COL[4], ms=100)
    w.set("clickhouse", "L2", "s010", pr.Q_COL[4], ms=5)
    assert pr.judge_all(w.agg(), POL)["P6"]["verdict"] == "fails"           # 11/16 < 75%


def test_p6_boundary_ratio_12():
    w = holds_all()
    for e in ("duckdb", "clickhouse"):
        w.set(e, "L2", "s010", pr.Q_COL, ms=10)
        w.set(e, "L2", "s100", pr.Q_COL, ms=120)
    assert pr.judge_all(w.agg(), POL)["P6"]["verdict"] == "holds"           # 12.0 <= 12
    for e in ("duckdb", "clickhouse"):
        w.set(e, "L2", "s100", pr.Q_COL, ms=121)
    assert pr.judge_all(w.agg(), POL)["P6"]["verdict"] == "fails"


def test_p7_two_of_three():
    w = holds_all()
    w.set("postgres", "L2", "s100", "Q17", ms=100)
    w.set("sqlite", "L2", "s100", "Q17", ms=100)
    r = pr.judge_all(w.agg(), POL)["P7"]
    assert (r["n_true"], r["verdict"]) == (2, "holds")
    w.set("postgres", "L2", "s100", "Q18", ms=100)
    w.set("sqlite", "L2", "s100", "Q18", ms=100)
    r = pr.judge_all(w.agg(), POL)["P7"]
    assert (r["n_true"], r["verdict"]) == (1, "fails")


def test_wrong_result_cell_does_not_compete():
    w = holds_all()
    w.set("clickhouse", "L2", "s100", "Q05", ms=1, status="wrong_result")  # would be the fastest column cell
    w.set("duckdb", "L2", "s100", "Q05", ms=500)
    u = pr.judge_all(w.agg(), POL)["P1"]["units"][0]
    assert u["den"]["cell"].startswith("duckdb/L2") and u["ratio"] == 2.0 and u["result"] == "false"


def test_error_cell_has_no_value():
    w = holds_all()
    w.set("postgres", "L2", "s100", "Q05", status="error")
    w.set("sqlite", "L2", "s100", "Q05", status="error")
    for p in ("directional", "exclude"):
        u = pr.judge_all(w.agg(), dict(POL, timeout=p))["P1"]["units"][0]
        assert u["result"] == "undetermined"


def _timeout(w, e, l, sc, q, variant=None):
    w.set(e, l, sc, q, status="timeout", variant=variant)
    w.rows[(e, l, variant, sc, q)]["median_ms"] = None


def test_timeout_on_the_slow_side_is_a_lower_bound():
    w = holds_all()
    for e in ("postgres", "sqlite"):
        _timeout(w, e, "L2", "s100", "Q05")
    u = pr.judge_all(w.agg(), POL)["P1"]["units"][0]
    assert u["result"] == "true" and u["lower_bound"] and u["num"]["ms"] == 600000.0 and u["ratio"] == 6000.0
    u = pr.judge_all(w.agg(), dict(POL, timeout="exclude"))["P1"]["units"][0]
    assert u["result"] == "undetermined"
    # the bound does not reach 5x: undetermined, never false
    w.set("duckdb", "L2", "s100", "Q05", ms=200000)
    w.set("clickhouse", "L2", "s100", "Q05", ms=200000)
    u = pr.judge_all(w.agg(), POL)["P1"]["units"][0]
    assert u["result"] == "undetermined" and u["ratio"] == 3.0


def test_timeout_on_the_fast_side_is_undetermined():
    w = holds_all()
    for e in ("duckdb", "clickhouse"):
        _timeout(w, e, "L2", "s100", "Q05")
    u = pr.judge_all(w.agg(), POL)["P1"]["units"][0]
    assert u["result"] == "undetermined" and u["ratio"] is None
    # P3 first side: L2 (fast side) timed out
    w = holds_all()
    _timeout(w, "postgres", "L2", "s100", "Q05")
    assert [u for u in pr.judge_all(w.agg(), POL)["P3"]["row_engines_l1_10x_slower"]["units"] if u["unit"] == "postgres/Q05"][0]["result"] == "undetermined"


def test_within_2x_and_scale_tests_are_undetermined_on_any_timeout():
    w = holds_all()
    _timeout(w, "duckdb", "L1", "s100", "Q05")          # P3 second side, numerator
    _timeout(w, "clickhouse", "L2", "s100", "Q05")      # P3 second side, denominator
    _timeout(w, "duckdb", "L2", "s100", "Q06")          # P6, numerator (s100)
    _timeout(w, "duckdb", "L2", "s010", "Q07")          # P6, denominator (s010)
    r = pr.judge_all(w.agg(), POL)
    flat = {u["unit"]: u["result"] for u in r["P3"]["col_engines_l1_within_2x"]["units"]}
    assert flat["duckdb/Q05"] == flat["clickhouse/Q05"] == "undetermined"
    p6 = {u["unit"]: u["result"] for u in r["P6"]["pooled"]["units"]}
    assert p6["duckdb/Q06"] == p6["duckdb/Q07"] == "undetermined"
    # P2: a timed-out row-store cell is not "within 2x"
    w = World()
    for e in ("postgres", "sqlite"):
        _timeout(w, e, "L2", "s100", "Q01")
    assert pr.judge_all(w.agg(), POL)["P2"]["units"][0]["result"] == "undetermined"


def test_fastest_combination_skips_timeouts_unless_all_timed_out():
    w = holds_all()
    _timeout(w, "sqlite", "L2", "s100", "Q05")           # postgres (1000 ms) stays the row side
    u = pr.judge_all(w.agg(), POL)["P1"]["units"][0]
    assert u["num"]["cell"].startswith("postgres/L2") and u["num"]["status"] == "ok" and not u.get("lower_bound")
    _timeout(w, "postgres", "L2", "s100", "Q05")         # both timed out: the unit takes the timeout
    u = pr.judge_all(w.agg(), POL)["P1"]["units"][0]
    assert u["num"]["status"] == "timeout" and u["lower_bound"]


def test_flagged_policy_changes_the_fastest_cell():
    w = holds_all()
    w.set("duckdb", "L2", "s100", pr.Q_COL, ms=50, flagged=True)           # fastest column, but flagged
    inc = pr.judge_all(w.agg(), POL)["P1"]["units"][0]
    exc = pr.judge_all(w.agg(), dict(POL, flagged="exclude"))["P1"]["units"][0]
    assert inc["den"]["cell"].startswith("duckdb/L2") and inc["ratio"] == 20.0
    assert exc["den"]["cell"].startswith("clickhouse/L2") and exc["ratio"] == 10.0


def test_undetermined_policy_changes_the_verdict():
    w = holds_all()
    for q in pr.Q_COL[:3]:
        w.drop("duckdb", "L2", "s100", q).drop("clickhouse", "L2", "s100", q)   # 3 units without a column cell
    fail = pr.judge_all(w.agg(), POL)["P1"]
    drop = pr.judge_all(w.agg(), dict(POL, undetermined="drop"))["P1"]
    assert (fail["n_true"], fail["n_undetermined"], fail["verdict"]) == (5, 3, "fails")      # 5/8 < 6/8
    assert (drop["denominator"], drop["verdict"]) == (5, "holds")                           # 5/5


def test_all_units_undetermined_gives_no_verdict():
    w = World()
    for q in pr.Q_H:
        for e in ("duckdb", "clickhouse"):
            w.drop(e, "L2", "s100", q)
    assert pr.judge_all(w.agg(), dict(POL, undetermined="drop"))["P7"]["verdict"] == "undetermined"


def test_sensitivity_invariant_and_not():
    w = holds_all()
    s = pr.sensitivity(w.agg())
    assert s["n_policies"] == 16 and all(v["invariant"] for v in s["by_prediction"].values())
    w.set("duckdb", "L2", "s100", pr.Q_COL, ms=50, flagged=True)
    w.set("clickhouse", "L2", "s100", pr.Q_COL, ms=200, flagged=False)
    w.set("postgres", "L2", "s100", pr.Q_COL, ms=900)
    w.set("sqlite", "L2", "s100", pr.Q_COL, ms=900)       # with the flagged cell: 18x; without: 4.5x
    s = pr.sensitivity(w.agg())
    assert not s["by_prediction"]["P1"]["invariant"] and s["by_prediction"]["P1"]["counts"] == {"fails": 8, "holds": 8}


def test_duplicate_cell_and_bad_policy_rejected():
    rows = World().agg()
    with pytest.raises(ValueError, match="duplicate"):
        pr.judge_all(rows + [copy.deepcopy(rows[0])], POL)
    with pytest.raises(ValueError, match="flagged"):
        pr.check_policy({**POL, "flagged": "maybe"})
    with pytest.raises(ValueError, match="unknown policy"):
        pr.check_policy({**POL, "extra": 1})
    bad = World().agg()
    bad[0]["median_ms"] = None
    with pytest.raises(ValueError, match="positive median"):
        pr.judge_all(bad, POL)


def test_descriptive_missing_and_flagged():
    w = holds_all()
    for q in pr.Q_ALL[:5]:
        w.set("sqlite", "L1", "s100", q, status="timeout")
    w.set("postgres", "L3", "s010", "Q01", status="wrong_result")
    w.set("parquet", "L1", "s100", "Q03", status="error")
    for q in pr.Q_ALL:
        w.set("clickhouse", "L2", "s100", q, flagged=True)
    d = pr.descriptive_missing(w.agg())
    assert d["all_cells"]["n_lost"] == 7 and d["all_cells"]["by_status"]["timeout"] == 5
    assert d["all_cells"]["n_cells"] == len(w.agg()) and not d["all_cells"]["exceeds_one_quarter"]
    f = pr.descriptive_flagged(w.agg())
    assert f["n_blocks_flagged"] == 1 and f["flagged_blocks"][0] == {"engine": "clickhouse", "layout": "L2", "variant": None, "scale": "s100", "n_cells_flagged": 19, "n_cells": 19}
    # more than a quarter of the cells lost
    for e, l in LAYOUT_ENGINES:
        for q in pr.Q_ALL[:12]:
            w.set(e, l, "s100", q, status="timeout")
    assert pr.descriptive_missing(w.agg())["prediction_scales"]["exceeds_one_quarter"]


def test_p4_table_from_pre_registration_sizes():
    sizes = pr.load_sizes(os.path.join(ROOT, "results", "3090", "sizes_s100.jsonl"))
    t = pr.p4_table(sizes)
    ch = {r["engine"]: round(r["change_pct"], 1) for r in t["engines"]}
    # PREREG section 0: DuckDB -29.8%, SQLite -24.3%, PostgreSQL -12.9%, ClickHouse +10.6%, Parquet +36.8%
    assert ch == {"clickhouse": 10.6, "duckdb": -29.8, "parquet": 36.8, "postgres": -12.9, "sqlite": -24.3}
    assert t["n_l3_20pct_smaller"] == 2        # "已知为 2/5"


def test_p4_table_from_block_records(tmp_path):
    recs = [{"record": "block", "phase": "before", "engine": "duckdb", "layout": l, "scale": "s100", "variant": None, "size_bytes": b}
            for l, b in (("L2", 1000), ("L3", 700))]
    recs.append({"record": "block", "phase": "before", "engine": "duckdb", "layout": "L2", "scale": "s010", "variant": None, "size_bytes": 5})
    p = tmp_path / "t.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in recs))
    s = pr.load_sizes(str(p))
    assert s == {("duckdb", "L2"): 1000, ("duckdb", "L3"): 700}
    t = pr.p4_table(s)
    assert t["engines"][1]["engine"] == "duckdb" and t["engines"][1]["l3_over_l2"] == 0.7 and t["n_l3_20pct_smaller"] == 1


def test_cli_is_byte_reproducible(tmp_path):
    agg = tmp_path / "agg.json"
    agg.write_text(json.dumps(holds_all().agg(), sort_keys=True))
    pol = tmp_path / "pol.json"
    pol.write_text(json.dumps(POL))
    outs = []
    for i in range(2):
        out = tmp_path / ("p%d.json" % i)
        assert pr.main([str(agg), "--policy", str(pol), "--out", str(out)]) == 0
        outs.append(out.read_bytes())
    assert outs[0] == outs[1]
    d = json.loads(outs[0])
    assert d["policy"] == POL and set(d["predictions"]) == set(pr.PREDICTIONS) and d["descriptive"]["P4"] is None


def test_cli_requires_policy(tmp_path):
    agg = tmp_path / "agg.json"
    agg.write_text("[]")
    with pytest.raises(SystemExit):
        pr.main([str(agg), "--out", str(tmp_path / "o.json")])


def test_alternatives_and_crosscheck():
    w = holds_all()
    w.set("duckdb", "L2", "s100", pr.Q_COL, ms=50, flagged=True)
    w.set("clickhouse", "L2", "s100", pr.Q_COL, ms=200)
    w.set("postgres", "L2", "s100", pr.Q_COL, ms=900)
    w.set("sqlite", "L2", "s100", pr.Q_COL, ms=900)
    alt = pr.alternatives(w.agg(), POL)
    assert set(alt) == {"flagged_exclude", "undetermined_drop", "p6_per_engine"}
    assert pr.judge_all(w.agg(), POL)["P1"]["verdict"] == "holds" and alt["flagged_exclude"]["verdicts"]["P1"] == "fails"
    assert alt["flagged_exclude"]["n_true"]["P1"] == 0
    c = pr.p4_crosscheck({("duckdb", "L2"): 1000, ("duckdb", "L3"): 700, ("sqlite", "L2"): 5}, {("duckdb", "L2"): 1000, ("duckdb", "L3"): 707})
    assert c["n_compared"] == 2 and c["n_different"] == 1 and c["different"][0]["rel_diff"] == 0.01
    assert c["only_in_sizes_file"] == ["sqlite/L2"]
