"""Disclosure table for the PREREG: order of magnitude of the single-run dev-subset smoke timings.

usage: report_disclosure.py V1_SMOKE.json V2_SMOKE.json > docs/infra/disclosure_dev_timings.md
Times are bucketed by power of ten (rounded once, here); the exact values stay in the JSON files.
"""
import json
import sys

from harness.queries.defs import QUERIES


def bucket(sec):
    if sec is None:
        return "n/a"
    ms = sec * 1000
    for lim, name in [(10, "<10 ms"), (100, "10-100 ms"), (1000, "0.1-1 s"), (10000, "1-10 s"), (100000, "10-100 s")]:
        if ms < lim:
            return name
    return ">100 s"


def table(path):
    d = json.load(open(path))
    qids = [q[0] for q in QUERIES]
    lines = ["| engine / layout | agree | " + " | ".join(qids) + " |", "|---|---|" + "---|" * len(qids)]
    for k, v in d["engines"].items():
        if "error" in v:
            lines.append(f"| {k} | error | " + " | ".join([""] * len(qids)) + " |")
            continue
        ag = sum(1 for q in v["queries"].values() if q["agree"])
        cells = [bucket(v["queries"][q].get("seconds")) for q in qids]
        lines.append(f"| {k} | {ag}/{len(qids)} | " + " | ".join(cells) + " |")
    return "\n".join(lines), d


def main(v1, v2):
    t1, d1 = table(v1)
    t2, d2 = table(v2)
    print("# Dev-subset smoke timings: disclosure for the PREREG\n")
    print("- Source: `results/smoke_dev/smoke.json` (first version) and `results/smoke_dev_v2/smoke.json` (after the nested-access rule of `nested_access.md`).")
    print("- Data: the frozen development runs only (%d runs, %d steps; `data/splits/dev_runs.json`, seed 900). No reserved run was timed." % (d2["n_runs"], d2["n_steps"]))
    print("- Each cell is ONE run of the query on a loaded, shared WSL machine (other sessions were running), with no repetition and no cache control. The buckets give the order of magnitude only. They are not measurements for the paper and set no expectation about the registered results.")
    print("- `agree` counts the queries whose result equals the Python reference.")
    print("- The queries, the engines and the layouts were written and debugged while looking at these numbers. The one change they caused is the nested-access rule (SQLite and PostgreSQL L1: run columns as ordinary columns, only `steps` as JSON), recorded in `nested_access.md`.\n")
    print("## Version 2 (current code)\n")
    print(t2)
    print("\n## Version 1 (before the nested-access rule; PostgreSQL and SQLite L1 stored the whole run as one JSON document)\n")
    print(t1)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
