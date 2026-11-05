"""Size of every engine x layout at full scale, loaded one at a time, plus replica projections.

usage: sizes.py --unified DIR --work DIR --out FILE.jsonl [--engines a,b] [--keep] [--prep-only]
Writes one JSON line per combination (load seconds, size, per-table sizes, peak RSS, version) and removes
the engine files after the size is recorded (unless --keep). Sizes are not timing results. Resumable:
combinations already in the output file are skipped. Run it under `python -m harness.hostguard`.

`project()` turns the lines into projected sizes of a k-fold replica:
  L1, L2:  k x size
  L3:      k x (size - blobs) + blobs      (a replica repeats identical texts; the blob table does not grow)
and the largest k whose engine files plus the prepared layout files fit the directory ceiling
(`prep_scope="all"`: all five prepared files of the replica stay on disk, the conservative count used for the 3090;
`kmax`: the registered cap on k, PREREG section 3).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time

from harness.bench.timing import RssSampler
from harness.engines.prep import prepare

ORDER = [("clickhouse", ["L1", "L2", "L3"]), ("duckdb", ["L1", "L2", "L3"]), ("parquet", ["L1", "L2", "L3"]),
         ("jsonl_zstd", ["L1"]), ("postgres", ["L1", "L2", "L3"]), ("sqlite", ["L1", "L2", "L3"])]


def parquet_sizes(prep: str) -> dict:
    return {f[:-8]: os.path.getsize(os.path.join(prep, f)) for f in os.listdir(prep) if f.endswith(".parquet")}


def layout_files(sz: dict, layout: str) -> dict:
    """Prepared Parquet files a layout is loaded from (bytes)."""
    if layout == "L1":
        return {"nested": sz["nested"]}
    if layout == "L2":
        return {"runs": sz["runs"], "steps_l2": sz["steps_l2"]}
    return {"runs": sz["runs"], "steps_l3": sz["steps_l3"], "blobs": sz["blobs"]}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--unified", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--engines", default="")
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--prep-only", action="store_true")
    a = ap.parse_args(argv)
    from harness.smoke import get_engine
    prep = os.path.join(a.work, "prep")
    done = set()
    if os.path.exists(a.out):
        for l in open(a.out):
            r = json.loads(l)
            done.add((r["record"], r.get("engine"), r.get("layout")))
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    out = open(a.out, "a")
    if ("prep", None, None) not in done:
        t = time.perf_counter()
        info = prepare(a.unified, prep)
        out.write(json.dumps({"record": "prep", "seconds": time.perf_counter() - t, "files": info}) + "\n")
        out.flush()
    if a.prep_only:
        return
    sz = parquet_sizes(prep)
    want = set(a.engines.split(",")) if a.engines else None
    for ename, layouts in ORDER:
        if want and ename not in want:
            continue
        for layout in layouts:
            if ("engine", ename, layout) in done:
                continue
            E = get_engine(ename)
            wd = os.path.join(a.work, "engines", f"{ename}_{layout}")
            eng = E(layout, wd)
            rec = {"record": "engine", "engine": ename, "layout": layout}
            try:
                rs = RssSampler(eng.pids)
                eng.prep_dir = prep
                t = time.perf_counter()
                eng.load(prep)
                rec["load_seconds"] = time.perf_counter() - t
                rec["peak_rss_mb_load"] = rs.peak() / 2 ** 20
                rs.stop()
                if ename == "parquet":
                    rec["size_bytes"] = sum(layout_files(sz, layout).values())
                    rec["table_sizes"] = layout_files(sz, layout)
                else:
                    rec["size_bytes"] = eng.size_bytes()
                    rec["table_sizes"] = eng.table_sizes()
                rec["version"] = eng.version()
                rec["settings_in_force_after_load"] = eng.settings()
                eng.close()
                if not a.keep and ename != "parquet":
                    eng.destroy()
            except Exception as e:
                rec["error"] = ("%s: %s" % (type(e).__name__, e))[:500]
                try:
                    eng.close()
                except Exception:
                    pass
                shutil.rmtree(wd, ignore_errors=True)
            out.write(json.dumps(rec, sort_keys=True) + "\n")
            out.flush()
            print(ename, layout, rec.get("size_bytes"), rec.get("error"), flush=True)


def blobs_bytes(rec: dict) -> int:
    ts = rec.get("table_sizes") or {}
    return int(ts.get("blobs", 0))


def project(path: str, k: int = 3, ceiling_gb: float = 90.0, headroom_gb: float = 10.0, fixed_gb: float = 0.0,
            kmax: int = 4, prep_scope: str = "layout") -> list:
    rows = [json.loads(l) for l in open(path)]
    prep = next(r for r in rows if r["record"] == "prep")
    sz = {n: v["bytes"] for n, v in prep["files"].items()}
    out = []
    for r in rows:
        if r["record"] != "engine" or "error" in r:
            continue
        lay = r["layout"]
        base = r["size_bytes"]
        bl = blobs_bytes(r) if lay == "L3" else 0
        lf = layout_files(sz, lay) if prep_scope == "layout" else dict(sz)  # "all": the five prepared files stay on disk
        lf_blobs = lf.get("blobs", 0)

        def total(kk):
            # the Parquet "engine" is the layout files themselves: count them once
            eng = 0 if r["engine"] == "parquet" else kk * (base - bl) + bl
            files = kk * (sum(lf.values()) - lf_blobs) + lf_blobs
            return eng, files

        e3, f3 = total(k)
        budget = (ceiling_gb - headroom_gb - fixed_gb) * 1e9
        kfit = 0
        for kk in range(1, 200):
            e, f = total(kk)
            if e + f > budget:
                break
            kfit = kk
        e4, f4 = total(kmax)
        out.append({"engine": r["engine"], "layout": lay, "size_bytes_1x": base, "blobs_bytes": bl,
                    "projected_bytes_kx": e3, "k": k, "layout_files_bytes_kx": f3, "largest_k_that_fits": kfit,
                    "k_registered": min(kfit, kmax), "kmax": kmax, "engine_plus_files_bytes_at_kmax": e4 + f4,
                    "blobs_known": lay != "L3" or bl > 0})
    return out


if __name__ == "__main__":
    main()
