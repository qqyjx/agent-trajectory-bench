"""F6: other-tenant CPU and disk I/O per block, the validity rule and the rerun of invalid blocks."""
import json
import os
import subprocess
import sys
import threading
import time

import pytest

from harness.bench import interference, timing
from harness.bench import readout as ro
from tests.cores import can_pin
from tests.test_resume import args, query_keys, recs
from tests.test_timing import data_root  # noqa: F401  (fixture)


def device_of(path):
    st = os.stat(path)
    link = os.path.realpath("/sys/dev/block/%d:%d" % (os.major(st.st_dev), os.minor(st.st_dev)))
    name = os.path.basename(link)
    # a partition: the diskstats line of the partition exists as well
    for line in open("/proc/diskstats"):
        if line.split()[2] == name:
            return name
    return None


BURN = "import time\nt = time.time()\nwhile time.time() - t < %s: pass\n"


def test_invalid_reasons_follow_the_thresholds():
    rec = {"foreign_io_mbps": 25.0, "foreign_cpu_cores": 3.0}
    assert interference.invalid_reasons(rec) == []
    assert interference.invalid_reasons(rec, 20, 4) == ["foreign disk I/O 25.0 MB/s > 20.0 MB/s"]
    assert len(interference.invalid_reasons(rec, 20, 2)) == 2
    assert interference.invalid_reasons({"foreign_io_mbps": None, "foreign_cpu_cores": 1.0}, 20, 4) == []
    assert interference.invalid_reasons(rec, 25.0, 3.0) == []  # at the threshold is valid ("> limit" is invalid)


def test_our_cpu_and_io_are_subtracted_from_the_host_totals(monkeypatch):
    """Deterministic: host 10 CPU-s and 300 MB written in 5 s; our tree used 4 CPU-s and wrote 100 MB."""
    clock = iter([100.0, 105.0])
    monkeypatch.setattr(interference.time, "monotonic", lambda: next(clock))
    stats = iter([(0, 0, 0), (10 * interference.CLK, 0, 6 * interference.CLK)])  # host 10 CPU-s, node 0: 6 CPU-s
    monkeypatch.setattr(interference, "_stat_busy", lambda claimed=None, node0=None: next(stats))
    disks = iter([(0, 0), (50 * 2 ** 20, 300 * 2 ** 20)])
    monkeypatch.setattr(interference, "_diskstats", lambda dev: next(disks))
    cpu = {"n": 0}

    class P:
        pid = os.getpid()

        def cpu_times(self):
            cpu["n"] += 1
            t = 0.0 if cpu["n"] <= 1 else 4.0
            return type("T", (), {"user": t, "system": 0.0, "children_user": 0.0, "children_system": 0.0})()

        def io_counters(self):
            return type("I", (), {"read_bytes": 0, "write_bytes": 0 if cpu["n"] <= 1 else 100 * 2 ** 20})()

        def children(self, recursive=True):
            return []

    monkeypatch.setattr(interference.psutil, "Process", lambda pid=None: P())
    m = interference.Monitor(interval=100, node0={0, 1}).start()
    rec = m.stop()
    assert abs(rec["our_cpu_cores"] - 0.8) < 1e-9 and abs(rec["foreign_cpu_cores"] - 1.2) < 1e-9
    assert abs(rec["foreign_cpu_cores_node0"] - 0.4) < 1e-9 and rec["node0_cpus"] == [0, 1]  # (6 - 4) CPU-s / 5 s
    assert abs(rec["foreign_io_write_mb"] - 200) < 1e-6 and abs(rec["foreign_io_read_mb"] - 50) < 1e-6
    assert abs(rec["foreign_io_mbps"] - 50.0) < 1e-6
    assert m.stop() is rec  # idempotent


@pytest.mark.skipif(not can_pin({0, 1, 5, 6}), reason="the test loads cores 0, 1, 5 and 6; this host does not offer them")
def test_cpu_on_other_nodes_does_not_count_for_the_rule():
    """Burners pinned to cores 5 and 6 are foreign on the host but not on a node 0 of cores {0, 1}."""
    m = interference.Monitor(interval=0.2, node0={0, 1}).start()
    for core in (5, 6):
        subprocess.run(["setsid", "-f", "taskset", "-c", str(core), sys.executable, "-c", BURN % 2.5], check=True)
    time.sleep(2.6)
    rec = m.stop()
    assert rec["foreign_cpu_cores"] > 1.5
    assert rec["foreign_cpu_cores"] - rec["foreign_cpu_cores_node0"] > 1.0, rec  # the burners are outside the node
    # and burners on node-0 cores count
    m = interference.Monitor(interval=0.2, node0={0, 1}).start()
    for core in (0, 1):
        subprocess.run(["setsid", "-f", "taskset", "-c", str(core), sys.executable, "-c", BURN % 2.5], check=True)
    time.sleep(2.6)
    assert m.stop()["foreign_cpu_cores_node0"] > 1.5


def test_the_rule_reads_the_node_0_number():
    rec = {"foreign_io_mbps": 0.0, "foreign_cpu_cores": 9.0, "foreign_cpu_cores_node0": 1.0}  # busy elsewhere, quiet on node 0
    assert interference.invalid_reasons(rec, 20, 4) == []
    rec["foreign_cpu_cores_node0"] = 5.0
    assert "NUMA node 0" in interference.invalid_reasons(rec, 20, 4)[0]


def test_a_detached_process_is_foreign_cpu():
    m = interference.Monitor(interval=0.2).start()
    for _ in range(2):  # two burners that are not children of this process (setsid -f forks away)
        subprocess.run(["setsid", "-f", sys.executable, "-c", BURN % 2.5], check=True)
    time.sleep(2.6)
    assert m.stop()["foreign_cpu_cores"] > 1.5  # other tenants can only add to this


def test_foreign_disk_writes_are_counted(tmp_path):
    dev = device_of(str(tmp_path))
    if dev is None:
        pytest.skip("no /proc/diskstats entry for the test directory's device")
    m = interference.Monitor(disk=dev, interval=0.2).start()
    subprocess.run(["setsid", "-f", "dd", "if=/dev/zero", "of=%s" % (tmp_path / "foreign.bin"), "bs=1M", "count=300", "oflag=direct"],
                   check=True)
    time.sleep(4)
    foreign = m.stop()
    assert foreign["foreign_io_write_mb"] > 200 and foreign["foreign_io_mbps"] > 20, foreign


def fake_stop(values):
    """Replace Monitor._finish: the n-th block gets values[n] (the last value repeats)."""
    calls = []
    orig = interference.Monitor._finish

    def f(self):
        rec = orig(self)
        v = values[min(len(calls), len(values) - 1)]
        calls.append(1)
        return {**rec, "foreign_cpu_cores": v, "foreign_cpu_cores_node0": v, "foreign_io_mbps": 0.0}

    return f


def test_block_records_carry_the_interference_and_disk_fields(data_root, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.delenv("HOSTGUARD_EVENTS", raising=False)
    out = tmp_path / "i.jsonl"
    timing.main(args(data_root, out, engines="sqlite/L2"))
    rows = recs(out)
    after = [r for r in rows if r["record"] == "block" and r["phase"] == "after"][0]
    for k in ("foreign_cpu_cores", "foreign_cpu_cores_node0", "node0_cpus", "foreign_io_read_mb", "foreign_io_write_mb", "foreign_io_mbps", "block_seconds", "our_cpu_cores"):
        assert k in after
    before = [r for r in rows if r["record"] == "block" and r["phase"] == "before"][0]
    assert before["size_bytes"] > 0 and before["du_bytes"] >= before["size_bytes"] * 0.5
    assert not [r for r in rows if r["record"] == "block_invalid"]  # default: only record


def test_invalid_blocks_are_rerun_once_after_all_blocks(data_root, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.delenv("HOSTGUARD_EVENTS", raising=False)
    monkeypatch.setattr(interference.Monitor, "_finish", fake_stop([9.0, 1.0, 1.0]))  # first block 9 cores, then fine
    out = tmp_path / "r.jsonl"
    timing.main(args(data_root, out, extra=["--max-foreign-cpu-cores", "4", "--rerun-invalid"]))
    rows = recs(out)
    inv = [r for r in rows if r["record"] == "block_invalid"]
    assert len(inv) == 1 and inv[0]["engine"] == "duckdb" and inv[0]["attempt"] == 1 and "foreign CPU" in inv[0]["reasons"][0]
    afters = [(r["engine"], r["attempt"]) for r in rows if r["record"] == "block" and r["phase"] == "after"]
    assert afters == [("duckdb", 1), ("sqlite", 1), ("duckdb", 2)]  # the rerun comes after all blocks
    assert not [r for r in rows if r["record"] == "block_flagged"]
    keys = query_keys(rows)
    assert len(keys) == len(set(keys)) == 3 * 8  # both attempts of duckdb are in the file, none twice
    agg = ro.readout(str(out))
    assert {x["attempt"] for x in agg if x["engine"] == "duckdb"} == {2} and not any(x["interference_flagged"] for x in agg)


def test_a_rerun_that_is_still_over_the_limit_is_kept_and_flagged(data_root, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.delenv("HOSTGUARD_EVENTS", raising=False)
    monkeypatch.setattr(interference.Monitor, "_finish", fake_stop([9.0]))
    out = tmp_path / "f.jsonl"
    timing.main(args(data_root, out, extra=["--max-foreign-cpu-cores", "4", "--rerun-invalid"]))
    rows = recs(out)
    assert len([r for r in rows if r["record"] == "block_invalid"]) == 2
    assert len([r for r in rows if r["record"] == "block_flagged"]) == 2 and all(r["attempt"] == 2 for r in rows if r["record"] == "block_flagged")
    agg = ro.readout(str(out))
    assert len(agg) == 4 and all(x["interference_flagged"] and x["attempt"] == 2 for x in agg)
    # resuming does not rerun again
    n = len(query_keys(rows))
    timing.main(args(data_root, out, extra=["--max-foreign-cpu-cores", "4", "--rerun-invalid"]))
    assert len(query_keys(recs(out))) == n


def test_a_reaped_child_is_counted_once():
    """R2-1: a server child sampled live and then reaped by us is in its own CPU and in our reaped-children CPU."""
    code = "import time\nt = time.process_time()\nwhile time.process_time() - t < 2.0: pass\n"
    m = interference.Monitor(interval=0.1, node0=None)
    child = subprocess.Popen([sys.executable, "-c", code])
    m.pids = lambda: [child.pid]
    m.start()
    child.wait()  # the parent's cutime now holds the child's 2 CPU-s as well
    time.sleep(2.2)
    rec = m.stop()
    # 2 CPU-s of the child (plus start-up) over a window of about 4.4 s: about 0.5 cores, not 0.95
    assert 0.35 < rec["our_cpu_cores"] < 0.7, rec
    assert rec["our_cpu_cores"] * rec["block_seconds"] < 3.0


def test_a_deferred_interference_rerun_goes_to_the_end_of_the_pass(data_root, tmp_path, monkeypatch):  # noqa: F811
    """R2: the load that invalidated a block may block its rerun for 2 h; the rerun waits, it is not flagged."""
    monkeypatch.delenv("HOSTGUARD_EVENTS", raising=False)
    monkeypatch.setattr(interference.Monitor, "_finish", fake_stop([9.0, 1.0, 1.0]))
    calls = []

    def wait(limit, poll=30, max_wait=7200):
        calls.append(1)
        return (7200, False) if len(calls) == 3 else (0, True)  # the first attempt of the rerun waits 2 h

    monkeypatch.setattr(timing, "wait_for_load", wait)
    out = tmp_path / "d.jsonl"
    timing.main(args(data_root, out, extra=["--max-foreign-cpu-cores", "4", "--rerun-invalid"]))
    rows = recs(out)
    assert [r["phase"] for r in rows if r["record"] == "block" and r.get("phase") == "deferred"] == ["deferred"]
    assert [(r["engine"], r["attempt"]) for r in rows if r["record"] == "block" and r["phase"] == "after"] == [
        ("duckdb", 1), ("sqlite", 1), ("duckdb", 2)]
    assert not [r for r in rows if r["record"] == "block_flagged"]
    assert len([r for r in rows if r["record"] == "block_invalid"]) == 1  # announced once
