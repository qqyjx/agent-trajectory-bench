"""Readout of a timing JSONL: median, min and max of the timed runs per cell, with the checks of PREREG v1 section 6.

usage: python -m harness.bench.readout OUT.jsonl [--reference REF.json] [--allow-incomplete] [--json AGG.json]

Checks (each stops with SystemExit):
 - duplicates: two query records with the same (engine, layout, variant, scale, query, round, attempt, run index);
 - completeness: every block of the plan in the env record has a finished ("done") attempt, and every query of
   it has the runs 0..warm+timed, or ends early with a timeout or an error. `--allow-incomplete` lists the
   missing cells and goes on (never in a registered run: the env record has `prereg_merged`);
 - digests: with --reference (a JSON object "scale/query" -> digest from `harness.bench.reference`) a cell
   whose digest differs from the Python reference gets status "wrong_result" and no timing; a registered run
   needs the reference.
Per block the last "done" attempt counts. Attempts that failed (killed by the guard, errors) are ignored; a
block whose last done attempt still exceeds the interference thresholds is marked `interference_flagged`.
Cells pool the rounds (a development run may have several; a registered run has one).
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys

from harness.bench import interference, schedule


class ReadoutError(SystemExit):
    pass


def _load(path):
    try:
        return schedule.read_records(path)
    except ValueError as e:
        raise ReadoutError(str(e))


def final_attempts(records):
    """{Key: Attempt} the last done attempt of each block; and {Key: [all attempts]}."""
    st = schedule.scan_output(records)
    return {k: [a for a in atts if a.done][-1] for k, atts in st.items() if any(a.done for a in atts)}, st


def readout(path, reference=None, allow_incomplete=False):
    records = _load(path)
    envs = [r for r in records if r.get("record") == "env"]
    if not envs:
        raise ReadoutError("%s has no env record" % path)
    env = envs[0]
    registered = bool(env.get("prereg_merged"))
    if registered and allow_incomplete:
        raise ReadoutError("--allow-incomplete is not allowed for a registered run")
    if registered and reference is None:
        raise ReadoutError("a registered run needs --reference (the Python reference digests)")
    # duplicates
    seen = {}
    for r in records:
        if r.get("record") != "query":
            continue
        k = (r["engine"], r["layout"], r.get("variant"), r["scale"], r["query_id"], r.get("round", 1), r.get("attempt", 1), r["run_index"])
        if k in seen:
            raise ReadoutError("duplicate query record %s" % (k,))
        seen[k] = r
    final, state = final_attempts(records)
    # completeness
    plan = [schedule.Key(p["engine"], p["layout"], p.get("variant"), p["scale"], p.get("round", 1)) for p in env["plan"]] \
        if env.get("plan") else sorted(final)
    n_runs = 1 + env["warm"] + env["timed"]
    qids = env.get("queries") or sorted({r["query_id"] for r in records if r.get("record") == "query"})
    by_cell = {}
    for r in records:
        if r.get("record") == "query":
            by_cell.setdefault((schedule.key_of(r), r.get("attempt", 1), r["query_id"]), []).append(r)
    missing = []
    for k in plan:
        if k not in final:
            missing.append((k, "block", "no finished attempt"))
            continue
        att = final[k].n
        for q in qids:
            rs = sorted(by_cell.get((k, att, q), []), key=lambda r: r["run_index"])
            idx = [r["run_index"] for r in rs]
            if idx == list(range(n_runs)):
                continue
            if rs and rs[-1]["status"] in ("timeout", "error") and idx == list(range(len(rs))):
                continue
            missing.append((k, q, "runs %s of %d" % (idx, n_runs)))
    if missing and not allow_incomplete:
        raise ReadoutError("incomplete: %d missing cells, first %s (use --allow-incomplete for a development run)" % (
            len(missing), missing[:3]))
    thr = (env.get("max_foreign_io_mbps"), env.get("max_foreign_cpu_cores"))
    rows = []
    cells = {}
    for (k, att, q), rs in by_cell.items():
        if k in final and final[k].n == att:
            cells.setdefault((k.engine, k.layout, k.variant, k.scale, q), []).append((k, rs))
    for ck, parts in sorted(cells.items(), key=lambda kv: tuple(str(x) for x in kv[0])):
        rs = [r for _, p in parts for r in p]
        timed = [r["wall_ms"] for r in rs if r["kind"] == "timed" and r["status"] == "ok"]
        colds = [r["wall_ms"] for r in rs if r["kind"] == "cold"]
        status = "timeout" if any(r["status"] == "timeout" for r in rs) else ("error" if any(r["status"] == "error" for r in rs) else "ok")
        wrong = False
        if reference is not None and status == "ok":
            want = reference.get("%s/%s" % (ck[3], ck[4]))
            digests = {r.get("digest") for r in rs if r["status"] == "ok"}
            if want is None:
                raise ReadoutError("reference has no digest for %s/%s" % (ck[3], ck[4]))
            wrong = digests != {want}
            if wrong:
                status = "wrong_result"
        flagged = any(interference.invalid_reasons(final[k].after, *thr) for k, _ in parts)
        use = [] if wrong else timed
        rows.append({"engine": ck[0], "layout": ck[1], "variant": ck[2], "scale": ck[3], "query": ck[4], "status": status,
                     "cold_ms": statistics.median(colds) if colds else None,
                     "median_ms": statistics.median(use) if use else None, "min_ms": min(use) if use else None,
                     "max_ms": max(use) if use else None, "n_timed": len(use),
                     "peak_rss_mb": max(r["peak_rss_mb"] for r in rs), "interference_flagged": flagged,
                     "attempt": final[parts[0][0]].n})
    return rows


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("path")
    ap.add_argument("--reference", default="")
    ap.add_argument("--allow-incomplete", action="store_true")
    ap.add_argument("--json", default="")
    a = ap.parse_args()
    ref = json.load(open(a.reference)) if a.reference else None
    out = readout(a.path, ref, a.allow_incomplete)
    if a.json:
        with open(a.json, "w") as f:
            json.dump(out, f, indent=1, sort_keys=True)
    print("%d cells" % len(out), file=sys.stderr)
