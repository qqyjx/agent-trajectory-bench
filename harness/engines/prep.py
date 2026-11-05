"""Prepare the physical layouts as Parquet files from the unified nested Parquet.

L1  nested         : nested.parquet (one list<struct> column `steps` per run)
L2  normalized     : runs.parquet, steps_l2.parquet (text inline)
L3  normalized+CAS : runs.parquet, steps_l3.parquet (text_hash), blobs.parquet (distinct texts)
"""
from __future__ import annotations

import glob
import os

import duckdb

from . import settings

RUN_COLS = "run_id, source, agent_type, framework, model, task_id, resolved, reward, status, meta_json, n_steps, n_tool_calls"


def prepare(unified_dir: str, out_dir: str, sources=None, compression: str = "zstd") -> dict:
    """Write the five prepared files. `compression`: zstd (registered), snappy or none (ablation X3, Parquet only)."""
    codec = {"zstd": "ZSTD", "snappy": "SNAPPY", "none": "UNCOMPRESSED"}[compression.lower()]
    os.makedirs(out_dir, exist_ok=True)
    srcs = sources or sorted(d for d in os.listdir(unified_dir) if os.path.isdir(os.path.join(unified_dir, d)))
    files = [f for s in srcs for f in sorted(glob.glob(f"{unified_dir}/{s}/part-*.parquet"))]
    lst = "[" + ",".join("'%s'" % f for f in files) + "]"
    con = duckdb.connect()
    con.execute("SET threads=%s; SET memory_limit='%s'" % (settings.threads(), settings.duckdb_memory_limit()))
    con.execute("SET temp_directory='%s'" % os.path.join(out_dir, "duckdb_tmp"))
    con.execute(f"CREATE VIEW nested AS SELECT * FROM read_parquet({lst})")
    con.execute("CREATE VIEW s0 AS SELECT run_id, unnest(steps) AS s FROM nested")
    cp = f"FORMAT PARQUET, COMPRESSION {codec}, ROW_GROUP_SIZE 100000"
    con.execute(f"COPY (SELECT {RUN_COLS} FROM nested ORDER BY run_id) TO '{out_dir}/runs.parquet' ({cp})")
    cols = ("run_id, s.step_idx AS step_idx, s.role AS role, s.kind AS kind, s.tool_name AS tool_name, "
            "s.tool_args AS tool_args, length(s.text) AS text_len")
    con.execute(f"COPY (SELECT {cols}, s.text AS text FROM s0 ORDER BY run_id, s.step_idx) TO '{out_dir}/steps_l2.parquet' ({cp})")
    con.execute(f"COPY (SELECT {cols}, sha256(s.text) AS text_hash FROM s0 ORDER BY run_id, s.step_idx) TO '{out_dir}/steps_l3.parquet' ({cp})")
    con.execute(f"COPY (SELECT sha256(s.text) AS text_hash, any_value(s.text) AS text FROM s0 WHERE s.text IS NOT NULL "
                f"GROUP BY 1 ORDER BY 1) TO '{out_dir}/blobs.parquet' ({cp})")
    con.execute(f"COPY (SELECT * FROM nested ORDER BY run_id) TO '{out_dir}/nested.parquet' "
                f"(FORMAT PARQUET, COMPRESSION {codec}, ROW_GROUP_SIZE 1000)")
    info = {}
    for f in ("runs", "steps_l2", "steps_l3", "blobs", "nested"):
        p = f"{out_dir}/{f}.parquet"
        info[f] = {"bytes": os.path.getsize(p), "rows": con.execute(f"select count(*) from read_parquet('{p}')").fetchone()[0]}
    return info


if __name__ == "__main__":
    import argparse
    import json
    ap = argparse.ArgumentParser(description="prepare the Parquet files of a scale point: prep UNIFIED OUT [--compression zstd|snappy|none]")
    ap.add_argument("unified")
    ap.add_argument("out")
    ap.add_argument("--compression", default="zstd", choices=["zstd", "snappy", "none"])
    a = ap.parse_args()
    print(json.dumps(prepare(a.unified, a.out, compression=a.compression), sort_keys=True))
