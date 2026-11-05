"""Start, stop and restart of the server engines, and completion markers of loaded data."""
import os
import signal
import subprocess
import sys
import time

import psutil
import pytest

from tests.test_engines import prepared  # noqa: F401  (fixture)


def _alive(pid):
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.Error:
        return False


def test_stop_postgres_falls_back_to_sigkill(tmp_path):
    """F8: when pg_ctl cannot stop the server, the postmaster pid from postmaster.pid is killed and checked."""
    pytest.importorskip("pgserver")
    from harness.engines import pg_e
    datadir = tmp_path / "pgdata"
    datadir.mkdir()
    fake = subprocess.Popen(["sleep", "300"], start_new_session=True)
    (datadir / "postmaster.pid").write_text("%d\n%s\n0\n5432\n%s\n\n\nready\n" % (fake.pid, datadir, tmp_path))
    info = pg_e.stop_postgres(str(datadir), pg_ctl="/bin/false", wait=1)
    fake.wait(timeout=5)
    assert info == {"pid": fake.pid, "method": "sigkill"}
    assert not (datadir / "postmaster.pid").exists()


def test_stop_postgres_on_a_missing_server_is_a_no_op(tmp_path):
    pytest.importorskip("pgserver")
    from harness.engines import pg_e
    assert pg_e.stop_postgres(str(tmp_path))["method"] == "already_stopped"
    (tmp_path / "postmaster.pid").write_text("999999\n")  # dead pid, stale file
    assert pg_e.stop_postgres(str(tmp_path))["method"] == "already_stopped"
    assert not (tmp_path / "postmaster.pid").exists()


def test_postgres_restarts_for_every_block_after_an_unclean_exit(prepared, tmp_path):  # noqa: F811
    """F8: after a SIGKILLed client the stale handle used to keep the server alive past close()."""
    pytest.importorskip("pgserver")
    from harness.engines import pg_e
    root, P, ref = prepared
    wd = str(tmp_path / "w")
    eng = pg_e.PgEngine("L2", wd)
    eng.timed_load(str(root / "prep"))
    eng.close()
    code = ("import sys, time; from harness.engines.pg_e import PgEngine; e = PgEngine('L2', sys.argv[1]); e.open(); "
            "print(e.pids()[0], flush=True); time.sleep(120)")
    child = subprocess.Popen([sys.executable, "-c", code, wd], stdout=subprocess.PIPE, text=True,
                             cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    stale = int(child.stdout.readline())
    child.send_signal(signal.SIGKILL)  # what the host guard does above the memory ceiling
    child.wait()
    assert _alive(stale)  # the postmaster outlived its client
    eng = pg_e.PgEngine("L2", wd)
    eng.open()
    fresh = eng.pids()[0]
    assert fresh != stale and not _alive(stale)  # a new postmaster, started from a restart
    assert eng.query("SELECT count(*) FROM runs")[0][0] > 0
    eng.close()
    assert not _alive(fresh)
    assert not os.path.exists(os.path.join(wd, "pg_L2", "postmaster.pid"))


def _free_port():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


@pytest.fixture
def ch(monkeypatch):
    from harness.engines import ch_e
    if not os.path.exists(ch_e.CH_BIN):
        pytest.skip("ClickHouse binary not installed")
    monkeypatch.setattr(ch_e, "HTTP_PORT", _free_port())
    monkeypatch.setattr(ch_e, "TCP_PORT", _free_port())
    return ch_e


def test_clickhouse_refuses_to_start_when_the_port_answers(ch, tmp_path):
    """F9: a leftover server would answer SELECT 1 and the data directory would be wiped under it."""
    import socket
    srv = socket.socket()
    srv.bind(("127.0.0.1", ch.HTTP_PORT))
    srv.listen(1)
    try:
        wd = tmp_path / "w"
        keep = wd / "ch_L2" / "data" / "keep.txt"
        keep.parent.mkdir(parents=True)
        keep.write_text("x")
        eng = ch.ClickHouseEngine("L2", str(wd))
        with pytest.raises(RuntimeError, match="already answers"):
            eng._start(wipe=True)
        assert keep.exists()  # nothing was wiped
        assert eng.proc is None
        eng.close()  # safe after a failed start
    finally:
        srv.close()


def test_clickhouse_start_verifies_the_answering_server_is_ours(ch, tmp_path, monkeypatch):
    """F9: with the port check bypassed, a second start must not accept the first server's answer."""
    a = ch.ClickHouseEngine("L2", str(tmp_path / "a"))
    a._start()
    try:
        a.cl.command("CREATE TABLE only_in_a (x Int32) ENGINE = Memory")
        monkeypatch.setattr(ch, "port_answers", lambda port, host="127.0.0.1": False)
        b = ch.ClickHouseEngine("L2", str(tmp_path / "b"))
        with pytest.raises(RuntimeError):
            b._start()
        assert b.proc is None  # its process was terminated
        b.close()
        assert a.cl.command("SELECT count() FROM system.tables WHERE name = 'only_in_a'") == 1  # a is intact
    finally:
        a.close()
    assert not ch.port_answers(ch.HTTP_PORT)


def test_destroy_stops_a_leftover_postmaster_first(prepared, tmp_path):  # noqa: F811
    """R2: the registered path calls destroy() before load(); the old server must not be left running without its files."""
    pytest.importorskip("pgserver")
    from harness.engines import pg_e
    root, P, ref = prepared
    wd = str(tmp_path / "w")
    first = pg_e.PgEngine("L2", wd)
    first.timed_load(str(root / "prep"))
    pid = first.pids()[0]
    assert _alive(pid)  # an earlier run that was never closed
    second = pg_e.PgEngine("L2", wd)
    second.destroy()
    assert not _alive(pid)
    assert not os.path.exists(wd)
    # nothing holds the directory any more
    assert not [p for p in psutil.process_iter(["cmdline"]) if wd in " ".join(p.info["cmdline"] or [])]
    third = pg_e.PgEngine("L2", wd)
    third.timed_load(str(root / "prep"))  # a clean reload works
    assert third.exists(str(root / "prep"))
    third.close()
