"""Convert sources to unified nested Parquet and count runs, steps and bytes.

usage: export.py SOURCE OUT_DIR [--dev DEV_JSON]
 - without --dev: all runs of the source (full corpus; used for statistics and later scale points)
 - with --dev: only the frozen development runs of the source
Output: OUT_DIR/<source>/part-NNNN.parquet and OUT_DIR/<source>/stats.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys

import pyarrow as pa
import pyarrow.parquet as pq

from .common import dumps
from .sources import DATA_ROOT, SOURCES, iter_source

STEP_TYPE = pa.struct([("step_idx", pa.int32()), ("role", pa.string()), ("kind", pa.string()),
                       ("text", pa.string()), ("tool_name", pa.string()), ("tool_args", pa.string())])
SCHEMA = pa.schema([("run_id", pa.string()), ("source", pa.string()), ("agent_type", pa.string()),
                    ("framework", pa.string()), ("model", pa.string()), ("task_id", pa.string()),
                    ("resolved", pa.int8()), ("reward", pa.float64()), ("status", pa.string()),
                    ("meta_json", pa.string()), ("n_steps", pa.int32()), ("n_tool_calls", pa.int32()),
                    ("steps", pa.list_(STEP_TYPE))])


def run_to_row(r: dict) -> dict:
    row = dict(r)
    row["n_steps"] = len(r["steps"])
    row["n_tool_calls"] = sum(1 for s in r["steps"] if s["kind"] == "tool_call")
    return row


def export(source: str, out_dir: str, keys=None, shard_runs: int = 20000, batch: int = 500, root: str = DATA_ROOT) -> dict:
    d = os.path.join(out_dir, source)
    os.makedirs(d, exist_ok=True)
    for f in os.listdir(d):
        os.remove(os.path.join(d, f))
    st = {"source": source, "runs": 0, "steps": 0, "tool_calls": 0, "text_bytes": 0, "tool_args_bytes": 0,
          "json_bytes": 0, "kinds": {}, "roles": {}}
    shard, writer, in_shard, buf = 0, None, 0, []

    def flush():
        nonlocal writer, shard, in_shard, buf
        if not buf:
            return
        if writer is None:
            writer = pq.ParquetWriter(os.path.join(d, "part-%04d.parquet" % shard), SCHEMA, compression="zstd",
                                      compression_level=3)
        writer.write_table(pa.Table.from_pylist(buf, schema=SCHEMA), row_group_size=batch)
        in_shard += len(buf)
        buf = []
        if in_shard >= shard_runs:
            writer.close()
            writer, shard, in_shard = None, shard + 1, 0

    for r in iter_source(source, keys, root):
        row = run_to_row(r)
        st["runs"] += 1
        st["steps"] += row["n_steps"]
        st["tool_calls"] += row["n_tool_calls"]
        for s in r["steps"]:
            st["text_bytes"] += len((s["text"] or "").encode("utf-8"))
            st["tool_args_bytes"] += len((s["tool_args"] or "").encode("utf-8"))
            st["kinds"][s["kind"]] = st["kinds"].get(s["kind"], 0) + 1
            st["roles"][s["role"]] = st["roles"].get(s["role"], 0) + 1
        st["json_bytes"] += len(dumps(r).encode("utf-8"))
        buf.append(row)
        if len(buf) >= batch:
            flush()
    flush()
    if writer is not None:
        writer.close()
    st["parquet_bytes"] = sum(os.path.getsize(os.path.join(d, f)) for f in os.listdir(d) if f.endswith(".parquet"))
    json.dump(st, open(os.path.join(d, "stats.json"), "w"), indent=1, sort_keys=True)
    return st


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("source")
    ap.add_argument("out_dir")
    ap.add_argument("--dev")
    a = ap.parse_args()
    keys = None
    if a.dev:
        keys = set(json.load(open(a.dev))["sources"][a.source]["dev"])
    print(json.dumps(export(a.source, a.out_dir, keys), sort_keys=True))
