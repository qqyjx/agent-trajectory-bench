"""Smoke run on the development subset: load every engine/layout, run every query once, compare results.

usage: smoke.py --unified DIR --work DIR --out FILE.json [--engines a,b,c]

Only the frozen dev runs (harness.ingest.export --dev) are in DIR. Times are single cold-ish runs and
only give an order of magnitude. The reference result of each query is the Python implementation over
the nested documents; every engine/layout must equal it.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import time

import pyarrow.parquet as pq

from harness.engines.prep import prepare
from harness.queries.defs import QUERIES, derive_params, norm_rows

ENGINES = {}


def get_engine(name):
    if name == "duckdb":
        from harness.engines.duck import DuckEngine as E
    elif name == "parquet":
        from harness.engines.duck import ParquetEngine as E
    elif name == "sqlite":
        from harness.engines.sqlite_e import SqliteEngine as E
    elif name == "postgres":
        from harness.engines.pg_e import PgEngine as E
    elif name == "clickhouse":
        from harness.engines.ch_e import ClickHouseEngine as E
    elif name == "jsonl_zstd":
        from harness.engines.jsonl_e import JsonlZstdEngine as E
    else:
        raise KeyError(name)
    return E


def git_info(repo):
    def g(*a):
        return subprocess.run(["git", "-C", repo, *a], capture_output=True, text=True).stdout.strip()
    return {"commit": g("rev-parse", "HEAD"), "branch": g("rev-parse", "--abbrev-ref", "HEAD"),
            "dirty": bool(g("status", "--porcelain", "--untracked-files=no"))}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--unified", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--engines", default="duckdb,parquet,sqlite,postgres,clickhouse,jsonl_zstd")
    ap.add_argument("--layouts", default="L1,L2,L3")
    a = ap.parse_args(argv)
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    prep = os.path.join(a.work, "prep")
    t0 = time.perf_counter()
    prep_info = prepare(a.unified, prep)
    prep_s = time.perf_counter() - t0
    P = derive_params(prep)
    docs = []
    for b in pq.ParquetFile(f"{prep}/nested.parquet").iter_batches(batch_size=500):
        docs += b.to_pylist()
    ref = {}
    for qid, cls, title, sqlf, pyf in QUERIES:
        ref[qid] = norm_rows(pyf(iter(docs), P))
    out = {"machine": socket.gethostname(), "platform": platform.platform(), "git": git_info(repo),
           "n_runs": len(docs), "n_steps": sum(len(d["steps"]) for d in docs), "prep_seconds": prep_s,
           "prep_files": prep_info, "params": {"run": P["run"], "n_runs_param": len(P["runs"]), "src": P["src"],
                                                 "obs_chars": len(P["obs"]), "task": P.get("task")},
           "reference_rows": {q: len(r) for q, r in ref.items()}, "engines": {}}
    for ename in a.engines.split(","):
        E = get_engine(ename)
        for layout in a.layouts.split(","):
            if ename == "jsonl_zstd" and layout != "L1":
                continue
            key = f"{ename}/{layout}"
            wd = os.path.join(a.work, "engines")
            rec = {"queries": {}}
            try:
                eng = E(layout, wd)
                eng.timed_load(prep)
                rec["load_seconds"] = eng.load_seconds
                rec["size_bytes"] = eng.size_bytes()
                for qid, cls, title, sqlf, pyf in QUERIES:
                    q = {"class": cls}
                    try:
                        t = time.perf_counter()
                        rows = norm_rows(pyf(eng.docs(), P)) if not eng.supports_sql else norm_rows(eng.query(sqlf(eng.dialect, P)))
                        q["seconds"] = time.perf_counter() - t
                        q["rows"] = len(rows)
                        q["agree"] = rows == ref[qid]
                        if not q["agree"]:
                            q["first_diff"] = next(((i, str(x)[:120], str(y)[:120]) for i, (x, y) in enumerate(zip(rows, ref[qid])) if x != y),
                                                   ("len", len(rows), len(ref[qid])))
                    except Exception as e:  # keep going: the report lists failures
                        q["error"] = ("%s: %s" % (type(e).__name__, e))[:300]
                        q["agree"] = False
                    rec["queries"][qid] = q
                eng.close()
            except Exception as e:
                rec["error"] = ("%s: %s" % (type(e).__name__, e))[:500]
            out["engines"][key] = rec
            print(key, rec.get("error") or "loaded %.1fs %.1f MB agree %d/%d" % (
                rec["load_seconds"], rec["size_bytes"] / 1e6, sum(1 for q in rec["queries"].values() if q["agree"]), len(rec["queries"])),
                flush=True)
    json.dump(out, open(a.out, "w"), indent=1, sort_keys=True, default=str)


if __name__ == "__main__":
    main()
