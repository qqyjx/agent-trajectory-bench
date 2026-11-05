"""Render results/smoke_dev/smoke.json as Markdown tables (rounded once, here)."""
import json
import statistics
import sys

from harness.queries.defs import CLASSES, QUERIES


def main(path):
    d = json.load(open(path))
    out = []
    out.append("| engine / layout | load (s) | size (MB) | queries agreeing | median query (ms) | slowest query (ms) |")
    out.append("|---|---|---|---|---|---|")
    for k, v in d["engines"].items():
        if "error" in v:
            out.append(f"| {k} | error | | {v['error']} | | |")
            continue
        qs = v["queries"]
        ag = sum(1 for q in qs.values() if q["agree"])
        ts = [q["seconds"] * 1000 for q in qs.values() if "seconds" in q]
        size = v["size_bytes"] / 1e6
        out.append("| %s | %.1f | %s | %d / %d | %.0f | %.0f |" % (
            k, v["load_seconds"], "%.1f" % size if size else "files only", ag, len(qs), statistics.median(ts), max(ts)))
    out.append("")
    out.append("| query | class | rows returned | title |")
    out.append("|---|---|---|---|")
    for qid, cls, title, _, _ in QUERIES:
        out.append(f"| {qid} | {cls} {CLASSES[cls]} | {d['reference_rows'][qid]} | {title} |")
    out.append("")
    pf = d["prep_files"]
    out.append("| prepared file | rows | MB |")
    out.append("|---|---|---|")
    for k, v in pf.items():
        out.append("| %s.parquet | %d | %.1f |" % (k, v["rows"], v["bytes"] / 1e6))
    print("\n".join(out))


if __name__ == "__main__":
    main(sys.argv[1])
