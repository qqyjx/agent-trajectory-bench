#!/usr/bin/env python3
"""Judge the registered predictions P1, P2, P3, P5, P6, P7 of PREREG v1 section 5 from the readout aggregate.

usage: predictions.py AGG.json --policy POLICY.json [--sizes SIZES.jsonl [--sizes-check TIMING.jsonl]] --out PREDICTIONS.json

AGG.json is the output of `python -m harness.bench.readout ... --json`: a list of cells
{engine, layout, variant, scale, query, status, median_ms, interference_flagged, ...}.
Standard library only. The output has no timestamp and is byte-reproducible.

Rules that the registration states (quoted at the place of use):
 - a cell is the median of the timed runs of the baseline block (variant None), except P5 (variant blocks);
 - a cell with status "wrong_result" does not enter any comparison (PREREG section 2, "正确性");
 - P4 is withdrawn: only a descriptive L3/L2 size table is produced, no verdict.

Rules that the registration does not state are taken from the policy file (no default; the main session rules
on them before the registered readout). Keys and values:
 flagged       "include" | "exclude"   cells of blocks marked `interference_flagged` (PREREG section 3: "重跑仍超限则保留重跑结果并标记")
 timeout       "directional" | "exclude"  a timed-out cell is a 600 s lower bound used by direction (see below), or has no value
 undetermined  "fail" | "drop"         a unit with a missing side counts as not satisfied, or leaves the denominator
 p6_unit       "pooled" | "per_engine" P6: 75% of the 16 (engine, query) pairs, or 75% for each engine
Cells with status "error" have no value in every policy.

Timeout rule "directional" (main session ruling, 10-29, before the registered data were read):
 - "slower by >= k" tests (P1, P7, P3 first side, P5): a timed-out cell on the slow side is the lower bound 600000 ms;
   the unit is true when the bound already reaches k, else undetermined (never false). A timed-out cell on the fast
   side makes the unit undetermined;
 - "within 2x" and "<= 12" tests (P2, P3 second side, P6): a timeout on either side makes the unit undetermined;
 - "fastest combination": timed-out cells do not compete unless every combination of the unit timed out.

A unit is "true", "false" or "undetermined" (a needed cell has no value). A prediction is judged on the
fraction of true units against the registered fraction (6/8, 1/2, 3/4, 2/3, ...), in exact arithmetic.
The output also holds the verdict under all 16 policy combinations (`sensitivity`).
"""
from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import sys
from fractions import Fraction

TIMEOUT_MS = 600000.0  # PREREG section 3: "单次查询超时 600 s"
SCALE_FULL, SCALE_TEN = "s100", "s010"  # PREREG section 5: "100% 规模点"; P6 compares 10% with 100%
Q_ALL = ["Q%02d" % i for i in range(1, 20)]
Q_COL = ["Q05", "Q06", "Q07", "Q08", "Q09", "Q10", "Q13", "Q14"]  # P1 and P6
Q_POINT = ["Q01", "Q02"]  # P2
Q_TEXT = ["Q11", "Q12"]  # P5
Q_H = ["Q17", "Q18", "Q19"]  # P7
COL_ENGINES = ("duckdb", "clickhouse")  # "列存 (DuckDB 或 ClickHouse, L2)"
ROW_ENGINES = ("postgres", "sqlite")  # "行存 (PostgreSQL 或 SQLite, L2)"
OFF_ENGINES = ("duckdb", "parquet", "clickhouse", "postgres", "sqlite", "jsonl_zstd")
INDEX_VARIANTS = (("sqlite", "fts"), ("postgres", "trgm"), ("clickhouse", "skipidx"))  # X2 variant blocks (plan_v1.json)
DISK_ENGINES = ("clickhouse", "duckdb", "parquet", "postgres", "sqlite")  # the five on-disk engines of the withdrawn P4
STATUSES = ("ok", "timeout", "error", "wrong_result")
POLICY_CHOICES = {"flagged": ("include", "exclude"), "timeout": ("directional", "exclude"),
                  "undetermined": ("fail", "drop"), "p6_unit": ("pooled", "per_engine")}
PREDICTIONS = ("P1", "P2", "P3", "P5", "P6", "P7")


def check_policy(policy):
    for k, choices in POLICY_CHOICES.items():
        if policy.get(k) not in choices:
            raise ValueError("policy key %r must be one of %s, got %r" % (k, choices, policy.get(k)))
    extra = set(policy) - set(POLICY_CHOICES)
    if extra:
        raise ValueError("unknown policy keys %s" % sorted(extra))
    return dict(policy)


class Cells:
    """Index of the aggregate rows; `get` returns a usable cell or None under the policy."""

    def __init__(self, rows, policy):
        self.policy = policy
        self.idx = {}
        for r in rows:
            if r["status"] not in STATUSES:
                raise ValueError("unknown status %r in %s" % (r["status"], r))
            k = (r["engine"], r["layout"], r.get("variant"), r["scale"], r["query"])
            if k in self.idx:
                raise ValueError("duplicate cell %s" % (k,))
            if r["status"] == "ok" and not (r["median_ms"] and r["median_ms"] > 0):
                raise ValueError("cell %s has status ok and no positive median" % (k,))
            self.idx[k] = r

    def get(self, engine, layout, scale, query, variant=None):
        r = self.idx.get((engine, layout, variant, scale, query))
        if r is None:
            return None, "absent"
        st = r["status"]
        if st in ("error", "wrong_result"):  # wrong_result: PREREG section 2 "该格不进性能比较"
            return None, st
        if r.get("interference_flagged") and self.policy["flagged"] == "exclude":
            return None, "flagged"
        if st == "timeout":
            if self.policy["timeout"] == "exclude":
                return None, "timeout"
            ms = TIMEOUT_MS  # a lower bound; `_unit` uses it by direction
        else:
            ms = r["median_ms"]
        return {"cell": "%s/%s%s/%s/%s" % (engine, layout, "+" + variant if variant else "", scale, query),
                "ms": ms, "status": st, "flagged": bool(r.get("interference_flagged"))}, None

    def best(self, combos, scale, query):
        """The fastest usable cell among (engine, layout) combos, with the combos that had no usable cell."""
        got, skipped = [], []
        for e, l in combos:
            c, why = self.get(e, l, scale, query)
            if c is None:
                skipped.append("%s/%s: %s" % (e, l, why))
            else:
                got.append(c)
        if not got:
            return None, skipped
        done = [c for c in got if c["status"] != "timeout"]
        b = min(done or got, key=lambda c: c["ms"])  # timed-out cells compete only when all combinations timed out
        return dict(b, skipped=skipped), skipped


def _unit(label, num, den, test, thr, **extra):
    """num/den against thr; test "ge" or "le". num and den are cell dicts or None."""
    u = {"unit": label, "num": _brief(num), "den": _brief(den), "test": "%s %s" % (test, thr)}
    u.update(extra)
    if num is None or den is None:
        u.update(ratio=None, result="undetermined")
        return u
    num_to, den_to = num["status"] == "timeout", den["status"] == "timeout"
    ratio = num["ms"] / den["ms"]
    if test == "ge":
        if den_to:  # the fast side timed out: no bound on the ratio
            u.update(ratio=None, result="undetermined")
        elif num_to:  # the slow side timed out: ratio is a lower bound
            u.update(ratio=ratio, lower_bound=True, result="true" if ratio >= thr else "undetermined")
        else:
            u.update(ratio=ratio, result="true" if ratio >= thr else "false")
    else:
        if num_to or den_to:
            u.update(ratio=None, result="undetermined")
        else:
            u.update(ratio=ratio, result="true" if ratio <= thr else "false")
    return u


def _brief(c):
    return None if c is None else {k: c[k] for k in ("cell", "ms", "status", "flagged", "skipped") if k in c}


def judge(units, need, undetermined):
    """Fraction rule (exact integer arithmetic): n_true / denominator >= need. Denominator: all units ("fail") or the decided units ("drop")."""
    n = len(units)
    t = sum(u["result"] == "true" for u in units)
    f = sum(u["result"] == "false" for u in units)
    d = n - t - f
    eff = n if undetermined == "fail" else t + f
    num, den = need  # as registered, e.g. (6, 8)
    if eff == 0:
        verdict = "undetermined"
    else:
        verdict = "holds" if t * den >= num * eff else "fails"
    return {"n_units": n, "n_true": t, "n_false": f, "n_undetermined": d, "need": "%d/%d" % (num, den),
            "denominator": eff, "verdict": verdict}


def combine(verdicts):
    """Conjunction: any "fails" fails; else any "undetermined"; else "holds"."""
    if "fails" in verdicts:
        return "fails"
    if "undetermined" in verdicts:
        return "undetermined"
    return "holds"


def _col_vs_row(cells, queries, thr):
    units = []
    for q in queries:
        row, _ = cells.best([(e, "L2") for e in ROW_ENGINES], SCALE_FULL, q)
        col, _ = cells.best([(e, "L2") for e in COL_ENGINES], SCALE_FULL, q)
        units.append(_unit(q, row, col, "ge", thr))
    return units


def p1(cells, pol):
    # "Q05-Q10、Q13-Q14 共 8 条中,≥ 6 条的最快列存组合(DuckDB 或 ClickHouse,L2)比最快行存组合(PostgreSQL 或 SQLite,L2)快 ≥ 5 倍"
    units = _col_vs_row(cells, Q_COL, 5)
    return dict(judge(units, (6, 8), pol["undetermined"]), units=units)


def p7(cells, pol):
    # "Q17-Q19 共 3 条中,≥ 2 条的最快列存组合 ... 比最快行存组合 ... 快 ≥ 5 倍"
    units = _col_vs_row(cells, Q_H, 5)
    return dict(judge(units, (2, 3), pol["undetermined"]), units=units)


def p2(cells, pol):
    # "Q01、Q02 两条都满足:最快的 PostgreSQL 或 SQLite L2 组合不慢于全体最快组合的 2 倍".
    # "全体最快组合" = the fastest base (engine, layout) combination of all six engines and all layouts. This
    # reading reproduces the ratios in PREREG section 0 (Q01 1.42, Q02 2.10) from timing_dev_rehearsal.jsonl.
    every = [(e, l) for e in OFF_ENGINES for l in ("L1", "L2", "L3") if not (e == "jsonl_zstd" and l != "L1")]
    units = []
    for q in Q_POINT:
        row, _ = cells.best([(e, "L2") for e in ROW_ENGINES], SCALE_FULL, q)
        anyb, _ = cells.best(every, SCALE_FULL, q)
        units.append(_unit(q, row, anyb, "le", 2))
    return dict(judge(units, (1, 1), pol["undetermined"]), units=units)


def p3(cells, pol):
    # "PostgreSQL 与 SQLite 中,≥ 50% 的(引擎, 查询)对满足 L1 比 L2 慢 ≥ 10 倍;
    #  DuckDB 与 ClickHouse 中,≥ 50% 的对满足 L1 不慢于 L2 的 2 倍". All 19 queries; the prediction holds
    # when both sides hold (the registered claim is that the cost depends on the engine).
    def side(engines, test, thr):
        units = []
        for e in engines:
            for q in Q_ALL:
                l1, _ = cells.get(e, "L1", SCALE_FULL, q)
                l2, _ = cells.get(e, "L2", SCALE_FULL, q)
                units.append(_unit("%s/%s" % (e, q), l1, l2, test, thr, engine=e))
        return dict(judge(units, (1, 2), pol["undetermined"]), units=units)
    slow = side(ROW_ENGINES, "ge", 10)
    flat = side(COL_ENGINES, "le", 2)
    return {"verdict": combine([slow["verdict"], flat["verdict"]]), "row_engines_l1_10x_slower": slow, "col_engines_l1_within_2x": flat}


def p5(cells, pol):
    # "Q11、Q12 在有全文索引的引擎上比同引擎无索引快 ≥ 10 倍". Universal over the (engine, query) pairs:
    # the index variant blocks are SQLite fts, PostgreSQL trgm, ClickHouse skipidx (L2, 100% point).
    units = []
    for e, v in INDEX_VARIANTS:
        for q in Q_TEXT:
            base, _ = cells.get(e, "L2", SCALE_FULL, q)
            idx, _ = cells.get(e, "L2", SCALE_FULL, q, variant=v)
            units.append(_unit("%s+%s/%s" % (e, v, q), base, idx, "ge", 10))
    return dict(judge(units, (1, 1), pol["undetermined"]), units=units)


def p6(cells, pol):
    # "DuckDB 与 ClickHouse L2 上,Q05-Q10、Q13-Q14 从 10% 到 100% 的耗时比 ≤ 12 的查询占 ≥ 75%"
    per = {}
    for e in COL_ENGINES:
        units = []
        for q in Q_COL:
            a, _ = cells.get(e, "L2", SCALE_FULL, q)
            b, _ = cells.get(e, "L2", SCALE_TEN, q)
            units.append(_unit("%s/%s" % (e, q), a, b, "le", 12, engine=e))
        per[e] = units
    pooled = [u for e in COL_ENGINES for u in per[e]]
    out = {"pooled": dict(judge(pooled, (3, 4), pol["undetermined"]), units=pooled),
           "per_engine": {e: dict(judge(per[e], (3, 4), pol["undetermined"]), units=per[e]) for e in COL_ENGINES}}
    if pol["p6_unit"] == "pooled":
        out["verdict"] = out["pooled"]["verdict"]
    else:
        out["verdict"] = combine([out["per_engine"][e]["verdict"] for e in COL_ENGINES])
    return out


JUDGES = {"P1": p1, "P2": p2, "P3": p3, "P5": p5, "P6": p6, "P7": p7}


def judge_all(rows, policy):
    cells = Cells(rows, policy)
    return {k: f(cells, policy) for k, f in JUDGES.items()}


def sensitivity(rows):
    """Verdict of each prediction under every combination of the policy choices."""
    names = list(POLICY_CHOICES)
    out = {k: {} for k in PREDICTIONS}
    combos = []
    for vals in itertools.product(*(POLICY_CHOICES[n] for n in names)):
        pol = dict(zip(names, vals))
        res = judge_all(rows, pol)
        combos.append((pol, {k: res[k]["verdict"] for k in PREDICTIONS}))
    for k in PREDICTIONS:
        counts = {}
        for _, v in combos:
            counts[v[k]] = counts.get(v[k], 0) + 1
        out[k] = {"counts": counts, "invariant": len(counts) == 1}
    return {"n_policies": len(combos), "by_prediction": out,
            "combinations": [{"policy": p, "verdicts": v} for p, v in combos]}


ALTERNATIVES = {"flagged_exclude": {"flagged": "exclude"}, "undetermined_drop": {"undetermined": "drop"},
                "p6_per_engine": {"p6_unit": "per_engine"}}


def alternatives(rows, policy):
    """Main-session ruling: also report the result under the other flagged, undetermined and p6_unit choices."""
    out = {}
    for name, change in ALTERNATIVES.items():
        pol = dict(policy, **change)
        res = judge_all(rows, pol)
        out[name] = {"policy": pol, "verdicts": {k: res[k]["verdict"] for k in PREDICTIONS},
                     "n_true": {k: _n_true(res[k]) for k in PREDICTIONS}}
    return out


def _n_true(r):
    if "n_true" in r:
        return r["n_true"]
    if "pooled" in r:
        return r["pooled"]["n_true"]
    return r["row_engines_l1_10x_slower"]["n_true"] + r["col_engines_l1_within_2x"]["n_true"]


def descriptive_missing(rows):
    """Cells without a usable result (PREREG section 5, "处置": more than 1/4 of the cells lost to timeout or defect)."""
    def count(sel):
        sub = [r for r in rows if sel(r)]
        bad = [r for r in sub if r["status"] in ("timeout", "error", "wrong_result")]
        by = {s: sum(r["status"] == s for r in sub) for s in STATUSES}
        frac = Fraction(len(bad), len(sub)) if sub else None
        return {"n_cells": len(sub), "n_lost": len(bad), "by_status": by,
                "lost_fraction": None if frac is None else float(frac), "exceeds_one_quarter": None if frac is None else frac > Fraction(1, 4)}
    return {"all_cells": count(lambda r: True), "base_cells": count(lambda r: r.get("variant") is None),
            "prediction_scales": count(lambda r: r["scale"] in (SCALE_TEN, SCALE_FULL))}


def descriptive_flagged(rows):
    blocks = {}
    for r in rows:
        k = (r["engine"], r["layout"], r.get("variant"), r["scale"])
        b = blocks.setdefault(k, [0, 0])
        b[0] += 1
        b[1] += bool(r.get("interference_flagged"))
    flagged = sorted(k for k, (n, f) in blocks.items() if f)
    return {"n_blocks": len(blocks), "n_blocks_flagged": len(flagged),
            "flagged_blocks": [{"engine": e, "layout": l, "variant": v, "scale": s, "n_cells_flagged": blocks[(e, l, v, s)][1],
                                "n_cells": blocks[(e, l, v, s)][0]} for e, l, v, s in flagged]}


def load_sizes(path):
    """{(engine, layout): size_bytes} from a JSONL of "engine" records (results/3090/sizes_s100.jsonl) or of the
    "before" block records of a timing run (base blocks of the 100% point)."""
    out = {}
    for line in open(path):
        line = line.strip()
        if not line:
            continue
        r = json.loads(line)
        if r.get("record") == "engine" and "size_bytes" in r:
            k = (r["engine"], r["layout"])
        elif r.get("record") == "block" and r.get("phase") == "before" and r.get("size_bytes") is not None \
                and r.get("scale") == SCALE_FULL and r.get("variant") is None:
            k = (r["engine"], r["layout"])
        else:
            continue
        if k in out:
            raise ValueError("%s: two size records for %s" % (path, k))
        out[k] = r["size_bytes"]
    return out


def p4_table(sizes):
    """Descriptive L3/L2 size table (P4 is withdrawn). `n_l3_20pct_smaller` is the count of the withdrawn criterion."""
    rows, n20 = [], 0
    for e in DISK_ENGINES:
        l2, l3 = sizes.get((e, "L2")), sizes.get((e, "L3"))
        if l2 is None or l3 is None:
            rows.append({"engine": e, "l2_bytes": l2, "l3_bytes": l3, "l3_over_l2": None, "change_pct": None})
            continue
        ratio = l3 / l2
        n20 += ratio <= 0.8
        rows.append({"engine": e, "l2_bytes": l2, "l3_bytes": l3, "l3_over_l2": ratio, "change_pct": (ratio - 1) * 100})
    return {"engines": rows, "n_l3_20pct_smaller": n20, "n_engines": len(DISK_ENGINES),
            "note": "P4 withdrawn (PREREG section 5); descriptive only"}


def p4_crosscheck(sizes, other):
    """Differences between two {(engine, layout): bytes} maps over the keys they share, and keys in one only."""
    both = sorted(set(sizes) & set(other))
    diff = [{"engine": e, "layout": l, "sizes_file_bytes": sizes[(e, l)], "timing_bytes": other[(e, l)],
             "rel_diff": (other[(e, l)] - sizes[(e, l)]) / sizes[(e, l)]} for e, l in both if sizes[(e, l)] != other[(e, l)]]
    return {"n_compared": len(both), "n_different": len(diff), "different": diff,
            "only_in_sizes_file": sorted("%s/%s" % k for k in set(sizes) - set(other)),
            "only_in_timing": sorted("%s/%s" % k for k in set(other) - set(sizes))}


def build(rows, policy, agg_sha256, sizes=None, timing_sizes=None):
    policy = check_policy(policy)
    return {"schema": 1, "agg_sha256": agg_sha256, "policy": policy,
            "predictions": judge_all(rows, policy),
            "alternatives": alternatives(rows, policy),
            "sensitivity": sensitivity(rows),
            "descriptive": {"missing": descriptive_missing(rows), "flagged": descriptive_flagged(rows),
                            "P4": None if sizes is None else p4_table(sizes),
                            "P4_crosscheck": None if sizes is None or timing_sizes is None else p4_crosscheck(sizes, timing_sizes)}}


def dumps(obj):
    return json.dumps(obj, indent=1, sort_keys=True) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("agg")
    ap.add_argument("--policy", required=True, help="JSON with the keys %s" % ", ".join(POLICY_CHOICES))
    ap.add_argument("--sizes", default="", help="JSONL for the descriptive P4 table")
    ap.add_argument("--sizes-check", default="", help="timing JSONL whose block size_bytes cross-check --sizes")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    raw = open(a.agg, "rb").read()
    rows = json.loads(raw)
    policy = json.load(open(a.policy))
    sizes = load_sizes(a.sizes) if a.sizes else None
    tsizes = load_sizes(a.sizes_check) if a.sizes_check else None
    with open(a.out, "w") as f:
        f.write(dumps(build(rows, policy, hashlib.sha256(raw).hexdigest(), sizes, tsizes)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
