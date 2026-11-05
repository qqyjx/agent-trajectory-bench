import json
import os

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from harness.ingest.export import SCHEMA, run_to_row
from harness.scale.gen import frac, generate
from tests.test_engines import corpus


@pytest.fixture(scope="module")
def unified(tmp_path_factory):
    root = tmp_path_factory.mktemp("sc")
    # a larger synthetic corpus: 600 runs in 2 sources, ids unique
    base = corpus()
    for src in ("a_src", "b_src"):
        d = root / "unified" / src
        d.mkdir(parents=True)
        rows = []
        for k in range(300):
            r = dict(base[k % len(base)])
            r = {**r, "run_id": "%s:%04d" % (src, k), "source": src}
            rows.append(run_to_row(r))
        pq.write_table(pa.Table.from_pylist(rows, schema=SCHEMA), d / "part-0000.parquet")
    return str(root / "unified"), root


def ids_of(out, name):
    ids = []
    d = os.path.join(out, name, "unified")
    for s in sorted(os.listdir(d)):
        for f in sorted(os.listdir(os.path.join(d, s))):
            ids += pq.read_table(os.path.join(d, s, f), columns=["run_id"])["run_id"].to_pylist()
    return ids


def test_subsets_are_nested_and_deterministic(unified, tmp_path):
    u, root = unified
    m1 = generate(u, str(tmp_path / "o1"), "s010", 0.10)
    m2 = generate(u, str(tmp_path / "o2"), "s010", 0.10)
    m100 = generate(u, str(tmp_path / "o1"), "s100", 1.0)
    m001 = generate(u, str(tmp_path / "o1"), "s001", 0.30)
    assert m1["ids_sha256"] == m2["ids_sha256"]
    assert {k: v["sha256"] for s in m1["sources"].values() for k, v in s["files"].items()} == \
           {k: v["sha256"] for s in m2["sources"].values() for k, v in s["files"].items()}
    a, b, c = set(ids_of(str(tmp_path / "o1"), "s001")), set(ids_of(str(tmp_path / "o1"), "s010")), set(ids_of(str(tmp_path / "o1"), "s100"))
    assert b <= a <= c and len(c) == 600 and 0 < len(b) < len(a) < len(c)
    assert all(frac(r) < 0.10 for r in b)


def test_dev_runs_are_excluded(unified, tmp_path):
    u, _ = unified
    ex = {"a_src:0001", "b_src:0002"}
    generate(u, str(tmp_path / "o"), "s100", 1.0, 1, ex)
    ids = set(ids_of(str(tmp_path / "o"), "s100"))
    assert len(ids) == 598 and not (ids & ex)


def test_replica_rewrites_ids_and_keeps_content(unified, tmp_path):
    u, _ = unified
    m = generate(u, str(tmp_path / "o"), "x3", 1.0, 3)
    ids = ids_of(str(tmp_path / "o"), "x3")
    assert len(ids) == 1800 and len(set(ids)) == 1800
    assert sum(1 for i in ids if i.endswith("#r1")) == 600 and sum(1 for i in ids if "#" not in i) == 600
    t = pq.read_table(os.path.join(str(tmp_path / "o"), "x3", "unified", "a_src", "part-0000.parquet"))
    by = {r["run_id"]: r for r in t.to_pylist()}
    assert by["a_src:0005#r2"]["steps"] == by["a_src:0005"]["steps"]
    assert m["runs"] == 1800 and os.path.exists(os.path.join(str(tmp_path / "o"), "x3", "manifest.json"))
