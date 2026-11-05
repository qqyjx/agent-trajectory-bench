"""Host guard rules that do not need a child process."""
import subprocess

import pytest

from harness import hostguard


def test_du_failure_fails_closed(tmp_path, monkeypatch):
    """F11: a failing `du` must not read as a directory of size 0."""
    hostguard.reset_cache()
    monkeypatch.setattr(hostguard.time, "sleep", lambda s: None)
    calls = []

    def bad_du(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 1, stdout="123\t%s\n" % tmp_path, stderr="du: cannot access 'x'")

    monkeypatch.setattr(hostguard.subprocess, "run", bad_du)
    with pytest.raises(hostguard.DuError):
        hostguard.dir_bytes(str(tmp_path))
    assert len(calls) == 3  # retried
    why = hostguard.violation(str(tmp_path), str(tmp_path), 0, 1000)
    assert "unknown" in why
    hostguard.reset_cache()
    # the failure is not cached: the next call asks du again and passes when du works
    monkeypatch.undo()
    assert hostguard.violation(str(tmp_path), str(tmp_path), 0, 1000) == ""


def test_du_retry_recovers(tmp_path, monkeypatch):
    hostguard.reset_cache()
    monkeypatch.setattr(hostguard.time, "sleep", lambda s: None)
    real = subprocess.run
    state = {"n": 0}

    def flaky(cmd, **kw):
        state["n"] += 1
        if state["n"] == 1:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="vanished")
        return real(cmd, **kw)

    monkeypatch.setattr(hostguard.subprocess, "run", flaky)
    (tmp_path / "f").write_bytes(b"x" * 100)
    assert hostguard.dir_bytes(str(tmp_path)) >= 100 and state["n"] == 2


class StubEngine:
    supports_sql = True
    dialect = None
    prep_dir = None

    def __init__(self, on_query=None):
        self.n, self.on_query = 0, on_query

    def pids(self):
        import os
        return [os.getpid()]

    def query(self, sql, timeout=0):
        self.n += 1
        if self.on_query:
            self.on_query(self.n)
        return [(1,)]


def test_pause_is_taken_between_queries_and_recorded(tmp_path, monkeypatch):
    """F5: a pause requested during a run does not stretch it; the next run waits and the pause is in the JSONL."""
    import io
    import json
    import threading
    import time

    from harness.bench import timing
    flag = tmp_path / "pause.json"
    events = tmp_path / "events.jsonl"
    monkeypatch.setenv("HOSTGUARD_PAUSE_FILE", str(flag))
    monkeypatch.setenv("HOSTGUARD_EVENTS", str(events))

    def on_query(n):
        if n == 1:  # the guard asks for a pause in the middle of run 0
            flag.write_text(json.dumps({"reason": "free space low", "since": time.time()}))
            events.write_text(json.dumps({"event": "pause_request", "reason": "free space low", "ts": time.time()}) + "\n")
            threading.Timer(0.8, flag.unlink).start()
        time.sleep(0.2)

    eng = StubEngine(on_query)
    qdef = ("QX", "A", "t", lambda d, P: "select 1", None)
    out = io.StringIO()
    timing.run_block(eng, None, "L2", "dev", "", "", {}, [qdef], out, {"engine": "stub", "layout": "L2", "scale": "dev"},
                     n_warm=0, n_timed=1)
    recs = [json.loads(l) for l in out.getvalue().splitlines()]
    q = [r for r in recs if r["record"] == "query"]
    pauses = [r for r in recs if r["record"] == "pause"]
    assert len(q) == 2 and all(r["status"] == "ok" for r in q)
    assert q[0]["wall_ms"] < 600  # run 0 was not stopped
    assert q[1]["wall_ms"] < 600  # the wait is outside the timed window
    assert len(pauses) == 1 and pauses[0]["run_index"] == 1 and pauses[0]["query_id"] == "QX"
    assert pauses[0]["reason"] == "free space low" and pauses[0]["end"] - pauses[0]["start"] > 0.3
    assert q[0]["guard_events"] == 1 and q[1]["guard_events"] == 0
    assert [r for r in recs if r["record"] == "hostguard_event"][0]["event"] == "pause_request"
    assert recs.index(pauses[0]) > recs.index(q[0])


def test_checkpoint_pauses_are_recorded(tmp_path, monkeypatch):
    from harness import hostguard as hg
    monkeypatch.setenv("HOSTGUARD_ROOT", str(tmp_path))
    monkeypatch.setenv("HOSTGUARD_MIN_FREE_GB", "0")
    monkeypatch.setenv("HOSTGUARD_MAX_DIR_GB", "0.00001")  # 10 kB
    (tmp_path / "f.bin").write_bytes(b"x" * 100000)
    hg.reset_cache()
    hg.drain_pauses()

    def sleeper(s):  # the operator frees space while the loader waits
        (tmp_path / "f.bin").unlink(missing_ok=True)
        hg.reset_cache()

    monkeypatch.setattr(hg.time, "sleep", sleeper)
    hg.checkpoint(poll=0.01)
    ps = hg.drain_pauses()
    assert len(ps) == 1 and ps[0]["where"] == "checkpoint" and "directory" in ps[0]["reason"] and ps[0]["end"] >= ps[0]["start"]


def test_run_guarded_gives_the_child_the_pause_file_and_events_paths(tmp_path):
    import os
    import sys
    out = tmp_path / "env.txt"
    code = ("import os; open(%r, 'w').write(os.environ['HOSTGUARD_PAUSE_FILE'] + '\\n' + os.environ['HOSTGUARD_EVENTS'] + '\\n' "
            "+ os.environ['HOSTGUARD_WRAPPER_PID'])" % str(out))
    rc = hostguard.run_guarded([sys.executable, "-c", code], "", str(tmp_path), min_free_gb=0, max_dir_gb=1000, max_rss_gb=100,
                               interval=0.2)
    assert rc == 0
    pause_file, events, pid = out.read_text().split("\n")
    assert pause_file.startswith(str(tmp_path)) and events.startswith(str(tmp_path)) and pid == str(os.getpid())


def test_registered_server_outside_the_group_counts_and_is_killed(tmp_path):
    """F8: a server that runs in its own session (PostgreSQL's postmaster) is covered through its pid file."""
    import json
    import os
    import subprocess
    import sys
    import time
    idle = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    other = subprocess.Popen([sys.executable, "-c", "import time; x = bytearray(200*2**20); time.sleep(60)"],
                             start_new_session=True)  # not in the group of `idle`
    pidfile = tmp_path / "postmaster.pid"
    pidfile.write_text("-%d\n/data\n" % other.pid)  # pgserver writes a negative pid
    reg = tmp_path / "registry.json"
    reg.write_text(json.dumps([str(pidfile)]))
    time.sleep(1.0)  # let the allocation happen
    g = hostguard.GuardedProcessGroup(os.getpgid(idle.pid), str(tmp_path), min_free_gb=0, max_dir_gb=1000, max_rss_gb=0.1,
                                      interval=0.2, registry=str(reg), events=str(tmp_path / "ev.jsonl"))
    assert hostguard.group_rss(os.getpgid(idle.pid), str(reg)) > 150 * 2 ** 20
    assert hostguard.group_rss(os.getpgid(idle.pid)) < 100 * 2 ** 20  # without the registry it is invisible
    g.start()
    t = time.time()
    while other.poll() is None and time.time() - t < 20:
        time.sleep(0.2)
    assert other.poll() is not None and g.killed_for_rss
    assert idle.wait(timeout=10) is not None
    g.stop()


def test_register_pidfile_round_trip(tmp_path, monkeypatch):
    reg = tmp_path / "r.json"
    monkeypatch.setenv("HOSTGUARD_REGISTRY", str(reg))
    hostguard.register_pidfile("/a/postmaster.pid")
    hostguard.register_pidfile("/a/postmaster.pid")
    hostguard.register_pidfile("/b/postmaster.pid")
    assert hostguard._read_registry(str(reg)) == ["/a/postmaster.pid", "/b/postmaster.pid"]
    hostguard.unregister_pidfile("/a/postmaster.pid")
    assert hostguard._read_registry(str(reg)) == ["/b/postmaster.pid"]
    monkeypatch.delenv("HOSTGUARD_REGISTRY")
    hostguard.register_pidfile("/c/postmaster.pid")  # no-op
