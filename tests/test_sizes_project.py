import json

from harness import report_sizes
from harness.sizes import project

GB = 1e9


def write(tmp_path, engine_gb):
    prep = {"record": "prep", "files": {n: {"bytes": int(b * GB), "rows": 1} for n, b in
                                        {"nested": 2, "runs": 0.1, "steps_l2": 2, "steps_l3": 1, "blobs": 2}.items()}}
    rows = [prep]
    for lay in ("L1", "L2", "L3"):
        ts = {"blobs": int(2 * GB)} if lay == "L3" else {}
        rows.append({"record": "engine", "engine": "duckdb", "layout": lay, "size_bytes": int(engine_gb * GB),
                     "table_sizes": ts, "load_seconds": 1.0})
    p = tmp_path / "s.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    return str(p)


def test_k_is_capped_at_kmax(tmp_path):
    p = write(tmp_path, 10)
    rows = {r["layout"]: r for r in project(p, 4, 400, 20, 50, 4, "all")}
    assert all(r["largest_k_that_fits"] > 4 and r["k_registered"] == 4 for r in rows.values())


def test_k_shrinks_when_the_ceiling_is_tight(tmp_path):
    """A check that can fail: with a 120 GB ceiling a 30 GB engine does not fit 4x."""
    p = write(tmp_path, 30)
    rows = {r["layout"]: r for r in project(p, 4, 120, 20, 20, 4, "all")}
    assert rows["L2"]["k_registered"] < 4
    assert rows["L2"]["largest_k_that_fits"] == 2 and rows["L2"]["k_registered"] == 2  # 2 x 35 GB + 2 GB <= 80 GB


def test_l3_blobs_do_not_grow(tmp_path):
    p = write(tmp_path, 10)
    r3 = {r["layout"]: r for r in project(p, 4, 400, 20, 0, 4, "all")}["L3"]
    assert r3["projected_bytes_kx"] == 4 * (10 * GB - 2 * GB) + 2 * GB


def test_report_runs(tmp_path):
    lines = []
    report_sizes.main(["--fixed-gb", "50", write(tmp_path, 10)], out=lines.append)
    assert len(lines) == 2 + 3 and lines[2].startswith("| duckdb | L1 |")
