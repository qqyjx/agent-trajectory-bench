"""Reference digests: the Python implementation of every query over the nested documents of a scale point.

usage: python -m harness.bench.reference --data-root DIR --scales s001,s010,s100 --params P.json --out REF.json
Writes {"<scale>/<query>": digest}. The Python functions stream the documents (one pass, bounded memory).
`harness.bench.readout --reference REF.json` compares every engine result digest with these.
"""
from __future__ import annotations

import argparse
import json
import os

import pyarrow.parquet as pq

from harness.bench.digest import digest
from harness.queries.defs import QUERIES, derive_params, norm_rows


def docs(prep_dir):
    for b in pq.ParquetFile(os.path.join(prep_dir, "nested.parquet")).iter_batches(batch_size=500):
        yield from b.to_pylist()


def reference(prep_dir: str, P: dict, queries=None) -> dict:
    out = {}
    for qid, cls, title, sqlf, pyf in QUERIES:
        if queries and qid not in queries:
            continue
        out[qid] = digest(norm_rows(pyf(docs(prep_dir), P)))
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-root", required=True)
    ap.add_argument("--scales", required=True)
    ap.add_argument("--params", default="")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    res = {}
    for sc in a.scales.split(","):
        prep = os.path.join(a.data_root, sc, "prep")
        P = json.load(open(a.params)) if a.params else derive_params(prep)
        for q, d in reference(prep, P).items():
            res["%s/%s" % (sc, q)] = d
    with open(a.out, "w") as f:
        json.dump(res, f, indent=1, sort_keys=True)
