"""Resource guard for work on a shared host (fuxin claim: cores, 64 GB RAM, 90 GB under one directory,
pause when the filesystem has less than 20 GB free).

Three parts:
 - `checkpoint()`: called by the loaders between batches. It blocks while the disk guard is violated.
 - `GuardedProcessGroup` / `run_guarded()`: an external watcher for a child process group. When the guard
   is violated it REQUESTS a pause (a flag file, `HOSTGUARD_PAUSE_FILE`); it never stops a process, because
   a stopped query would be timed with the pause inside. It sends SIGKILL immediately when the resident
   memory exceeds the RAM ceiling. Every request, release and kill is appended to the events file
   (`HOSTGUARD_EVENTS`, JSON lines).
 - `wait_if_paused()` / `EventTail`: used by the timing loop. It honours a pause request only between
   queries and returns the pauses (start, end, reason) so that they are written to the timing JSONL.
Environment (read by `checkpoint()` and `limits_from_env()`):
 HOSTGUARD_ROOT      directory whose size is limited (unset: no guard)
 HOSTGUARD_FS        path on the filesystem whose free space is checked (default HOSTGUARD_ROOT)
 HOSTGUARD_MIN_FREE_GB (20), HOSTGUARD_MAX_DIR_GB (90), HOSTGUARD_MAX_RSS_GB (64)
 HOSTGUARD_MIN_AVAIL_GB (0 = off): pause while the host's available memory is below this (3090: 16)
 HOSTGUARD_LOG       file for guard messages (text)
 HOSTGUARD_PAUSE_FILE  flag file: exists while the watcher asks the child to pause (set by `run_guarded`)
 HOSTGUARD_EVENTS    JSON-lines file of pause requests, releases and kills (set by `run_guarded`)
 HOSTGUARD_REGISTRY  JSON list of postmaster.pid files of servers outside the guarded group (PostgreSQL);
                     their process trees count towards the RAM ceiling and are killed with the group
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import threading
import time


def _env_float(name, default):
    return float(os.environ.get(name, default))


class DuError(RuntimeError):
    """`du` failed (non-zero exit or no output): the directory size is unknown."""


def dir_bytes(path: str, retries: int = 3, wait: float = 0.5) -> int:
    """Size of `path` in bytes. `du -sb` exits 1 when a file vanishes during the walk (merges, temp files):
    retry, then raise DuError. An unknown size is never reported as 0."""
    last = ""
    for i in range(retries):
        r = subprocess.run(["du", "-sb", path], capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip():
            return int(r.stdout.split()[0])
        last = "rc=%s %s" % (r.returncode, (r.stderr or "").strip()[:200])
        if i + 1 < retries:
            time.sleep(wait)
    raise DuError("du -sb %s failed: %s" % (path, last))


_DIR_CACHE = {}


def reset_cache() -> None:
    _DIR_CACHE.clear()


def violation(root: str, fs: str, min_free_gb: float, max_dir_gb: float, min_avail_gb: float = 0.0) -> str:
    """Return a reason string if the guard is violated, else ''."""
    free = shutil.disk_usage(fs).free / 1e9
    if free < min_free_gb:
        return "free space %.1f GB < %.1f GB on %s" % (free, min_free_gb, fs)
    if min_avail_gb:
        import psutil
        avail = psutil.virtual_memory().available / 1e9
        if avail < min_avail_gb:
            return "available memory %.1f GB < %.1f GB" % (avail, min_avail_gb)
    now = time.monotonic()
    t, n = _DIR_CACHE.get(root, (0.0, 0))
    if now - t > 20:  # du on a big tree is slow: refresh every 20 s
        try:
            n = dir_bytes(root)
        except DuError as e:  # fail closed: an unknown size counts as a violation, and is not cached
            return "directory size unknown: %s" % e
        t = now
        _DIR_CACHE[root] = (t, n)
    if n / 1e9 > max_dir_gb:
        return "directory %s is %.1f GB > %.1f GB" % (root, n / 1e9, max_dir_gb)
    return ""


def _log(msg: str) -> None:
    line = "%s %s\n" % (time.strftime("%Y-%m-%dT%H:%M:%S"), msg)
    p = os.environ.get("HOSTGUARD_LOG")
    if p:
        with open(p, "a") as f:
            f.write(line)


PAUSES = []  # pauses taken inside checkpoint(): {"start", "end", "reason", "where"}; drained by the timing loop


def drain_pauses() -> list:
    out = list(PAUSES)
    PAUSES.clear()
    return out


def checkpoint(poll: float = 10.0, max_wait: float = 6 * 3600) -> None:
    """Block while the disk guard is violated (no-op when HOSTGUARD_ROOT is unset). Every wait is appended
    to `PAUSES` (start and end are epoch seconds)."""
    root = os.environ.get("HOSTGUARD_ROOT")
    if not root:
        return
    fs = os.environ.get("HOSTGUARD_FS", root)
    mn, mx = _env_float("HOSTGUARD_MIN_FREE_GB", 20), _env_float("HOSTGUARD_MAX_DIR_GB", 90)
    av = _env_float("HOSTGUARD_MIN_AVAIL_GB", 0)
    waited = 0.0
    start, first = None, ""
    while True:
        why = violation(root, fs, mn, mx, av)
        if not why:
            if start is not None:
                PAUSES.append({"start": start, "end": time.time(), "reason": first, "where": "checkpoint"})
            return
        if start is None:
            start, first = time.time(), why
        _log("PAUSED: " + why)
        if waited >= max_wait:
            PAUSES.append({"start": start, "end": time.time(), "reason": first, "where": "checkpoint"})
            raise RuntimeError("disk guard not cleared after %.0f s: %s" % (waited, why))
        time.sleep(poll)
        waited += poll


def pause_request():
    """The pending pause request ({"reason", "since"}) or None. Reads HOSTGUARD_PAUSE_FILE."""
    p = os.environ.get("HOSTGUARD_PAUSE_FILE")
    if not p:
        return None
    try:
        with open(p) as f:
            return json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):  # the file is being written
        return {"reason": "unreadable pause file", "since": time.time()}


def wait_if_paused(poll: float = 1.0, max_wait: float = 6 * 3600) -> list:
    """Honour a pause request. Call between queries only, never inside a timed window.
    Returns [] when no pause was pending, else [{"start", "end", "reason", "where"}]."""
    req = pause_request()
    if req is None:
        return []
    start, reason, waited = time.time(), req.get("reason", ""), 0.0
    while pause_request() is not None:
        if waited >= max_wait:
            raise RuntimeError("pause request not cleared after %.0f s: %s" % (waited, reason))
        time.sleep(poll)
        waited += poll
    return [{"start": start, "end": time.time(), "reason": reason, "where": "between_queries"}]


def _event(path, **ev) -> None:
    if not path:
        return
    ev["ts"] = time.time()
    with open(path, "a") as f:
        f.write(json.dumps(ev, sort_keys=True) + "\n")


class EventTail:
    """Reads the events file from where the last call stopped. Events in `seen` ((ts, event) pairs
    already copied to a timing JSONL) are skipped."""

    def __init__(self, path=None, seen=(), start_at_end=False):
        self.path = path or os.environ.get("HOSTGUARD_EVENTS")
        self.pos, self.seen = 0, set(seen)
        if start_at_end and self.path and os.path.exists(self.path):
            self.pos = os.path.getsize(self.path)

    def new(self) -> list:
        if not self.path or not os.path.exists(self.path):
            return []
        out = []
        with open(self.path, "rb") as f:
            f.seek(self.pos)
            data = f.read()
        end = data.rfind(b"\n") + 1  # a line still being written stays for the next call
        self.pos += end
        for line in data[:end].decode().splitlines():
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if (ev.get("ts"), ev.get("event")) not in self.seen:
                self.seen.add((ev.get("ts"), ev.get("event")))
                out.append(ev)
        return out


def register_pidfile(path: str) -> None:
    """Tell the watcher about a server that runs outside the guarded process group (PostgreSQL's postmaster
    starts its own session). `path` is the postmaster.pid file; the watcher reads the pid from it at every
    check and counts and kills the process tree. No-op without HOSTGUARD_REGISTRY."""
    reg = os.environ.get("HOSTGUARD_REGISTRY")
    if not reg:
        return
    cur = _read_registry(reg)
    if path not in cur:
        _write_registry(reg, cur + [path])


def unregister_pidfile(path: str) -> None:
    reg = os.environ.get("HOSTGUARD_REGISTRY")
    if not reg:
        return
    _write_registry(reg, [p for p in _read_registry(reg) if p != path])


def _read_registry(reg: str) -> list:
    try:
        with open(reg) as f:
            return list(json.load(f))
    except (OSError, ValueError):
        return []


def _write_registry(reg: str, paths: list) -> None:
    tmp = reg + ".tmp"
    with open(tmp, "w") as f:
        json.dump(paths, f)
    os.replace(tmp, reg)


def _registered_roots(reg) -> list:
    """Pids of the registered servers (first line of each pid file; a pgserver pid may be negative)."""
    out = []
    for path in _read_registry(reg) if reg else []:
        try:
            out.append(abs(int(open(path).readline())))
        except (OSError, ValueError):
            continue
    return out


def guarded_processes(pgid: int, registry: str = None) -> list:
    """psutil processes in the group `pgid` plus the process trees of the registered servers (no duplicates)."""
    import psutil
    seen, procs = set(), []

    def add(p):
        if p.pid not in seen:
            seen.add(p.pid)
            procs.append(p)

    for p in psutil.process_iter(["pid"]):
        try:
            if os.getpgid(p.info["pid"]) == pgid:
                add(p)
        except Exception:
            continue
    for pid in _registered_roots(registry):
        try:
            root = psutil.Process(pid)
            add(root)
            for c in root.children(recursive=True):
                add(c)
        except psutil.Error:
            continue
    return procs


def group_rss(pgid: int, registry: str = None) -> int:
    total = 0
    for p in guarded_processes(pgid, registry):
        try:
            total += p.memory_info().rss
        except Exception:
            continue
    return total


def kill_guarded(pgid: int, registry: str = None) -> None:
    """SIGKILL the group and the registered server trees."""
    import psutil
    procs = guarded_processes(pgid, registry)
    try:
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    for p in procs:
        try:
            p.send_signal(signal.SIGKILL)
        except psutil.Error:
            pass


class GuardedProcessGroup(threading.Thread):
    """Watch the process group `pgid`. When the guard is violated, request a pause (flag file); the child
    honours it between queries. Kill the group at once above the RAM ceiling."""

    def __init__(self, pgid: int, root: str, fs: str = None, min_free_gb=20.0, max_dir_gb=90.0, max_rss_gb=64.0,
                 interval=5.0, min_avail_gb=0.0, pause_file: str = None, events: str = None, registry: str = None):
        super().__init__(daemon=True)
        self.pgid, self.root, self.fs = pgid, root, fs or root
        self.min_free_gb, self.max_dir_gb, self.max_rss_gb, self.interval = min_free_gb, max_dir_gb, max_rss_gb, interval
        self.min_avail_gb = min_avail_gb
        self.pause_file, self.events, self.registry = pause_file, events, registry
        self.stop_flag = threading.Event()
        self.pause_requested = False
        self.killed_for_rss = False
        self.peak_rss = 0

    def _request_pause(self, why: str) -> None:
        _log("PAUSE REQUEST: " + why)
        _event(self.events, event="pause_request", reason=why)
        if self.pause_file:
            tmp = self.pause_file + ".tmp"
            with open(tmp, "w") as f:
                json.dump({"reason": why, "since": time.time()}, f)
            os.replace(tmp, self.pause_file)
        self.pause_requested = True

    def _release_pause(self) -> None:
        _log("PAUSE RELEASED: guard cleared")
        _event(self.events, event="pause_release")
        if self.pause_file:
            try:
                os.remove(self.pause_file)
            except FileNotFoundError:
                pass
        self.pause_requested = False

    def run(self):
        while not self.stop_flag.wait(self.interval):
            try:
                rss = group_rss(self.pgid, self.registry)
                self.peak_rss = max(self.peak_rss, rss)
                if rss / 1e9 > self.max_rss_gb:
                    why = "group RSS %.1f GB > %.1f GB" % (rss / 1e9, self.max_rss_gb)
                    _log("KILL: " + why)
                    _event(self.events, event="kill", reason=why, rss_gb=rss / 1e9)
                    self.killed_for_rss = True
                    kill_guarded(self.pgid, self.registry)
                    return
                why = violation(self.root, self.fs, self.min_free_gb, self.max_dir_gb, self.min_avail_gb)
                if why and not self.pause_requested:
                    self._request_pause(why)
                elif not why and self.pause_requested:
                    self._release_pause()
            except ProcessLookupError:
                return
            except Exception as e:  # keep guarding
                _log("guard error: %r" % e)

    def stop(self):
        self.stop_flag.set()


def run_guarded(cmd: list, cores: str = "", root: str = None, **limits) -> int:
    """Run `cmd` in its own process group under `taskset -c cores` with the guard attached."""
    full = (["taskset", "-c", cores] if cores else []) + cmd
    root = root or os.getcwd()
    gdir = os.path.join(root, ".hostguard")
    os.makedirs(gdir, exist_ok=True)
    pause_file = os.path.join(gdir, "pause_%d.json" % os.getpid())
    events = os.environ.get("HOSTGUARD_EVENTS") or os.path.join(gdir, "events.jsonl")
    registry = os.path.join(gdir, "registry_%d.json" % os.getpid())
    _write_registry(registry, [])
    env = dict(os.environ, HOSTGUARD_PAUSE_FILE=pause_file, HOSTGUARD_EVENTS=events, HOSTGUARD_WRAPPER_PID=str(os.getpid()),
               HOSTGUARD_REGISTRY=registry)
    p = subprocess.Popen(full, start_new_session=True, env=env)
    g = GuardedProcessGroup(os.getpgid(p.pid), root, pause_file=pause_file, events=events, registry=registry, **limits)
    g.start()
    try:
        return p.wait()
    finally:
        g.stop()
        for f in (pause_file, registry):
            if os.path.exists(f):
                os.remove(f)


if __name__ == "__main__":
    import argparse
    import sys
    ap = argparse.ArgumentParser(description="run a command under the host guard: python -m harness.hostguard --root DIR [--cores LIST] -- cmd ...")
    ap.add_argument("--root", required=True)
    ap.add_argument("--fs", default=None)
    ap.add_argument("--cores", default="")
    ap.add_argument("--min-free-gb", type=float, default=20)
    ap.add_argument("--max-dir-gb", type=float, default=90)
    ap.add_argument("--max-rss-gb", type=float, default=64)
    ap.add_argument("--min-avail-gb", type=float, default=0)
    ap.add_argument("cmd", nargs=argparse.REMAINDER)
    a = ap.parse_args()
    cmd = a.cmd[1:] if a.cmd and a.cmd[0] == "--" else a.cmd
    os.environ.update(HOSTGUARD_ROOT=a.root, HOSTGUARD_FS=a.fs or a.root, HOSTGUARD_MIN_FREE_GB=str(a.min_free_gb),
                      HOSTGUARD_MAX_DIR_GB=str(a.max_dir_gb), HOSTGUARD_MAX_RSS_GB=str(a.max_rss_gb), HOSTGUARD_MIN_AVAIL_GB=str(a.min_avail_gb))
    sys.exit(run_guarded(cmd, a.cores, a.root, fs=a.fs or a.root, min_free_gb=a.min_free_gb, max_dir_gb=a.max_dir_gb,
                         max_rss_gb=a.max_rss_gb, min_avail_gb=a.min_avail_gb))


def attach(pgid: int, root: str, **limits) -> None:
    """Guard an already running process group until it ends (python -m harness.hostguard.attach)."""
    g = GuardedProcessGroup(pgid, root, **limits)
    g.start()
    while True:
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            break
        time.sleep(5)
    g.stop()
