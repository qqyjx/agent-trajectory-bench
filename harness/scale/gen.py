"""Scale points: deterministic subsets (1%, 10%, 100%) per source and k-fold replicas of the merged corpus.

Selection (subsets): a run is in the subset of fraction f when
    frac(run_id) = int(sha256(SALT + run_id)[:8]) / 2^64  <  f
so the 1% subset is contained in the 10% subset, which is contained in the 100% subset. Development
runs (data/splits/dev_runs.json) are excluded by default: the scale points are built from the reserved
runs only, so tuning on the development subset never touches a measured run.

Replica: for j = 0..k-1 every run of the merged corpus is written again with run_id rewritten to
`<run_id>#r<j>` (j = 0 keeps the original id). Content (text, tool calls, outcome) is identical, so
duplicated text is exactly the case content-addressed storage removes; this is stated in the manifest.

Output: OUT/<name>/unified/<source>/part-*.parquet (same schema as harness.ingest.export) and
OUT/<name>/manifest.json with counts, id-list hash and the SHA-256 of every output file.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from harness.ingest.export import SCHEMA

SALT = "ICDE2027-5/scale-v1/"


def frac(run_id: str) -> float:
    h = hashlib.sha256((SALT + run_id).encode("utf-8")).digest()
    return int.from_bytes(h[:8], "big") / 2.0 ** 64


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 22), b""):
            h.update(b)
    return h.hexdigest()


def _source_files(unified: str, source: str) -> list:
    d = os.path.join(unified, source)
    return sorted(os.path.join(d, f) for f in os.listdir(d) if f.startswith("part-") and f.endswith(".parquet"))


def _rewrite_ids(tbl: pa.Table, suffix: str) -> pa.Table:
    if not suffix:
        return tbl
    idx = tbl.schema.get_field_index("run_id")
    return tbl.set_column(idx, "run_id", pc.binary_join_element_wise(tbl["run_id"], pa.scalar(suffix), ""))


def generate(unified: str, out_dir: str, name: str, fraction: float = 1.0, replicas: int = 1,
             exclude: set = None, sources=None, batch: int = 200, shard_runs: int = 20000) -> dict:
    """Write one scale point. `exclude`: run ids to leave out (the development runs)."""
    exclude = exclude or set()
    srcs = sources or sorted(d for d in os.listdir(unified) if os.path.isdir(os.path.join(unified, d)))
    root = os.path.join(out_dir, name)
    man = {"name": name, "fraction": fraction, "replicas": replicas, "salt": SALT, "source_dir": unified,
           "excluded_runs": len(exclude), "sources": {}, "note": (
               "selection: frac(run_id) < fraction; replica j rewrites run_id to run_id#r<j> (j=0 keeps the id); "
               "replicas repeat identical content")}
    ids_all = hashlib.sha256()
    for s in srcs:
        sd = os.path.join(root, "unified", s)
        os.makedirs(sd, exist_ok=True)
        for f in os.listdir(sd):
            os.remove(os.path.join(sd, f))
        writer, shard, in_shard = None, 0, 0
        n_runs = n_steps = 0
        ids = hashlib.sha256()
        for j in range(replicas):
            suffix = "" if j == 0 else "#r%d" % j
            for f in _source_files(unified, s):
                for rb in pq.ParquetFile(f).iter_batches(batch_size=batch):
                    tbl = pa.Table.from_batches([rb])
                    rid = tbl["run_id"].to_pylist()
                    keep = [i for i, r in enumerate(rid) if r not in exclude and (fraction >= 1.0 or frac(r) < fraction)]
                    if not keep:
                        continue
                    tbl = tbl.take(pa.array(keep))
                    tbl = _rewrite_ids(tbl, suffix)
                    for r in tbl["run_id"].to_pylist():
                        ids.update(r.encode() + b"\n")
                    n_runs += tbl.num_rows
                    n_steps += sum(tbl["n_steps"].to_pylist())
                    if writer is None:
                        writer = pq.ParquetWriter(os.path.join(sd, "part-%04d.parquet" % shard), SCHEMA,
                                                  compression="zstd", compression_level=3)
                    writer.write_table(tbl.cast(SCHEMA), row_group_size=batch)
                    in_shard += tbl.num_rows
                    if in_shard >= shard_runs:
                        writer.close()
                        writer, shard, in_shard = None, shard + 1, 0
        if writer is not None:
            writer.close()
        files = sorted(os.listdir(sd))
        man["sources"][s] = {"runs": n_runs, "steps": n_steps, "ids_sha256": ids.hexdigest(),
                             "files": {fn: {"bytes": os.path.getsize(os.path.join(sd, fn)),
                                            "sha256": sha256_file(os.path.join(sd, fn))} for fn in files}}
        ids_all.update(ids.digest())
    man["runs"] = sum(v["runs"] for v in man["sources"].values())
    man["steps"] = sum(v["steps"] for v in man["sources"].values())
    man["ids_sha256"] = ids_all.hexdigest()
    man["bytes"] = sum(f["bytes"] for v in man["sources"].values() for f in v["files"].values())
    json.dump(man, open(os.path.join(root, "manifest.json"), "w"), indent=1, sort_keys=True)
    return man


def dev_ids(path: str) -> set:
    d = json.load(open(path))
    return {r for v in d["sources"].values() for r in v["dev"]}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("unified")
    ap.add_argument("out")
    ap.add_argument("--dev", default="data/splits/dev_runs.json")
    ap.add_argument("--include-dev", action="store_true")
    ap.add_argument("--points", default="s001:0.01,s010:0.1,s100:1.0", help="name:fraction list")
    ap.add_argument("--replica", type=int, default=0, help="also write a k-fold replica of the 100%% point")
    a = ap.parse_args()
    ex = set() if a.include_dev else dev_ids(a.dev)
    for item in a.points.split(","):
        n, f = item.split(":")
        m = generate(a.unified, a.out, n, float(f), 1, ex)
        print(n, m["runs"], m["steps"], m["bytes"], m["ids_sha256"][:16], flush=True)
    if a.replica:
        m = generate(a.unified, a.out, "x%d" % a.replica, 1.0, a.replica, ex)
        print("x%d" % a.replica, m["runs"], m["steps"], m["bytes"], m["ids_sha256"][:16], flush=True)
