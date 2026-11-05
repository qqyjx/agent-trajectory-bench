#!/usr/bin/env python3
"""Timing run of check T1 (docs/prereg/CHECK_T1_THREADS.md): the 11 units at s100, at one thread setting k.

usage (under harness.hostguard, see scripts/t1_launch.sh):
  PREREG_MERGED=<A0 prereg_commit> python scripts/t1_timing.py --threads K --data-root DIR --params P.json \
      --cores 3-8,10-19 --out results/t1/timing_t1_kK.jsonl

This runs `harness.bench.timing.main` itself, the code path of the registered run: block plan, reload of every
block, restart, one cold run, one warm-up, five timed runs, digests, the interference monitor, the rerun of an
invalid block, the engine version and live settings checks, the host guard pauses. Only the following differs, and
every difference is installed here, not in harness/ (the code identifier of harness/ stays the registered one):
  1. ENGINE_THREADS = K. DuckDB reads it in `SET threads`, ClickHouse in the profile `max_threads` and in the
     query settings. The 16 pinned cores, the memory budgets and everything else are the registered ones.
  2. The plan has the blocks of the T1 units (from predictions.json) and each block runs only the queries of its
     units (`run_block` wrapper). Every other block parameter is as registered.
  3. `check_registered_run` is called with the registered values, as for the registered run; only the plan, the
     query set and the thread count are exempt, and T1 checks them itself.
  4. Every record of the output has the field "threads".
  5. Stop rule: no block starts after the deadline (2026-11-07T12:00:00-08:00). The wait for the load average
     ends at the deadline too.
  6. Pre-check before each block: foreign CPU on NUMA node 0, foreign disk I/O and available memory are read for
     PRECHECK_SECONDS and logged. The block waits while a registered limit is exceeded. After 2 hours of failures
     in a row the run stops, writes T1_PRECHECK_STOPPED.json next to the output and exits with code 75. The
     pre-check only delays a start; the registered per-block rule (more than 4 foreign cores on node 0 or more
     than 20 MB/s disk: invalid, rerun once, then flagged) is applied to the block itself by the harness.
"""
from __future__ import annotations

import argparse
import builtins
import contextlib
import json
import os
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import t1_units  # noqa: E402

PRECHECK_SECONDS = 10.0
PRECHECK_RETRY_SECONDS = 60.0
PRECHECK_STOP_SECONDS = 2 * 3600.0
EXIT_PRECHECK_STOPPED = 75
EXIT_DEADLINE = 76


class InjectWriter:
    """Output file that adds "threads" to every JSON line written through it (the harness writes whole lines)."""

    def __init__(self, f, threads):
        self._f, self._threads = f, threads

    def write(self, s):
        out = []
        for line in s.splitlines(keepends=True):
            if line.strip():
                rec = json.loads(line)
                rec["threads"] = self._threads
                line = json.dumps(rec, sort_keys=True) + "\n"
            out.append(line)
        return self._f.write("".join(out))

    def __getattr__(self, name):
        return getattr(self._f, name)


def precheck(mine, node0, seconds=PRECHECK_SECONDS, min_avail_gb=None, max_io_mbps=None, max_cpu_cores=None):
    """Foreign load now, over `seconds`, against the registered limits. Returns a record dict with "ok"."""
    import psutil
    from harness import prereg_a0
    from harness.bench import interference
    R = prereg_a0.REGISTERED
    min_avail_gb = R["hostguard"]["HOSTGUARD_MIN_AVAIL_GB"] if min_avail_gb is None else min_avail_gb
    max_io_mbps = R["max_foreign_io_mbps"] if max_io_mbps is None else max_io_mbps
    max_cpu_cores = R["max_foreign_cpu_cores"] if max_cpu_cores is None else max_cpu_cores
    me = psutil.Process()
    t0, s0, d0, c0 = time.monotonic(), interference._stat_busy(mine, node0), interference._diskstats("sda"), me.cpu_times()
    time.sleep(seconds)
    secs, s1, d1, c1 = time.monotonic() - t0, interference._stat_busy(mine, node0), interference._diskstats("sda"), me.cpu_times()
    own = (c1.user + c1.system) - (c0.user + c0.system)
    node0_cores = max(0.0, (s1[2] - s0[2]) / interference.CLK - own) / secs
    claimed_cores = max(0.0, (s1[1] - s0[1]) / interference.CLK - own) / secs
    io = None if d0 is None or d1 is None else ((d1[0] - d0[0]) + (d1[1] - d0[1])) / 2 ** 20 / secs
    avail = psutil.virtual_memory().available / 2 ** 30
    why = []
    if node0_cores > max_cpu_cores:
        why.append("foreign CPU on node 0 %.2f cores > %.2f" % (node0_cores, max_cpu_cores))
    if io is not None and io > max_io_mbps:
        why.append("disk %.1f MB/s > %.1f" % (io, max_io_mbps))
    if avail < min_avail_gb:
        why.append("available memory %.1f GB < %.1f" % (avail, min_avail_gb))
    return {"record": "t1_precheck", "seconds": secs, "foreign_cpu_cores_node0": node0_cores,
            "foreign_cpu_cores_claimed": claimed_cores, "disk_mbps": io, "mem_available_gb": avail,
            "ok": not why, "why": why, "ts": time.time()}


def log_line(rec, key=None):
    sys.stdout.write("T1 precheck %s %s node0=%.2f cores, claimed cores=%.2f, sda=%s MB/s, avail=%.1f GB -> %s%s\n" % (
        time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(rec["ts"])), "" if key is None else "%s/%s" % (key.engine, key.layout),
        rec["foreign_cpu_cores_node0"], rec["foreign_cpu_cores_claimed"],
        "n/a" if rec["disk_mbps"] is None else "%.1f" % rec["disk_mbps"], rec["mem_available_gb"],
        "ok" if rec["ok"] else "FAIL " + "; ".join(rec["why"]), ""))
    sys.stdout.flush()


class Patches:
    """The wrappers around harness.bench.timing, installed for one run and removed afterwards."""

    def __init__(self, timing, threads, units, out_path, deadline=None, precheck_fn=None, sleep=time.sleep, now=time.time,
                 retry_s=PRECHECK_RETRY_SECONDS, stop_s=PRECHECK_STOP_SECONDS):
        self.timing, self.threads, self.out_abs = timing, threads, os.path.abspath(out_path)
        self.deadline = t1_units.DEADLINE_EPOCH if deadline is None else deadline
        self.queries = {(e, l): set(qs) for e, l, qs in t1_units.blocks(units)}
        self.precheck_fn, self.sleep, self.now, self.retry_s, self.stop_s = precheck_fn, sleep, now, retry_s, stop_s
        self.marker = os.path.join(os.path.dirname(self.out_abs), "T1_PRECHECK_STOPPED.json")
        self._saved = {}

    # -- wrappers -------------------------------------------------------------------------------------------
    def _open(self, path, mode="r", *a, **kw):
        f = builtins.open(path, mode, *a, **kw)
        if isinstance(path, str) and os.path.abspath(path) == self.out_abs and "a" in mode:
            return InjectWriter(f, self.threads)
        return f

    def _run_block(self, eng, E, layout, scale, workdir, prep, P, queries, out, ctx, *a, **kw):
        keep = self.queries.get((ctx["engine"], layout))
        if keep is None:
            raise RuntimeError("block %s/%s is not a T1 block" % (ctx["engine"], layout))
        queries = [q for q in queries if q[0] in keep]
        if {q[0] for q in queries} != keep:
            raise RuntimeError("T1 queries %s are not all defined" % sorted(keep))
        return self._saved["run_block"](eng, E, layout, scale, workdir, prep, P, queries, out, ctx, *a, **kw)

    def _wait_for_load(self, limit, poll=30, max_wait=7200):
        waited = 0
        while os.getloadavg()[0] > limit:
            if self.now() >= self.deadline or waited >= max_wait:
                return waited, False
            self.sleep(poll)
            waited += poll
        return waited, True

    def _write(self, ctl, rec):
        ctl.out.write(json.dumps(rec, sort_keys=True) + "\n")
        ctl.out.flush()

    def _execute_block(self, ctl, key, attempt):
        ident = {"engine": key.engine, "layout": key.layout, "variant": key.variant, "scale": key.scale,
                 "round": key.round, "attempt": attempt}
        first_fail = None
        while True:
            if self.now() >= self.deadline:
                self._write(ctl, {"record": "t1_stop", **ident, "reason": "deadline %s: no block starts after it" % t1_units.DEADLINE_ISO,
                                  "ts": self.now()})
                sys.stdout.write("T1 stop rule: %s/%s not started (deadline)\n" % (key.engine, key.layout))
                return "skipped", None
            rec = self.precheck_fn(ctl)
            self._write(ctl, {**rec, **ident})
            log_line(rec, key)
            if rec["ok"]:
                break
            first_fail = first_fail if first_fail is not None else self.now()
            if self.now() - first_fail >= self.stop_s:
                marker = {"reason": "pre-check failed for %.0f s in a row; no block started" % (self.now() - first_fail),
                          "block": ident, "last_reading": rec, "output": self.out_abs}
                with builtins.open(self.marker, "w") as f:
                    json.dump(marker, f, indent=1, sort_keys=True)
                self._write(ctl, {"record": "t1_stop", **ident, "reason": "pre-check failed for 2 h in a row", "ts": self.now()})
                sys.stdout.write("T1 STOP: pre-check failed for 2 h in a row; marker %s\n" % self.marker)
                sys.stdout.flush()
                raise SystemExit(EXIT_PRECHECK_STOPPED)
            self.sleep(self.retry_s)
        return self._saved["execute_block"](ctl, key, attempt)

    # -- install / remove -----------------------------------------------------------------------------------
    @contextlib.contextmanager
    def installed(self):
        t = self.timing
        self._saved = {"run_block": t.run_block, "execute_block": t.execute_block, "wait_for_load": t.wait_for_load,
                       "had_open": "open" in vars(t)}
        t.run_block, t.execute_block, t.wait_for_load, t.open = self._run_block, self._execute_block, self._wait_for_load, self._open
        try:
            yield self
        finally:
            t.run_block, t.execute_block, t.wait_for_load = (self._saved[k] for k in ("run_block", "execute_block", "wait_for_load"))
            del t.open


def checker_for(prereg_a0, threads, plan_sha256):
    """Replacement of prereg_a0.check_registered_run. It runs the real check with the registered values (the
    registered plan, all queries, 16 threads) and then checks what T1 changes."""
    real = prereg_a0.check_registered_run

    def check(repo, **kw):
        from harness.bench import schedule
        a0 = prereg_a0.load(kw["a0_path"])
        env = {k: v for k, v in os.environ.items() if k != "ENGINE_THREADS"}
        a0 = real(repo, **{**kw, "plan_path": os.path.join(repo, a0["plan"]["path"]), "queries_all": True, "env": env,
                           "threads": prereg_a0.REGISTERED["threads"]})
        problems = []
        from harness.engines import settings
        if os.environ.get("ENGINE_THREADS") != str(threads) or settings.threads() != threads:
            problems.append("ENGINE_THREADS must be %d" % threads)
        if len(os.sched_getaffinity(0)) != prereg_a0.REGISTERED["n_cores"]:
            problems.append("the process must be pinned to the 16 registered cores")
        if os.path.abspath(kw["plan_path"]) == os.path.abspath(os.path.join(repo, a0["plan"]["path"])):
            problems.append("--plan must be the T1 plan, not the registered plan")
        else:
            blocks = schedule.load_plan(kw["plan_path"])
            if {k.scale for k in blocks} != {t1_units.SCALE} or any(k.variant for k in blocks):
                problems.append("the T1 plan must hold base blocks at %s only" % t1_units.SCALE)
        if problems:
            raise prereg_a0.A0Error("T1 run refused:\n  " + "\n  ".join(problems))
        return a0

    return check


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--threads", type=int, required=True)
    ap.add_argument("--data-root", required=True)
    ap.add_argument("--params", required=True)
    ap.add_argument("--cores", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--predictions", default=os.path.join(REPO, "results", "v1", "predictions.json"))
    ap.add_argument("--check-doc", default=os.path.join(REPO, "docs", "prereg", "CHECK_T1_THREADS.md"))
    a = ap.parse_args(argv)
    if not 1 <= a.threads < 16:
        sys.exit("--threads must be between 1 and 15 (the registered run used 16)")
    if not os.environ.get("PREREG_MERGED"):
        sys.exit("PREREG_MERGED must hold the A0 prereg_commit (scripts/t1_launch.sh sets it)")
    os.environ["ENGINE_THREADS"] = str(a.threads)
    units = t1_units.load_units(a.predictions)
    outdir = os.path.dirname(os.path.abspath(a.out))
    os.makedirs(outdir, exist_ok=True)
    plan_path = os.path.join(outdir, "plan_t1.json")
    plan_text = json.dumps(t1_units.plan_json(units), indent=1, sort_keys=True) + "\n"
    if not os.path.exists(plan_path) or open(plan_path).read() != plan_text:
        with open(plan_path, "w") as f:
            f.write(plan_text)
    from harness import prereg_a0
    from harness.bench import timing
    meta = {"record": "t1_meta", "threads": a.threads, "deadline": t1_units.DEADLINE_ISO,
            "predictions_sha256": t1_units.sha256_file(a.predictions), "check_doc_sha256": t1_units.sha256_file(a.check_doc),
            "plan_sha256": t1_units.sha256_file(plan_path), "runner_sha256": t1_units.sha256_file(os.path.abspath(__file__)),
            "units": units}
    if not os.path.exists(a.out) or '"record": "t1_meta"' not in open(a.out).readline():
        if os.path.exists(a.out) and os.path.getsize(a.out):
            sys.exit("%s exists and has no t1_meta first line: refusing to append" % a.out)
        with open(a.out, "w") as f:
            f.write(json.dumps(meta, sort_keys=True) + "\n")
    else:
        prior = json.loads(open(a.out).readline())
        if {k: prior[k] for k in meta if k != "runner_sha256"} != {k: meta[k] for k in meta if k != "runner_sha256"}:
            sys.exit("cannot resume %s: the T1 inputs differ from the ones that started it" % a.out)
    mine = timing.parse_cores(a.cores)
    from harness.bench import interference
    node0 = interference.node0_cpus()

    def pre(ctl):
        return precheck(mine, node0)

    p = Patches(timing, a.threads, units, a.out, precheck_fn=pre)
    saved_check = prereg_a0.check_registered_run
    prereg_a0.check_registered_run = checker_for(prereg_a0, a.threads, meta["plan_sha256"])
    try:
        with p.installed():
            timing.main(["--data-root", a.data_root, "--scales", t1_units.SCALE, "--plan", plan_path, "--out", a.out,
                         "--cores", a.cores, "--params", a.params,
                         "--queries", ",".join(sorted({u["query"] for u in units}))])
    finally:
        prereg_a0.check_registered_run = saved_check
    return 0


if __name__ == "__main__":
    sys.exit(main())
