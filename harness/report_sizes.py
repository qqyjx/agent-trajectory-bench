"""Markdown size table from sizes jsonl files: 1x size, load time, k-fold projection, largest k that fits.

usage: report_sizes.py [--ceiling-gb 400] [--headroom-gb 20] [--fixed-gb G] [--kmax 4] [--scope all] FILE.jsonl ...
`fixed-gb`: bytes that stay on disk during a block besides the replica (raw sources, unified data, scale points,
environment, engine binaries). `k_registered` = min(largest k that fits, kmax) (PREREG section 3).
"""
import argparse
import json
import os
import tempfile

from harness.sizes import project

GB = 1e9


def main(argv=None, out=print):
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--ceiling-gb", type=float, default=400.0)
    ap.add_argument("--headroom-gb", type=float, default=20.0)
    ap.add_argument("--fixed-gb", type=float, default=0.0)
    ap.add_argument("--kmax", type=int, default=4)
    ap.add_argument("--scope", default="all")
    a = ap.parse_args(argv)
    lines = []
    for p in a.paths:
        lines += [json.loads(l) for l in open(p)]
    seen, kept = set(), []
    for r in lines:
        key = (r["record"], r.get("engine"), r.get("layout"))
        if key in seen or ("error" in r and r["record"] == "engine"):
            continue
        seen.add(key)
        kept.append(r)
    with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as f:
        f.write("\n".join(json.dumps(r) for r in kept) + "\n")
    try:
        proj = {(r["engine"], r["layout"]): r for r in project(f.name, a.kmax, a.ceiling_gb, a.headroom_gb, a.fixed_gb,
                                                               a.kmax, a.scope)}
    finally:
        os.unlink(f.name)
    eng = {(r["engine"], r["layout"]): r for r in kept if r["record"] == "engine"}
    out("| engine | layout | size at 100%% (GB) | load (s) | peak RSS during load (GB) | engine + prepared files at %dx (GB) "
        "| largest k that fits %d GB | registered k |" % (a.kmax, a.ceiling_gb))
    out("|---|---|---|---|---|---|---|---|")
    for key in [(e, l) for e in ("clickhouse", "duckdb", "parquet", "jsonl_zstd", "postgres", "sqlite") for l in ("L1", "L2", "L3")]:
        if key not in eng:
            continue
        r, pr = eng[key], proj[key]
        note = "" if pr["blobs_known"] else " (blob size unknown)"
        out("| %s | %s | %.1f | %.0f | %.1f | %.1f%s | %d | %d |" % (
            key[0], key[1], r["size_bytes"] / GB, r["load_seconds"], r.get("peak_rss_mb_load", 0) / 1024,
            pr["engine_plus_files_bytes_at_kmax"] / GB, note, pr["largest_k_that_fits"], pr["k_registered"]))


if __name__ == "__main__":
    main()
