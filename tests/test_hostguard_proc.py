import subprocess
import sys
import time

from harness import hostguard


def test_group_is_stopped_and_killed_for_rss(tmp_path):
    # a process that allocates ~200 MB; the ceiling is 100 MB, so the guard must kill it
    code = "import time; x = bytearray(200*2**20); time.sleep(60)"
    p = subprocess.Popen([sys.executable, "-c", code], start_new_session=True)
    import os
    g = hostguard.GuardedProcessGroup(os.getpgid(p.pid), str(tmp_path), min_free_gb=0, max_dir_gb=1000,
                                      max_rss_gb=0.1, interval=0.2)
    g.start()
    t = time.time()
    while p.poll() is None and time.time() - t < 20:
        time.sleep(0.2)
    assert p.poll() is not None and g.killed_for_rss
    g.stop()


def test_violation_requests_a_pause_and_never_stops_the_process(tmp_path):
    """F5: the guard sets a flag file and writes an event; the child keeps running (no SIGSTOP)."""
    import json
    import os
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
    (tmp_path / "f").write_bytes(b"x" * 100000)
    flag, events = str(tmp_path / "pause.json"), str(tmp_path / "events.jsonl")
    hostguard.reset_cache()
    g = hostguard.GuardedProcessGroup(os.getpgid(p.pid), str(tmp_path), min_free_gb=0, max_dir_gb=1e-9, interval=0.2,
                                      pause_file=flag, events=events)
    g.start()
    time.sleep(1.5)
    assert g.pause_requested and os.path.exists(flag)
    assert json.load(open(flag))["reason"].startswith("directory")
    state = open(f"/proc/{p.pid}/stat").read().split()[2]
    assert state != "T"  # not stopped
    g.max_dir_gb = 1000
    hostguard.reset_cache()
    time.sleep(1.5)
    assert not g.pause_requested and not os.path.exists(flag)
    evs = [json.loads(l)["event"] for l in open(events)]
    assert evs == ["pause_request", "pause_release"]
    p.kill()
    g.stop()
