"""Timing harness.

Blocks: one block = one (engine, layout, scale). Per block the engine is restarted (processes stopped and
started, in-process connections closed and reopened), then for each query: run 0 = "cold" (first run
after the restart; the OS page cache is not dropped), run 1 = warm-up, runs 2..6 = timed (median, min and
max are computed from the JSONL by the readout). A query that exceeds the timeout is recorded once with
status "timeout" and its remaining runs are skipped.

Schedule: the blocks of the plan in order (a plan file, fixed by A0 in a registered run; for development
runs: for round, for scale, for the (engine, layout[, variant]) tuples in the fixed ORDER). Before each block
the harness waits while the 1-min load average is above --load-limit; after 2 hours of waiting the block
moves to the end of the plan (it is never skipped). It records the load averages, the CPU use of the cores
outside the claim and the CPU pressure.

Resume (`schedule.py`): the output is read at the start. Finished blocks are skipped; an unfinished block is
rerun whole (its partial records move to OUT.discarded.jsonl, so no record is written twice); a block that
the host guard killed (memory ceiling) gets a "failed" record and is retried once after the other blocks. The
run must equal the one that started the output (`env_signature`).

Interference (`interference.py`): per block the CPU and the /dev/sda bytes of other tenants are recorded in
the "after" record; the CPU criterion counts only other tenants' CPU on the logical cores of NUMA node 0
(`foreign_cpu_cores_node0`), the host-wide and claimed-core numbers are extra fields. With
--max-foreign-io-mbps / --max-foreign-cpu-cores (registered: 20 MB/s, 4 cores) a block above a limit is invalid and, with --rerun-invalid (registered: always), is rerun once after all
blocks; both attempts stay in the output, a rerun that is still above a limit is flagged ("block_flagged").

Timing on any scale other than "dev" is refused unless the environment variable PREREG_MERGED holds a commit
that contains docs/prereg/PREREG_V1.md and is an ancestor of HEAD (it is copied into every record). Without
PREREG_MERGED every run id in the scale's runs.parquet must also be a development run
(data/splits/dev_runs.json), so a directory that is only named "dev" cannot carry registered data. With
PREREG_MERGED `prereg_a0.check_registered_run` compares code id, params file, plan file, cores (16, on NUMA
node 0, equal to A0), threads, rounds, protocol numbers, host guard limits and engine versions with
docs/prereg/A0.json and the PREREG constants, and `settings.check_registered` compares the engine settings;
every block deletes its engine directory and loads again (ingest time comes only from these loads).

Recorded per block: load averages, CPU use outside and inside the claimed cores, the busiest other
processes (CPU and memory), host memory, NUMA counters (sysfs numastat and MemFree per node) before and
after, the engine's pages per NUMA node (numa_maps), engine settings in force. Recorded per query:
wall time, peak RSS, bytes read and written on the disk device (default sda, host-wide counters).

Output: one JSON object per line. record = "env" (once per invocation), "block" (start, before, after;
"deferred"), "query" (every run), "pause", "hostguard_event", "block_invalid", "block_flagged".
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import os
import platform
import signal
import socket
import subprocess
import sys
import threading
import time
import types

import psutil

from harness import hostguard, prereg_a0
from harness.engines import variants
from harness.bench import interference, schedule
from harness.engines import settings
from harness.bench.digest import _canon, digest  # noqa: F401  (digest is patched through this module in tests)
from harness.queries.defs import QUERIES, derive_params, norm_rows

ORDER = [("duckdb", "L1"), ("duckdb", "L2"), ("duckdb", "L3"),
         ("parquet", "L1"), ("parquet", "L2"), ("parquet", "L3"),
         ("clickhouse", "L1"), ("clickhouse", "L2"), ("clickhouse", "L3"),
         ("postgres", "L1"), ("postgres", "L2"), ("postgres", "L3"),
         ("sqlite", "L1"), ("sqlite", "L2"), ("sqlite", "L3"),
         ("jsonl_zstd", "L1")]


ABLATION_ORDER = list(variants.ABLATIONS)  # (engine, layout, variant): ablations X2-X4
ALL_ORDER = [(e, l, None) for e, l in ORDER] + ABLATION_ORDER

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def engine_class(name):
    from harness.smoke import get_engine
    return get_engine(name)


def parse_cores(s: str) -> set:
    out = set()
    for part in s.split(","):
        if "-" in part:
            a, b = part.split("-")
            out |= set(range(int(a), int(b) + 1))
        elif part:
            out.add(int(part))
    return out


def cpu_snapshot():
    d = {}
    for line in open("/proc/stat"):
        if line.startswith("cpu") and line[3].isdigit():
            f = line.split()
            v = list(map(int, f[1:9]))
            d[int(f[0][3:])] = (sum(v), v[3] + v[4])
    return d


def other_cpu_percent(mine: set, seconds: float = 2.0) -> float:
    a = cpu_snapshot()
    time.sleep(seconds)
    b = cpu_snapshot()
    tot = idle = 0
    for c in a:
        if c in mine:
            continue
        tot += b[c][0] - a[c][0]
        idle += b[c][1] - a[c][1]
    return 100.0 * (1 - idle / tot) if tot else 0.0


def cpu_pressure():
    try:
        return float(open("/proc/pressure/cpu").readline().split("avg10=")[1].split()[0])
    except Exception:
        return None


def disk_counters(dev: str):
    """(sectors read, sectors written, ms doing I/O) of a block device from /proc/diskstats, or None."""
    try:
        for line in open("/proc/diskstats"):
            f = line.split()
            if f[2] == dev:
                return int(f[5]), int(f[9]), int(f[12])
    except Exception:
        pass
    return None


def disk_delta(a, b):
    if a is None or b is None:
        return {"disk_read_mb": None, "disk_write_mb": None, "disk_io_ms": None}
    return {"disk_read_mb": (b[0] - a[0]) * 512 / 2 ** 20, "disk_write_mb": (b[1] - a[1]) * 512 / 2 ** 20,
            "disk_io_ms": b[2] - a[2]}


def numa_snapshot() -> dict:
    """Per NUMA node: the sysfs numastat counters and MemFree/MemUsed (kB). Empty on hosts without NUMA sysfs."""
    out = {}
    base = "/sys/devices/system/node"
    try:
        nodes = sorted(d for d in os.listdir(base) if d.startswith("node") and d[4:].isdigit())
    except OSError:
        return out
    for n in nodes:
        rec = {}
        try:
            for line in open(f"{base}/{n}/numastat"):
                k, v = line.split()
                rec[k] = int(v)
            for line in open(f"{base}/{n}/meminfo"):
                f = line.split()
                if f[2] in ("MemFree:", "MemUsed:", "FilePages:"):
                    rec[f[2][:-1] + "_kb"] = int(f[3])
        except OSError:
            pass
        out[n] = rec
    return out


def numa_pages(pids) -> dict:
    """Pages per NUMA node mapped by the processes (and children), summed from /proc/<pid>/numa_maps."""
    tot = {}
    seen = set()
    for pid in pids:
        try:
            plist = [psutil.Process(pid)] + psutil.Process(pid).children(recursive=True)
        except psutil.Error:
            continue
        for p in plist:
            if p.pid in seen:
                continue
            seen.add(p.pid)
            try:
                for line in open(f"/proc/{p.pid}/numa_maps"):
                    for tok in line.split():
                        if tok.startswith("N") and "=" in tok and tok[1:tok.index("=")].isdigit():
                            tot[tok[:tok.index("=")]] = tot.get(tok[:tok.index("=")], 0) + int(tok[tok.index("=") + 1:])
            except OSError:
                continue
    return tot


def busiest_others(exclude_pids, n=8, seconds=1.0) -> list:
    """The n processes with the highest CPU use over `seconds` (and their RSS), excluding `exclude_pids`."""
    procs = []
    for p in psutil.process_iter(["pid"]):
        try:
            p.cpu_percent(None)
            procs.append(p)
        except psutil.Error:
            continue
    time.sleep(seconds)
    rows = []
    for p in procs:
        try:
            if p.pid in exclude_pids:
                continue
            rows.append({"pid": p.pid, "user": p.username(), "comm": p.name(), "cpu_pct": p.cpu_percent(None),
                         "rss_mb": p.memory_info().rss / 2 ** 20})
        except psutil.Error:
            continue
    rows.sort(key=lambda r: (-r["cpu_pct"], -r["rss_mb"]))
    return rows[:n]


def claimed_cpu_percent(mine: set, seconds: float = 1.0) -> float:
    """Busy percentage on the claimed cores (before the block starts, so this is other tenants' use)."""
    a = cpu_snapshot()
    time.sleep(seconds)
    b = cpu_snapshot()
    tot = idle = 0
    for c in a:
        if c in mine:
            tot += b[c][0] - a[c][0]
            idle += b[c][1] - a[c][1]
    return 100.0 * (1 - idle / tot) if tot else 0.0


def dev_run_ids(split_path: str) -> set:
    d = json.load(open(split_path))
    return {r for v in d["sources"].values() for r in v["dev"]}


def check_only_dev_runs(prep: str, split_path: str) -> None:
    """Refuse to time a prep directory that holds a run outside the frozen development split."""
    import pyarrow.parquet as pq
    dev = dev_run_ids(split_path)
    ids = pq.read_table(os.path.join(prep, "runs.parquet"), columns=["run_id"])["run_id"].to_pylist()
    extra = [r for r in ids if r not in dev]
    if extra:
        sys.exit("refusing to time %s: %d run ids are not development runs (first: %s); set PREREG_MERGED only after "
                 "the PREREG is merged" % (prep, len(extra), extra[0]))


class RssSampler:
    """Peak resident memory of the engine's processes (and their children) between reset() and peak()."""

    def __init__(self, pids, interval=0.05):
        """`pids`: a list of process ids or a callable returning one (evaluated at every sample)."""
        self.pids, self.interval = pids, interval
        self._peak = 0
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()

    def _rss(self):
        total = 0
        try:
            pids = self.pids() if callable(self.pids) else self.pids
        except Exception:
            pids = [os.getpid()]
        for pid in pids:
            try:
                p = psutil.Process(pid)
                total += p.memory_info().rss
                for c in p.children(recursive=True):
                    try:
                        total += c.memory_info().rss
                    except psutil.Error:
                        pass
            except (psutil.Error, ValueError):
                continue
        return total

    def _run(self):
        while not self._stop.wait(self.interval):
            try:
                self._peak = max(self._peak, self._rss())
            except Exception:
                pass

    def reset(self):
        self._peak = self._rss()

    def peak(self) -> int:
        return max(self._peak, self._rss())

    def stop(self):
        self._stop.set()


def run_query(eng, qdef, P, timeout):
    """Run one query and return the raw rows. Only the query call and the fetch of the rows are timed by the
    caller; normalization and the digest are computed afterwards (`norm_rows`, `digest`)."""
    qid, cls, title, sqlf, pyf = qdef
    if eng.supports_sql:
        sql = variants.rewrite(getattr(eng, "name", None), getattr(eng, "variant", None), qid, sqlf(eng.dialect, P), P)
        return eng.query(sql, timeout)
    return pyf(eng.docs_with_deadline(timeout), P)


def wait_for_load(limit, poll=30, max_wait=7200):
    waited = 0
    while os.getloadavg()[0] > limit:
        if waited >= max_wait:
            return waited, False
        time.sleep(poll)
        waited += poll
    return waited, True


def write_pauses(out, pauses, ctx, **where):
    for p in pauses:
        out.write(json.dumps({"record": "pause", **ctx, **where, **p}, sort_keys=True) + "\n")


def run_block(eng, E, layout, scale, workdir, prep, P, queries, out, ctx, timeout=600, n_warm=1, n_timed=5, disk="sda",
              tail=None):
    """Restart the engine, then time the queries. `eng` is a loaded or loadable engine instance factory result.

    A pause requested by the host guard is honoured before a run, never during one. Pauses and guard events
    are written to `out` ("pause", "hostguard_event"); a run during which the guard acted carries
    `guard_events` > 0."""
    rss = RssSampler(eng.pids)
    tail = tail or hostguard.EventTail()
    try:
        for qdef in queries:
            qid = qdef[0]
            timed_out = False
            for i in range(1 + n_warm + n_timed):
                kind = "cold" if i == 0 else ("warmup" if i <= n_warm else "timed")
                write_pauses(out, hostguard.wait_if_paused(), ctx, query_id=qid, run_index=i)
                rec = {"record": "query", **ctx, "query_id": qid, "run_index": i, "kind": kind}
                rss.reset()
                d0 = disk_counters(disk)
                t = time.perf_counter()
                rows = None
                try:
                    rows = run_query(eng, qdef, P, timeout)
                    rec["status"] = "ok"
                except TimeoutError:
                    rec["status"] = "timeout"
                    timed_out = True
                except Exception as e:
                    rec["status"] = "error"
                    rec["error"] = ("%s: %s" % (type(e).__name__, e))[:300]
                    timed_out = True
                rec["wall_ms"] = (time.perf_counter() - t) * 1000.0  # the timed window ends here
                rec.update(disk_delta(d0, disk_counters(disk)))
                rec["peak_rss_mb"] = rss.peak() / 2 ** 20
                if rows is not None:
                    rows = norm_rows(rows)
                    rec["rows"] = len(rows)
                    rec["digest"] = digest(rows)
                events = tail.new()
                rec["guard_events"] = len(events)
                out.write(json.dumps(rec, sort_keys=True) + "\n")
                for ev in events:
                    out.write(json.dumps({"record": "hostguard_event", **ctx, "query_id": qid, "run_index": i, **ev}, sort_keys=True) + "\n")
                out.flush()
                if timed_out:
                    break
    finally:
        rss.stop()


def git_info():
    repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    def g(*a):
        return subprocess.run(["git", "-C", repo, *a], capture_output=True, text=True).stdout.strip()
    return {"commit": g("rev-parse", "HEAD"), "harness_tree": g("rev-parse", "HEAD:harness"), "dirty": bool(g("status", "--porcelain", "--untracked-files=no"))}


def env_signature(rec: dict) -> dict:
    """The fields of an env record that must not change between a run and its resumptions."""
    return {k: rec.get(k) for k in ("prereg_merged", "params_sha256", "cores", "warm", "timed", "timeout_s", "load_limit",
                                    "plan_sha256", "queries", "max_foreign_io_mbps", "max_foreign_cpu_cores", "rerun_invalid", "excluded", "a0")} | \
        {"harness_tree": (rec.get("git") or {}).get("harness_tree")}  # not the HEAD commit: a doc-only commit may not block a resume


def block_name(key) -> str:
    return "%s_%s%s" % (key.engine, key.layout, "_" + key.variant if key.variant else "")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-root", required=True, help="DIR/<scale>/prep/*.parquet; engine files go to DIR/<scale>/engines/")
    ap.add_argument("--scales", default="dev")
    ap.add_argument("--engines", default=",".join("%s/%s" % x for x in ORDER),
                    help="comma list of engine/layout (ablation blocks: engine/layout/variant); development runs only")
    ap.add_argument("--plan", default="", help="JSON plan file (block order); required with PREREG_MERGED (the plan of A0.json)")
    ap.add_argument("--rounds", type=int, default=1)
    ap.add_argument("--out", required=True)
    ap.add_argument("--cores", required=True)
    ap.add_argument("--timeout", type=float, default=600)
    ap.add_argument("--load-limit", type=float, default=16)
    ap.add_argument("--build", action="store_true", help="load an engine/layout that is not (completely) on disk yet (not timed)")
    ap.add_argument("--unload", action="store_true", help="delete the engine files after the block")
    ap.add_argument("--queries", default="", help="comma list of query ids (default all)")
    ap.add_argument("--warm", type=int, default=1)
    ap.add_argument("--timed", type=int, default=5)
    ap.add_argument("--params", default="", help="JSON file with the query parameters (A0); required with PREREG_MERGED")
    ap.add_argument("--dev-split", default=os.path.join(REPO, "data", "splits", "dev_runs.json"))
    ap.add_argument("--disk", default="sda", help="block device whose I/O counters are recorded")
    ap.add_argument("--max-foreign-io-mbps", type=float, default=None,
                    help="a block is invalid above this foreign disk I/O (default: only record); registered: 20")
    ap.add_argument("--max-foreign-cpu-cores", type=float, default=None,
                    help="a block is invalid above this foreign CPU use in cores (default: only record); registered: 4")
    ap.add_argument("--rerun-invalid", action="store_true",
                    help="after all blocks, rerun once the blocks that exceed the thresholds; registered: always")
    ap.add_argument("--a0", default=os.path.join(REPO, prereg_a0.A0_RELPATH))
    a = ap.parse_args(argv)
    scales = a.scales.split(",")
    prereg = os.environ.get("PREREG_MERGED", "")
    # the blocks to time come from the plan (--plan, or built from --scales / --engines): the gate looks at them
    if a.plan:
        plan = schedule.load_plan(a.plan)
    else:
        sel = {tuple(x.split("/")) + (None,) * (3 - len(x.split("/"))) for x in a.engines.split(",")}
        plan = schedule.build_plan(scales, [o for o in ALL_ORDER if o in sel], a.rounds)
    plan_scales = sorted({k.scale for k in plan})
    if any(s != "dev" for s in plan_scales) and not prereg:
        sys.exit("refusing to time a scale other than 'dev' (plan scales: %s): set PREREG_MERGED to the merged PREREG commit" % plan_scales)
    if not prereg:
        for sc in plan_scales:
            check_only_dev_runs(os.path.join(a.data_root, sc, "prep"), a.dev_split)
    mine = parse_cores(a.cores)
    os.sched_setaffinity(0, mine)
    assert os.sched_getaffinity(0) == mine, "could not pin to the claimed cores"
    a0 = None
    if prereg:
        a0 = prereg_a0.check_registered_run(
            REPO, prereg_commit=prereg, params_path=a.params, plan_path=a.plan, cores_spec=a.cores, rounds=a.rounds,
            warm=a.warm, timed=a.timed, timeout=a.timeout, load_limit=a.load_limit, queries_all=not a.queries,
            max_foreign_io_mbps=a.max_foreign_io_mbps, max_foreign_cpu_cores=a.max_foreign_cpu_cores, a0_path=a.a0)
        prereg = a0["prereg_commit"]
        settings.check_registered()  # after the pinning: the thread count is the number of pinned cores
        a.max_foreign_io_mbps = prereg_a0.REGISTERED["max_foreign_io_mbps"]
        a.max_foreign_cpu_cores = prereg_a0.REGISTERED["max_foreign_cpu_cores"]
        a.rerun_invalid = True
        a.unload = True  # the disk budget (k) assumes one block on disk at a time
    fixed_params = json.load(open(a.params)) if a.params else None
    queries = [q for q in QUERIES if not a.queries or q[0] in a.queries.split(",")]
    plan, excluded = prereg_a0.apply_exclusions(plan, a0)
    plan_sha = hashlib.sha256(json.dumps([list(k) for k in plan]).encode()).hexdigest()
    git = git_info()
    env_rec = {"record": "env", "host": socket.gethostname(), "platform": platform.platform(),
               "cores": sorted(mine), "affinity": sorted(os.sched_getaffinity(0)), "git": git,
               "prereg_merged": prereg or None, "timeout_s": a.timeout, "load_limit": a.load_limit,
               "engine_settings_configured": settings.effective(),
               "hostguard_env": {k: v for k, v in os.environ.items() if k.startswith("HOSTGUARD_")},
               "params_file": a.params or None, "disk_device": a.disk,
               "params_sha256": hashlib.sha256(open(a.params, "rb").read()).hexdigest() if a.params else None,
               "warm": a.warm, "timed": a.timed, "scales": sorted({k.scale for k in plan}), "rounds": a.rounds,
               "queries": [q[0] for q in queries], "plan": [k._asdict() for k in plan], "plan_sha256": plan_sha,
               "excluded": excluded,
               "order": ["%s/%s" % (k.engine, k.layout) for k in plan], "k": a0["k"] if a0 else None,
               "a0": {"code_id": a0["code_id"], "plan": a0["plan"], "k": a0["k"], "x2_postgres": a0["x2_postgres"],
                      "prereg_commit": a0["prereg_commit"], "cores": a0["cores"]} if a0 else None,
               "max_foreign_io_mbps": a.max_foreign_io_mbps, "max_foreign_cpu_cores": a.max_foreign_cpu_cores,
               "rerun_invalid": a.rerun_invalid, "python": platform.python_version()}
    # resume: keep the finished blocks, mark or move the unfinished ones
    ev_path = os.environ.get("HOSTGUARD_EVENTS")
    events = hostguard.EventTail(ev_path).new() if ev_path else []
    env_rec["torn_tail_set_aside"] = schedule.repair_torn_tail(a.out)  # a cut last line after a crash
    records = schedule.read_records(a.out)
    schedule.quarantine_unfinished(a.out, schedule.scan_output(records), events)
    records = schedule.read_records(a.out)
    prior_envs = [r for r in records if r.get("record") == "env"]
    if prior_envs and env_signature(prior_envs[0]) != env_signature(env_rec):
        diff = {k: (env_signature(prior_envs[0])[k], v) for k, v in env_signature(env_rec).items() if env_signature(prior_envs[0])[k] != v}
        sys.exit("cannot resume %s: the run differs from the one that started it (first record, now): %s" % (a.out, diff))
    env_rec["resumed"] = len(prior_envs)
    out = open(a.out, "a")
    out.write(json.dumps(env_rec, sort_keys=True) + "\n")
    out.flush()
    tail = hostguard.EventTail(ev_path, start_at_end=True)
    old_term = None
    try:  # a SIGTERM runs the cleanup below (engines are closed) instead of orphaning servers
        old_term = signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(128 + signum))
    except ValueError:  # not the main thread
        pass
    ctl = types.SimpleNamespace(a=a, out=out, tail=tail, mine=mine, git=git, prereg=prereg, a0=a0, queries=queries,
                                fixed_params=fixed_params, registered=bool(a0))
    try:
        state = schedule.scan_output(schedule.read_records(a.out))
        queue = collections.deque(schedule.pending(plan, state))
        while queue:
            key, attempt = queue.popleft()
            status, _ = execute_block(ctl, key, attempt)
            if status == "deferred":  # waited 2 h for the load to fall: to the end of the plan, never skipped
                queue.append((key, attempt))
        if a.rerun_invalid and (a.max_foreign_io_mbps is not None or a.max_foreign_cpu_cores is not None):
            state = schedule.scan_output(schedule.read_records(a.out))
            thr = (a.max_foreign_io_mbps, a.max_foreign_cpu_cores)
            rerun = collections.deque(schedule.invalid_blocks(plan, state, lambda r: bool(interference.invalid_reasons(r, *thr))))
            announced = set()
            while rerun:
                key, attempt = rerun.popleft()
                first = next(x for x in state[key] if x.done)
                if key not in announced:
                    announced.add(key)
                    out.write(json.dumps({"record": "block_invalid", **key._asdict(), "attempt": first.n,
                                          "reasons": interference.invalid_reasons(first.after, *thr), "thresholds": list(thr)},
                                         sort_keys=True) + "\n")
                status, after = execute_block(ctl, key, attempt)
                if status == "deferred":  # the load that invalidated the block may still be there: to the end, never skipped
                    rerun.append((key, attempt))
                    continue
                bad = interference.invalid_reasons(after, *thr) if after else ["no valid rerun"]
                if bad:
                    out.write(json.dumps({"record": "block_flagged", **key._asdict(), "attempt": attempt, "reasons": bad,
                                          "thresholds": list(thr)}, sort_keys=True) + "\n")
                out.flush()
    finally:
        if old_term is not None:
            signal.signal(signal.SIGTERM, old_term)


def execute_block(ctl, key, attempt):
    """One block attempt. Returns (status, after record): status in done, error, skipped, deferred.

    A failure is recorded in the after record (status "error: ...") and does not stop the schedule; the
    engine is closed in every case. A SystemExit (refusal in registered mode) propagates."""
    a, out, mine = ctl.a, ctl.out, ctl.mine
    ename, layout, scale, rnd = key.engine, key.layout, key.scale, key.round
    base_prep = os.path.join(a.data_root, scale, "prep")
    prep = os.path.join(a.data_root, scale, variants.prep_subdir(ename, key.variant))  # Parquet compression variants
    P = ctl.fixed_params if ctl.fixed_params is not None else derive_params(base_prep)
    hostguard.checkpoint()
    waited, ok = wait_for_load(a.load_limit)
    ctx = {"host": socket.gethostname(), "engine": ename, "layout": layout, "variant": key.variant, "scale": scale, "round": rnd,
           "attempt": attempt, "git_commit": ctl.git["commit"], "prereg_merged": ctl.prereg or None}
    if not ok:
        out.write(json.dumps({"record": "block", "phase": "deferred", **ctx, "ts": time.time(), "waited_for_load_s": waited,
                              "status": "deferred: load average stayed above the limit; moved to the end of the plan"},
                             sort_keys=True) + "\n")
        out.flush()
        return "deferred", None
    write_pauses(out, hostguard.wait_if_paused() + hostguard.drain_pauses(), ctx, phase="before_block")
    out.write(json.dumps({"record": "block", "phase": "start", **ctx, "ts": time.time()}, sort_keys=True) + "\n")
    out.flush()
    eng = None
    mon = interference.Monitor(pids=lambda: eng.pids() if eng is not None else [], disk=a.disk, claimed=mine).start()
    load = os.getloadavg()
    block = {"record": "block", "phase": "before", **ctx, "ts": time.time(), "load1": load[0], "load5": load[1], "load15": load[2],
             "other_tenant_cpu_pct": other_cpu_percent(mine), "cpu_pressure_avg10": cpu_pressure(),
             "claimed_cores_busy_pct": claimed_cpu_percent(mine),
             "busiest_other_processes": busiest_others({os.getpid()}),
             "mem_available_gb": psutil.virtual_memory().available / 2 ** 30,
             "numa_before": numa_snapshot(), "disk_before": disk_counters(a.disk),
             "waited_for_load_s": waited}
    workdir = os.path.join(a.data_root, scale, "engines", block_name(key))
    E = engine_class(ename)
    result = ("error", None)

    def finish(status, extra=None):
        rec = {"record": "block", "phase": "after", **ctx, "ts": time.time(), "status": status, **mon.stop(), **(extra or {})}
        out.write(json.dumps(rec, sort_keys=True) + "\n")
        out.flush()
        return rec

    try:
        eng = E(layout, workdir, key.variant)
        eng.prep_dir = prep
        if ctl.registered and ename != "parquet":
            # registered: every block loads its own data in this run (ingest time comes only from these loads)
            block["rebuilt_because"] = "registered run: reload"
            eng.destroy()
            need_load = True
        else:
            need_load = ename != "parquet" and not eng.exists()
            if need_load and not a.build:
                reason = "not loaded (use --build)" if not eng._data_present() else \
                    "partial or invalid load (%s); use --build to rebuild" % eng.exists_reason
                mon.stop()
                rec = {"record": "block", "phase": "after", **ctx, "ts": time.time(), "status": "skipped: " + reason}
                out.write(json.dumps(rec, sort_keys=True) + "\n")
                out.flush()
                return "skipped", rec
            if need_load:
                block["rebuilt_because"] = eng.exists_reason
        if need_load:
            eng.timed_load(prep)
            load_pauses = hostguard.drain_pauses()
            write_pauses(out, load_pauses, ctx, phase="load")
            block["load_seconds"] = eng.load_seconds
            block["load_paused_s"] = sum(p["end"] - p["start"] for p in load_pauses)
            eng.close()
            eng = E(layout, workdir, key.variant)
            eng.prep_dir = prep
        # restart: a fresh instance attached to the data on disk
        if ename == "parquet":
            eng.timed_load(prep)  # views over the Parquet files
        else:
            eng.open()
        block["verified_counts"] = eng.verify_loaded(prep)  # LoadError: the block fails, nothing is timed
        block["load_marker"] = eng.loaded_info() if ename != "parquet" else None
        ctx["engine_version"] = eng.version()
        if ctl.registered:
            prereg_a0.check_engine_version(ename, ctx["engine_version"])
        block["engine_version"] = ctx["engine_version"]
        block["engine_settings"] = eng.settings()
        if ctl.registered:  # a setting that did not take effect is found now, not after the run
            bad = settings.check_live(ename, block["engine_settings"])
            if bad:  # a registered run stops at the first such block (as for an engine version), nothing more is loaded
                block["status"] = "refused: live engine settings differ from PREREG: %s" % bad
                out.write(json.dumps(block, sort_keys=True) + "\n")
                out.flush()
                raise SystemExit("refusing the registered run: live engine settings differ from PREREG (%s/%s): %s" % (ename, key.layout, bad))
        block["engine_process"] = eng.process_info()
        block["size_bytes"] = eng.size_bytes()  # the engine's own report
        try:
            block["du_bytes"] = hostguard.dir_bytes(workdir)  # and du of the engine directory
        except hostguard.DuError as e:
            block["du_bytes"], block["du_error"] = None, str(e)[:200]
        out.write(json.dumps(block, sort_keys=True) + "\n")
        run_block(eng, E, layout, scale, workdir, prep, P, ctl.queries, out, ctx, a.timeout, a.warm, a.timed, a.disk, ctl.tail)
        after = os.getloadavg()
        rec = finish("done", {"load1": after[0], "other_tenant_cpu_pct": other_cpu_percent(mine, 1.0),
                              "numa_after": numa_snapshot(), "disk_after": disk_counters(a.disk),
                              "engine_numa_pages": numa_pages(eng.pids()),
                              "mem_available_gb": psutil.virtual_memory().available / 2 ** 30})
        result = ("done", rec)
    except Exception as e:  # recorded; the schedule goes on with the next block
        rec = finish("error: %s: %s" % (type(e).__name__, str(e)[:300]))
        result = ("error", rec)
    finally:
        mon.stop()
        if eng is not None:
            try:
                eng.close()
            except Exception as e:
                out.write(json.dumps({"record": "block", "phase": "cleanup", **ctx, "status": "error: close failed: %s: %s" % (
                    type(e).__name__, str(e)[:300])}, sort_keys=True) + "\n")
                out.flush()
            if a.unload:
                eng.destroy()
    return result


def readout(path, reference=None, allow_incomplete=False):
    """See harness.bench.readout (duplicate, completeness and digest checks)."""
    from harness.bench import readout as _r
    return _r.readout(path, reference, allow_incomplete)


if __name__ == "__main__":
    main()
