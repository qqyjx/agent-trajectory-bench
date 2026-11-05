#!/usr/bin/env python3
"""Read-only preflight of check T1. It starts nothing and writes nothing.

  --mode coord  (on the machine that holds EXECUTOR_COORDINATION.md)
        Refuses until an entry dated after the ruling "3090 NUMA node 0 CPU window for ICDE2027-5 check T1"
        records that AW3 is pinned to node 1 (CPUs 20-39,60-79). Prints AW3_PIN_TS=<timestamp of that entry>.
  --mode host   (on the 3090, in the project environment; --no-load-gate reports the foreign load without failing on it)
        repo (commit, clean tree, A0, code identifier, params file), data files against the registered manifests,
        engine versions, free memory and disk, foreign load on NUMA node 0 over --seconds, ports, leftovers.

Exit code 0 only when every check passes. Standard library plus psutil (host mode).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time

REPO = os.environ.get("T1_REPO") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # T1_REPO: run from stdin
RULING = "ruling: 3090 NUMA node 0 CPU window for ICDE2027-5 check T1"
TS = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d+)?)?[+-]\d\d:\d\d)")

results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print("%s %s%s" % ("PASS" if ok else "FAIL", name, (": " + str(detail)) if detail != "" else ""))
    sys.stdout.flush()
    return ok


# ---------------------------------------------------------------------------------------------------------------
def find_aw3_pin(lines):
    """(timestamp, line number, text) of the first bullet after the ruling that records the AW3 pin, or None.
    The ruling's own text (the plan to pin) does not count: it has no bullet timestamp after its heading time."""
    import datetime
    ruling_ts = None
    for ln in lines:
        if ln.startswith("## ") and RULING in ln:
            m = TS.search(ln)
            ruling_ts = datetime.datetime.fromisoformat(m.group(1)) if m else None
    if ruling_ts is None:
        return None
    for i, ln in enumerate(lines, 1):
        if not re.match(r"^- (Update )?\d{4}-\d\d-\d\dT", ln):
            continue
        m = TS.search(ln)
        if not m:
            continue
        ts = datetime.datetime.fromisoformat(m.group(1))
        if ts <= ruling_ts:
            continue
        low = ln.lower()
        if "aw3" in low and ("pin done" in low or "pinned" in low) and "20-39,60-79" in ln and "taskset" in low:
            return m.group(1), i, ln[:200]
    return None


def mode_coord(a):
    try:
        lines = open(a.coord_file, encoding="utf-8").read().splitlines()
    except OSError as e:
        check("coordination file readable", False, e)
        return
    check("coordination file readable", True, a.coord_file)
    hit = find_aw3_pin(lines)
    check("AW3 pinned to node 1 (entry after the ruling)", hit is not None,
          "line %d: %s" % (hit[1], hit[2]) if hit else "no entry yet; do not start")
    if hit:
        print("AW3_PIN_TS=%s" % hit[0])


# ---------------------------------------------------------------------------------------------------------------
def sh(*cmd, cwd=None):
    r = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd)
    return r.returncode, r.stdout.strip(), r.stderr.strip()


def mode_host(a):
    sys.path.insert(0, REPO)
    import psutil
    from harness import codeid, prereg_a0
    from harness.bench import interference
    from harness.engines import marker
    R = prereg_a0.REGISTERED
    icde = a.root
    # --- repo -------------------------------------------------------------------------------------------------
    rc, head, _ = sh("git", "-C", REPO, "rev-parse", "HEAD")
    check("repo HEAD is the expected commit", head == a.expect_commit, "%s (expected %s)" % (head, a.expect_commit))
    check("repo tree clean", not sh("git", "-C", REPO, "status", "--porcelain", "--untracked-files=no")[1])
    a0 = prereg_a0.load(os.path.join(REPO, prereg_a0.A0_RELPATH))
    try:
        full = prereg_a0.check_prereg_commit(REPO, a0["prereg_commit"])
        check("A0 prereg_commit is merged and an ancestor of HEAD", True, full)
    except SystemExit as e:
        check("A0 prereg_commit is merged and an ancestor of HEAD", False, e.code)
    try:
        check("code identifier equals A0", codeid.check_registered(REPO) == a0["code_id"], a0["code_id"][:16])
    except SystemExit as e:
        check("code identifier equals A0", False, e.code)
    params = os.path.join(icde, "params_a0.json")
    check("params file sha256 equals A0", os.path.exists(params) and prereg_a0.sha256_file(params) == a0["params_sha256"], params)
    check("python is the registered version", sys.version.split()[0] == R["python"], sys.version.split()[0])
    check("check document is the registered one (4ac0fa4)",
          sh("git", "-C", REPO, "log", "--format=%H", "-1", "--", "docs/prereg/CHECK_T1_THREADS.md")[1].startswith("4ac0fa4"),
          "last commit of the file")
    # --- engine versions ---------------------------------------------------------------------------------------
    import duckdb
    check("DuckDB version", "duckdb " + duckdb.__version__ == R["engine_versions"]["duckdb"], duckdb.__version__)
    ch = os.environ.get("CLICKHOUSE_BIN", "")
    rc, out, err = sh(ch, "--version") if ch and os.path.exists(ch) else (1, "", "CLICKHOUSE_BIN not set or missing")
    want = R["engine_versions"]["clickhouse"].split()[1]
    check("ClickHouse version", rc == 0 and want in out, out or err)
    # --- data -------------------------------------------------------------------------------------------------
    man = json.load(open(os.path.join(REPO, "results", "3090", "manifest_s100.json")))
    bad = []
    nfiles = 0
    for src, v in sorted(man["sources"].items()):
        for fn, fv in sorted(v["files"].items()):
            p = os.path.join(icde, "scale", "s100", "unified", src, fn)
            nfiles += 1
            if not os.path.exists(p) or os.path.getsize(p) != fv["bytes"] or prereg_a0.sha256_file(p) != fv["sha256"]:
                bad.append(p)
    check("s100 unified files against results/3090/manifest_s100.json", not bad, "%d files, bad: %s" % (nfiles, bad[:3]))
    prep = os.path.join(icde, "work", "s100", "prep")
    want_sha = registered_prep_sha(a.registered_jsonl)
    got = marker.prep_manifest(prep)["sha256"] if os.path.isdir(prep) else None
    check("s100 prep manifest sha256 equals the registered load marker", got is not None and got == want_sha, "%s (registered %s)" % (got, want_sha))
    # --- resources --------------------------------------------------------------------------------------------
    avail = psutil.virtual_memory().available / 2 ** 30
    check("available memory >= 48 GB (budget 32 GB engine, ceiling 48 GB)", avail >= 48, "%.1f GB" % avail)
    free = shutil.disk_usage(icde).free / 1e9
    check("free disk on /data >= 200 GB", free >= R["hostguard"]["HOSTGUARD_MIN_FREE_GB"], "%.0f GB" % free)
    for k, v in R["hostguard"].items():
        check("env %s = %g" % (k, v), os.environ.get(k) not in (None, "") and float(os.environ[k]) == v, os.environ.get(k))
    # --- leftovers and ports ----------------------------------------------------------------------------------
    leftovers = [e for e in os.listdir(os.path.join(icde, "work", "s100", "engines"))] if os.path.isdir(os.path.join(icde, "work", "s100", "engines")) else []
    check("no engine directory left under work/s100/engines", not leftovers, leftovers)
    import socket
    busy = []
    for port in (int(os.environ.get("CH_HTTP_PORT", 0)), int(os.environ.get("CH_TCP_PORT", 0))):
        s = socket.socket()
        s.settimeout(1)
        if port == 0 or s.connect_ex(("127.0.0.1", port)) == 0:
            busy.append(port)
        s.close()
    check("ClickHouse ports 37123 and 37900 are free (env set, nothing answers)", not busy, busy)
    out_dir = os.path.join(icde, "results", "t1")
    check("output files do not exist yet (or resume)", True, ", ".join(sorted(os.listdir(out_dir))) if os.path.isdir(out_dir) else "results/t1 absent")
    mine = prereg_a0.parse_core_list(a.cores)
    node0 = interference.node0_cpus()
    check("cores are on node 0", node0 is not None and set(mine) <= node0, a.cores)
    # --- foreign load on node 0 --------------------------------------------------------------------------------
    procs = []
    for p in psutil.process_iter(["pid"]):
        try:
            p.cpu_percent(None)
            procs.append(p)
        except psutil.Error:
            pass
    s0, d0, t0 = interference._stat_busy(set(mine), node0), interference._diskstats("sda"), time.monotonic()
    time.sleep(a.seconds)
    s1, d1, secs = interference._stat_busy(set(mine), node0), interference._diskstats("sda"), time.monotonic() - t0
    n0 = (s1[2] - s0[2]) / interference.CLK / secs
    cl = (s1[1] - s0[1]) / interference.CLK / secs
    allc = (s1[0] - s0[0]) / interference.CLK / secs
    io = ((d1[0] - d0[0]) + (d1[1] - d0[1])) / 2 ** 20 / secs
    wr = (d1[1] - d0[1]) / 2 ** 20 / secs
    print("INFO window %.0f s: node 0 busy %.2f of %d cores; claimed cores %d busy %.2f; host busy %.2f; sda %.1f MB/s (write %.1f)" % (
        secs, n0, len(node0), len(mine), cl, allc, io, wr))
    top = []
    for p in procs:
        try:
            top.append((p.cpu_percent(None), p.pid, p.username(), p.name(), sorted(p.cpu_affinity())[:3]))
        except psutil.Error:
            pass
    for cpu, pid, user, name, aff in sorted(top, reverse=True)[:8]:
        print("INFO busiest: pid %d %s %s %.0f%% (affinity starts %s)" % (pid, user, name, cpu, aff))
    if a.no_load_gate:  # the per-block pre-check of t1_timing.py waits under the same registered limits
        print("INFO foreign-load checks (node 0 <= 4 cores, disk <= 20 MB/s) not gating: %.2f cores, %.1f MB/s" % (n0, io))
        return
    check("foreign CPU on node 0 <= 4 cores", n0 <= R["max_foreign_cpu_cores"], "%.2f" % n0)
    check("foreign disk I/O <= 20 MB/s", io <= R["max_foreign_io_mbps"], "%.1f MB/s" % io)


def registered_prep_sha(path):
    """prep_manifest_sha256 of the registered s100 DuckDB L2 block ("before" record)."""
    try:
        for line in open(path):
            if '"phase": "before"' in line and '"scale": "s100"' in line and '"engine": "duckdb"' in line and '"layout": "L2"' in line:
                r = json.loads(line)
                if r.get("variant") is None and r.get("load_marker"):
                    return r["load_marker"]["prep_manifest_sha256"]
    except OSError:
        pass
    return None


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=("coord", "host"), required=True)
    ap.add_argument("--coord-file", default=os.environ.get("T1_COORD_FILE", "EXECUTOR_COORDINATION.md"))
    ap.add_argument("--root", default=os.environ.get("ICDE", "."))
    ap.add_argument("--expect-commit", default="")
    ap.add_argument("--cores", default="3-8,10-19")
    ap.add_argument("--no-load-gate", action="store_true", help="host mode: report the foreign load but do not fail on it")
    ap.add_argument("--seconds", type=float, default=20.0)
    ap.add_argument("--registered-jsonl", default=os.path.join(REPO, "results", "v1", "timing_registered.jsonl"))
    a = ap.parse_args(argv)
    (mode_coord if a.mode == "coord" else mode_host)(a)
    bad = [n for n, ok, _ in results if not ok]
    print("PREFLIGHT %s: %d checks, %d failed%s" % ("FAILED" if bad else "OK", len(results), len(bad), (" (%s)" % "; ".join(bad)) if bad else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
