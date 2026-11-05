"""Units and constants of check T1 (docs/prereg/CHECK_T1_THREADS.md). Standard library only.

A unit is one of the 8 P1 units and the 3 P7 units of results/v1/predictions.json. Its column cell is
`den.cell` ("engine/layout/scale/query") and its row-store time is `num.ms`. Nothing here is typed in by hand:
the blocks and queries of the run come from predictions.json.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import re

# Run order of the thread settings: the setting that decides the reading (k = 3) first.
THREADS_RUN_ORDER = (3, 1)
THRESHOLD = 5.0  # PREREG v1 section 5: P1 and P7 test "at least 5 times"
SCALE = "s100"
# Time rule of the check: no block starts after this instant.
DEADLINE_ISO = "2026-11-07T12:00:00-08:00"
DEADLINE_EPOCH = datetime.datetime.fromisoformat(DEADLINE_ISO).timestamp()
PREDICTIONS = ("P1", "P7")
CELL = re.compile(r"^([a-z_]+)/(L[123])/(s\d+)/(Q\d\d)$")


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def load_units(pred_path: str) -> list:
    """The T1 units in the order of predictions.json (P1 then P7)."""
    pred = json.load(open(pred_path))["predictions"]
    out = []
    for p in PREDICTIONS:
        need_k, need_n = (int(x) for x in pred[p]["need"].split("/"))
        for u in pred[p]["units"]:
            m = CELL.match(u["den"]["cell"])
            if not m:
                raise ValueError("cannot read den.cell %r" % u["den"]["cell"])
            engine, layout, scale, query = m.groups()
            if scale != SCALE or query != u["unit"]:
                raise ValueError("unit %s: den.cell %s is not a %s cell of the unit" % (u["unit"], u["den"]["cell"], SCALE))
            if engine not in ("duckdb", "clickhouse") or layout != "L2":
                raise ValueError("unit %s: den.cell %s is not a column-store L2 cell" % (u["unit"], u["den"]["cell"]))
            if u["num"].get("status") != "ok" or not u["num"].get("ms"):
                raise ValueError("unit %s: the row-store time num.ms is not a measured value" % u["unit"])
            out.append({"prediction": p, "unit": u["unit"], "engine": engine, "layout": layout, "scale": scale,
                        "query": query, "den_cell": u["den"]["cell"], "num_cell": u["num"]["cell"],
                        "num_ms": u["num"]["ms"], "registered_den_ms": u["den"]["ms"],
                        "registered_ratio": u["ratio"], "need": need_k, "of": need_n})
    if [sum(1 for u in out if u["prediction"] == p) for p in PREDICTIONS] != [8, 3]:
        raise ValueError("expected 8 P1 units and 3 P7 units")
    return out


def blocks(units: list) -> list:
    """[(engine, layout, [queries])] in order of first appearance."""
    seen = {}
    for u in units:
        seen.setdefault((u["engine"], u["layout"]), []).append(u["query"])
    return [(e, l, qs) for (e, l), qs in seen.items()]


def plan_json(units: list) -> dict:
    return {"schema": 1, "blocks": [{"engine": e, "layout": l, "scale": SCALE} for e, l, _ in blocks(units)]}
