"""Interference record of a block (PREREG v1 section 3).

Per block, from the start of the block to its end:
 foreign_cpu_cores_node0  average number of busy cores used by other tenants on the logical cores of NUMA node 0
                        (/sys/devices/system/node/node0/cpulist, read when the monitor starts): per-core busy time
                        from /proc/stat on those cores minus the CPU time of our process tree and our servers.
                        This is the number of the interference rule (PROCTOR on node 1 does not count)
 foreign_cpu_cores      the same for all cores of the host (extra field)
 foreign_cpu_cores_claimed  the same restricted to the claimed cores (extra field)
 foreign_io_read_mb, foreign_io_write_mb, foreign_io_mbps
                        bytes read from and written to the block device that our processes did not cause:
                        /proc/diskstats delta minus the sum of read_bytes / write_bytes of our processes
                        (/proc/<pid>/io)
"Ours" = the process tree of the timing process, the process trees of the engine servers (`pids()`; the
PostgreSQL postmaster runs in its own session) and every process seen in these trees during the block.
A monitor thread samples every `interval` seconds and keeps the largest counter value seen for each pid, so
a process that exits during the block still counts.
"""
from __future__ import annotations

import os
import threading
import time

import psutil

CLK = os.sysconf("SC_CLK_TCK")


def node0_cpus(path: str = "/sys/devices/system/node/node0/cpulist"):
    """Logical cores of NUMA node 0, or None when the host has no NUMA sysfs."""
    try:
        from harness.prereg_a0 import parse_core_list
        return set(parse_core_list(open(path).read().strip()))
    except (OSError, ValueError):
        return None


def _stat_busy(claimed=None, node0=None):
    """Busy jiffies (not idle, not iowait) summed over all cpus, over `claimed` cpus and over `node0` cpus.
    Without `node0` (no NUMA sysfs) the third number is the host total."""
    tot = cl = n0 = 0
    for line in open("/proc/stat"):
        if line.startswith("cpu") and line[3].isdigit():
            f = line.split()
            v = list(map(int, f[1:9]))
            busy = v[0] + v[1] + v[2] + v[5] + v[6] + v[7]  # user nice system irq softirq steal
            tot += busy
            c = int(f[0][3:])
            if claimed is not None and c in claimed:
                cl += busy
            if node0 is None or c in node0:
                n0 += busy
    return tot, cl, n0


def _diskstats(dev):
    try:
        for line in open("/proc/diskstats"):
            f = line.split()
            if f[2] == dev:
                return int(f[5]) * 512, int(f[9]) * 512  # bytes read, bytes written
    except OSError:
        pass
    return None


def _proc_cpu(p):
    """(own CPU seconds, CPU seconds of reaped children) of a process."""
    t = p.cpu_times()
    return t.user + t.system, t.children_user + t.children_system


def _proc_io(p):
    try:
        io = p.io_counters()
        return io.read_bytes, io.write_bytes
    except (psutil.Error, AttributeError):
        return None


class Monitor:
    """Samples the host and our processes between start() and stop(); stop() returns the record."""

    def __init__(self, pids=None, disk="sda", claimed=None, interval=0.5, node0="auto"):
        """`pids`: callable returning the server pids to count as ours (in addition to this process tree).
        `node0`: the cores of NUMA node 0 ("auto": read from sysfs; None: no NUMA, use all cores)."""
        self.pids, self.disk, self.claimed, self.interval = pids, disk, claimed, interval
        self.node0 = node0_cpus() if node0 == "auto" else node0
        self._result = None
        self.cpu = {}  # pid -> {"ppid", "own0", "own1", "ch0", "ch1"}: first and largest value of own / reaped-children CPU
        self.alive = set()
        self.seen_io, self.first_io = {}, {}
        self._stop = threading.Event()
        self._t = None
        self.samples = 0

    def _ours(self):
        roots = {os.getpid()}
        try:
            roots |= set(self.pids() if callable(self.pids) else (self.pids or ()))
        except Exception:
            pass
        procs = {}
        for r in roots:
            try:
                p = psutil.Process(r)
                procs[p.pid] = p
                for c in p.children(recursive=True):
                    procs[c.pid] = c
            except psutil.Error:
                continue
        return procs

    def _sample(self):
        ours = self._ours()
        self.alive = set(ours)
        for pid, p in ours.items():
            try:
                own, ch = _proc_cpu(p)
                try:
                    ppid = p.ppid()
                except (psutil.Error, AttributeError):
                    ppid = None
                e = self.cpu.setdefault(pid, {"own0": own, "ch0": ch, "own1": own, "ch1": ch})
                e["ppid"] = ppid
                e["own1"], e["ch1"] = max(e["own1"], own), max(e["ch1"], ch)
                io = _proc_io(p)
                if io is not None:
                    self.first_io.setdefault(pid, io)
                    old = self.seen_io.get(pid, (0, 0))
                    self.seen_io[pid] = (max(old[0], io[0]), max(old[1], io[1]))
            except psutil.Error:
                continue
        self.samples += 1

    def _tree_cpu(self) -> float:
        """CPU seconds of our processes, each CPU second once. Per pid: own time (utime + stime) and the time of
        reaped children (cutime + cstime). A child that was sampled live and then reaped by a parent of ours is in
        both its own time and the parent's reaped-children time: its own and reaped-children increase is taken
        off the parent's reaped-children increase."""
        total = 0.0
        for e in self.cpu.values():
            total += (e["own1"] - e["own0"]) + (e["ch1"] - e["ch0"])
        for pid, e in self.cpu.items():
            if pid not in self.alive and e.get("ppid") in self.cpu:
                total -= (e["own1"] - e["own0"]) + (e["ch1"] - e["ch0"])
        return max(total, 0.0)

    def _run(self):
        while not self._stop.wait(self.interval):
            try:
                self._sample()
            except Exception:
                pass

    def start(self):
        self.t0 = time.monotonic()
        self.stat0 = _stat_busy(self.claimed, self.node0)
        self.disk0 = _diskstats(self.disk)
        self._sample()
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()
        return self

    def stop(self) -> dict:
        """Stop sampling and return the record (the same record on every later call)."""
        if getattr(self, "_result", None) is None:
            self._result = self._finish()
        return self._result

    def _finish(self) -> dict:
        self._stop.set()
        if self._t:
            self._t.join(timeout=5)
        self._sample()
        secs = max(time.monotonic() - self.t0, 1e-9)
        stat1 = _stat_busy(self.claimed, self.node0)
        disk1 = _diskstats(self.disk)
        ours_cpu = self._tree_cpu()  # seconds
        host = (stat1[0] - self.stat0[0]) / CLK
        rec = {"block_seconds": secs, "foreign_cpu_cores": max(0.0, host - ours_cpu) / secs,
               "foreign_cpu_cores_node0": max(0.0, (stat1[2] - self.stat0[2]) / CLK - ours_cpu) / secs,
               "node0_cpus": sorted(self.node0) if self.node0 is not None else None,
               "our_cpu_cores": ours_cpu / secs, "interference_samples": self.samples}
        if self.claimed is not None:
            rec["foreign_cpu_cores_claimed"] = max(0.0, (stat1[1] - self.stat0[1]) / CLK - ours_cpu) / secs
        if self.disk0 is not None and disk1 is not None:
            our_r = sum(self.seen_io[p][0] - self.first_io.get(p, (0, 0))[0] for p in self.seen_io)
            our_w = sum(self.seen_io[p][1] - self.first_io.get(p, (0, 0))[1] for p in self.seen_io)
            fr = max(0, disk1[0] - self.disk0[0] - our_r) / 2 ** 20
            fw = max(0, disk1[1] - self.disk0[1] - our_w) / 2 ** 20
            rec.update({"foreign_io_read_mb": fr, "foreign_io_write_mb": fw, "foreign_io_mbps": (fr + fw) / secs})
        else:
            rec.update({"foreign_io_read_mb": None, "foreign_io_write_mb": None, "foreign_io_mbps": None})
        return rec


def invalid_reasons(rec: dict, max_io_mbps=None, max_cpu_cores=None) -> list:
    """Reasons why a block record is invalid under the thresholds (an empty list: valid, or no threshold)."""
    out = []
    io = rec.get("foreign_io_mbps")
    cpu = rec.get("foreign_cpu_cores_node0", rec.get("foreign_cpu_cores"))
    if max_io_mbps is not None and io is not None and io > max_io_mbps:
        out.append("foreign disk I/O %.1f MB/s > %.1f MB/s" % (io, max_io_mbps))
    if max_cpu_cores is not None and cpu is not None and cpu > max_cpu_cores:
        out.append("foreign CPU on NUMA node 0 %.2f cores > %.2f cores" % (cpu, max_cpu_cores))
    return out
