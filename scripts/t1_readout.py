#!/usr/bin/env python3
"""Readout of check T1 (docs/prereg/CHECK_T1_THREADS.md).

usage: t1_readout.py --predictions results/v1/predictions.json --k3 results/t1/timing_t1_k3.jsonl \
           --k1 results/t1/timing_t1_k1.jsonl --reference docs/records/readout_20261029/reference_merged.json \
           --out results/t1/t1_readout.json --macros results/t1/t1_macros.tex [--verify]

Reads only the T1 records, predictions.json (the units, `num.ms`, `need`) and the reference digests (the Python
reference results of the queries, used for the digest check of the registered run; they hold no timing).

Statistic: r_k = num.ms / median of the 5 timed runs of the column cell at k threads.
Reading (k = 3 only), per prediction P1 (need 6 of 8) and P7 (need 2 of 3):
  n of N units with r_3 >= 5. If n >= need: "matched" (attribute the speed-up to the column engines at matched
  parallelism). Otherwise "as_configured" (attribute it to the engines as configured, 16 threads; report n of N).
Units without a result (block not run, timeout, error, wrong result, incomplete) are not met, as POLICY.json
(`undetermined: fail`) rules for the registered readout; the denominator stays. `reading_if_open_met` says what
the reading would be if every open unit were met, so a reader sees when the reading depends on open units.
k = 1 is reported in the same table (counts only, no reading).
Blocks flagged by the interference rule stay in the numbers and are listed (`flagged` policy "include" of the registered readout).
Output has no timestamp: the same inputs give the same bytes.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import t1_units  # noqa: E402
from harness.bench import interference, schedule  # noqa: E402


def _gen_macros():
    spec = importlib.util.spec_from_file_location("gen_macros", os.path.join(HERE, "gen_macros.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class T1Error(SystemExit):
    pass


def read_run(path, threads, reference):
    """{"blocks": {(engine, layout): info}, "cells": {(engine, layout, query): cell}, "stops": [...]} of one k file.
    A missing file is a run with no block done."""
    records = schedule.read_records(path) if path and os.path.exists(path) else []
    metas = [r for r in records if r.get("record") == "t1_meta"]
    envs = [r for r in records if r.get("record") == "env"]
    for r in records:
        if r.get("record") in ("block", "query", "t1_precheck", "t1_stop", "env") and r.get("threads") != threads:
            raise T1Error("%s: record %s has threads=%r, expected %d" % (path, r.get("record"), r.get("threads"), threads))
    if metas and metas[0].get("threads") != threads:
        raise T1Error("%s: t1_meta says threads=%r, expected %d" % (path, metas[0].get("threads"), threads))
    env = envs[0] if envs else {}
    n_runs = 1 + env.get("warm", 1) + env.get("timed", 5)
    thr = (env.get("max_foreign_io_mbps", 20.0), env.get("max_foreign_cpu_cores", 4.0))
    seen = set()
    for r in records:
        if r.get("record") == "query":
            k = (r["engine"], r["layout"], r.get("variant"), r["scale"], r["query_id"], r.get("round", 1), r.get("attempt", 1), r["run_index"])
            if k in seen:
                raise T1Error("%s: duplicate query record %s" % (path, k))
            seen.add(k)
    from harness.bench.readout import final_attempts
    final, state = final_attempts(records)
    by_cell = {}
    for r in records:
        if r.get("record") == "query":
            by_cell.setdefault((schedule.key_of(r), r.get("attempt", 1), r["query_id"]), []).append(r)
    invalid = {(r["engine"], r["layout"]): r for r in records if r.get("record") == "block_invalid"}
    blocks, cells = {}, {}
    for key, att in final.items():
        reasons = interference.invalid_reasons(att.after, *thr)
        blocks[(key.engine, key.layout)] = {
            "attempt": att.n, "flagged": bool(reasons), "flag_reasons": reasons,
            "first_attempt_invalid": (key.engine, key.layout) in invalid,
            "foreign_cpu_cores_node0": att.after.get("foreign_cpu_cores_node0"), "foreign_io_mbps": att.after.get("foreign_io_mbps")}
    for (key, att, q), rs in by_cell.items():
        if (key.engine, key.layout) not in blocks or final[key].n != att:
            continue
        rs = sorted(rs, key=lambda r: r["run_index"])
        idx = [r["run_index"] for r in rs]
        timed = [r["wall_ms"] for r in rs if r["kind"] == "timed" and r["status"] == "ok"]
        bad = next((r["status"] for r in rs if r["status"] != "ok"), None)
        if bad:
            status = bad
        elif idx != list(range(n_runs)):
            status = "incomplete"
        else:
            status = "ok"
            want = reference.get("%s/%s" % (key.scale, q))
            if want is None:
                raise T1Error("the reference has no digest for %s/%s" % (key.scale, q))
            if {r.get("digest") for r in rs} != {want}:
                status = "wrong_result"
        cells[(key.engine, key.layout, q)] = {"status": status, "median_ms": statistics.median(timed) if status == "ok" else None,
                                              "min_ms": min(timed) if status == "ok" else None,
                                              "max_ms": max(timed) if status == "ok" else None,
                                              "cold_ms": next((r["wall_ms"] for r in rs if r["kind"] == "cold"), None)}
    stops = [{k: r.get(k) for k in ("engine", "layout", "reason")} for r in records if r.get("record") == "t1_stop"]
    return {"blocks": blocks, "cells": cells, "stops": stops, "started": bool(envs)}


def unit_result(u, run):
    blk = run["blocks"].get((u["engine"], u["layout"]))
    if blk is None:
        return {"status": "not_run", "median_ms": None, "ratio": None, "met": False, "flagged": None}
    c = run["cells"].get((u["engine"], u["layout"], u["query"]))
    if c is None:
        return {"status": "not_run", "median_ms": None, "ratio": None, "met": False, "flagged": blk["flagged"]}
    ratio = u["num_ms"] / c["median_ms"] if c["status"] == "ok" else None
    return {"status": c["status"], "median_ms": c["median_ms"], "min_ms": c["min_ms"], "max_ms": c["max_ms"],
            "cold_ms": c["cold_ms"], "ratio": ratio, "met": ratio is not None and ratio >= t1_units.THRESHOLD,
            "flagged": blk["flagged"]}


def reading(units, results):
    out = {}
    for p in t1_units.PREDICTIONS:
        us = [(u, r) for u, r in zip(units, results) if u["prediction"] == p]
        need, n = us[0][0]["need"], us[0][0]["of"]
        met = sum(r["met"] for _, r in us)
        open_ = sum(1 for _, r in us if r["ratio"] is None)
        out[p] = {"need": need, "of": n, "n_met": met, "n_not_met": sum(1 for _, r in us if r["ratio"] is not None and not r["met"]),
                  "n_not_run": sum(1 for _, r in us if r["status"] == "not_run"),
                  "n_no_result": sum(1 for _, r in us if r["status"] != "not_run" and r["ratio"] is None),
                  "reading": "matched" if met >= need else "as_configured",
                  "reading_if_open_met": "matched" if met + open_ >= need else "as_configured"}
    return out


def build(predictions, k3, k1, reference, reference_path):
    units = t1_units.load_units(predictions)
    runs = {3: read_run(k3, 3, reference), 1: read_run(k1, 1, reference)}
    table = []
    res = {k: [unit_result(u, runs[k]) for u in units] for k in runs}
    for i, u in enumerate(units):
        table.append({**u, "k3": res[3][i], "k1": res[1][i]})
    rd = {k: reading(units, res[k]) for k in runs}
    return {"schema": 1, "threshold": t1_units.THRESHOLD, "scale": t1_units.SCALE,
            "inputs": {"predictions_sha256": t1_units.sha256_file(predictions),
                       "k3_sha256": t1_units.sha256_file(k3) if k3 and os.path.exists(k3) else None,
                       "k1_sha256": t1_units.sha256_file(k1) if k1 and os.path.exists(k1) else None,
                       "reference_sha256": t1_units.sha256_file(reference_path)},
            "units": table,
            "reading_k3": rd[3], "counts_k1": rd[1],
            "blocks": {str(k): {"%s/%s" % b: v for b, v in runs[k]["blocks"].items()} for k in runs},
            "stops": {str(k): runs[k]["stops"] for k in runs}}



def macros(out):
    gm = _gen_macros()
    m = gm.Macros()

    def add(name, value):
        # gen_macros.Macros.add needs a source; every T1 macro comes from the readout of this script.
        m.add(name, value, "results/t1/t1_readout.json")
    for u in out["units"]:
        base = "tOne" + gm.word(u["prediction"]) + gm.word(u["unit"])
        add(base + "NumMs", gm.fmt_ms(u["num_ms"]))
        add(base + "RegisteredRatio", gm.fmt_ratio(u["registered_ratio"]))
        for k in ("3", "1"):
            r = u["k" + k]
            kw = gm.word("k" + k)
            add(base + kw + "Ms", gm.fmt_ms(r["median_ms"]))
            add(base + kw + "Ratio", gm.fmt_ratio(r["ratio"]))
            add(base + kw + "Status", r["status"].replace("_", " "))
            add(base + kw + "Met", "n/a" if r["ratio"] is None else ("yes" if r["met"] else "no"))
    for p in t1_units.PREDICTIONS:
        r = out["reading_k3"][p]
        base = "tOne" + gm.word(p)
        add(base + "KThreeNMet", r["n_met"])
        add(base + "KThreeNUnits", r["of"])
        add(base + "KThreeNeed", "%d of %d" % (r["need"], r["of"]))
        add(base + "KThreeNotRun", r["n_not_run"])
        add(base + "KThreeNoResult", r["n_no_result"])
        add(base + "KThreeReading", r["reading"].replace("_", " "))
        add(base + "KThreeReadingIfOpenMet", r["reading_if_open_met"].replace("_", " "))
        c = out["counts_k1"][p]
        add(base + "KOneNMet", c["n_met"])
        add(base + "KOneNUnits", c["of"])
        add(base + "KOneNotRun", c["n_not_run"])
    add("tOneFlaggedBlocks", sum(1 for k in out["blocks"] for b in out["blocks"][k].values() if b["flagged"]))
    text = m.text().replace("Generated by scripts/gen_macros.py from results/v1/agg.json and results/v1/predictions.json.",
                            "Generated by scripts/t1_readout.py from the T1 timing records and results/v1/predictions.json.")
    text = text.replace("Do not edit. Check with: python scripts/gen_macros.py AGG PRED --out paper/macros.tex --verify",
                        "Do not edit. Check with: python scripts/t1_readout.py ... --verify")
    return text


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--predictions", required=True)
    ap.add_argument("--k3", required=True)
    ap.add_argument("--k1", required=True)
    ap.add_argument("--reference", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--macros", required=True)
    ap.add_argument("--verify", action="store_true", help="compare with the files at --out and --macros instead of writing")
    a = ap.parse_args(argv)
    ref = json.load(open(a.reference))
    out = build(a.predictions, a.k3, a.k1, ref, a.reference)
    text = json.dumps(out, indent=1, sort_keys=True) + "\n"
    mac = macros(out)
    if a.verify:
        same = open(a.out).read() == text and open(a.macros).read() == mac
        print("verify: %s" % ("identical" if same else "DIFFERENT"))
        return 0 if same else 1
    with open(a.out, "w") as f:
        f.write(text)
    with open(a.macros, "w") as f:
        f.write(mac)
    for k, name in (("reading_k3", "k=3"), ("counts_k1", "k=1")):
        for p, r in out[k].items():
            print("%s %s: %d of %d units >= %g (need %d); not run %d, no result %d%s" % (
                name, p, r["n_met"], r["of"], t1_units.THRESHOLD, r["need"], r["n_not_run"], r["n_no_result"],
                "; reading %s (if open units met: %s)" % (r["reading"], r["reading_if_open_met"]) if k == "reading_k3" else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
