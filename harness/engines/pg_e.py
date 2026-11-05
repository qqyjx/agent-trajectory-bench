"""PostgreSQL 16 in user space (pgserver); JSONB for the nested layout."""
from __future__ import annotations

import csv
import io
import os
import shutil
import signal
import socket
import subprocess
import time

import psutil
import psycopg2
import pyarrow.parquet as pq

from . import settings
from .base import POSTGRES, Engine
from harness import hostguard
from harness.ingest.common import dumps

RC = "run_id, source, agent_type, framework, model, task_id, resolved, reward, status, meta_json, n_steps, n_tool_calls".split(", ")
SC = "run_id, step_idx, role, kind, tool_name, tool_args, text_len".split(", ")


def postmaster_info(datadir: str):
    """{"pid", "port", "socket_dir"} from postmaster.pid, or None. pgserver may write a negative pid."""
    try:
        lines = open(os.path.join(datadir, "postmaster.pid")).read().splitlines()
        return {"pid": abs(int(lines[0])), "port": int(lines[3]) if len(lines) > 3 and lines[3].strip() else None,
                "socket_dir": lines[4].strip() if len(lines) > 4 else ""}
    except (OSError, ValueError, IndexError):
        return None


def _alive(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.Error:
        return False


def _socket_open(info) -> bool:
    if not info or not info.get("socket_dir") or info.get("port") is None:
        return False
    path = os.path.join(info["socket_dir"], ".s.PGSQL.%d" % info["port"])
    if not os.path.exists(path):
        return False
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(2)
    try:
        s.connect(path)
        return True
    except OSError:
        return False
    finally:
        s.close()


def _stopped(datadir: str, info) -> bool:
    """Verified: the postmaster pid is dead, postmaster.pid is gone and the socket does not answer."""
    return (info is None or not _alive(info["pid"])) and not os.path.exists(os.path.join(datadir, "postmaster.pid")) \
        and not _socket_open(info)


def _wait_stopped(datadir: str, info, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while True:
        if _stopped(datadir, info):
            return True
        if time.monotonic() > end:
            return False
        time.sleep(0.2)


def stop_postgres(datadir: str, pg_ctl: str = None, wait: float = 30.0) -> dict:
    """Stop the PostgreSQL server of `datadir` and verify it: `pg_ctl stop -m fast`, then `-m immediate`, then
    SIGKILL of the postmaster (and its children) read from postmaster.pid. Raises RuntimeError when the server
    is still there. Returns {"pid", "method"} with method in already_stopped, fast, immediate, sigkill."""
    if pg_ctl is None:
        from pgserver._commands import POSTGRES_BIN_PATH
        pg_ctl = str(POSTGRES_BIN_PATH / "pg_ctl")
    info = postmaster_info(datadir)
    if info is None or not _alive(info["pid"]):
        if os.path.exists(os.path.join(datadir, "postmaster.pid")):
            os.remove(os.path.join(datadir, "postmaster.pid"))  # stale
        return {"pid": info["pid"] if info else None, "method": "already_stopped"}
    for mode in ("fast", "immediate"):
        try:
            subprocess.run([pg_ctl, "-D", datadir, "-m", mode, "-w", "-t", str(int(wait)), "stop"], capture_output=True,
                           timeout=wait + 30)
        except (subprocess.SubprocessError, OSError):
            pass
        if _wait_stopped(datadir, info, 5.0):
            return {"pid": info["pid"], "method": mode}
    try:
        tree = psutil.Process(info["pid"]).children(recursive=True) + [psutil.Process(info["pid"])]
    except psutil.Error:
        tree = []
    for p in tree:
        try:
            p.send_signal(signal.SIGKILL)
        except psutil.Error:
            pass
    if _wait_stopped(datadir, info, 5.0) or not _alive(info["pid"]):
        for name in ("postmaster.pid", "postmaster.opts"):  # SIGKILL leaves them behind
            try:
                os.remove(os.path.join(datadir, name))
            except FileNotFoundError:
                pass
        if info.get("socket_dir") and info.get("port") is not None:
            try:
                os.remove(os.path.join(info["socket_dir"], ".s.PGSQL.%d" % info["port"]))
            except FileNotFoundError:
                pass
        if _stopped(datadir, info):
            return {"pid": info["pid"], "method": "sigkill"}
    raise RuntimeError("PostgreSQL (pid %s) in %s did not stop" % (info["pid"], datadir))


def get_fresh_server(datadir: str):
    """Start a server on `datadir` that no earlier process owns. A server left by a killed run is stopped first
    (verified) and the stale handle list of pgserver is removed, so that close() really stops this one."""
    import pgserver
    from pathlib import Path
    stop_postgres(datadir)
    try:
        os.remove(os.path.join(datadir, ".handle_pids.json"))
    except FileNotFoundError:
        pass
    pgserver.postgres_server.PostgresServer._instances.pop(Path(datadir).expanduser().resolve(), None)
    return pgserver.get_server(datadir, cleanup_mode="stop")


class PgEngine(Engine):
    name = "postgres"
    dialect = POSTGRES

    def _copy(self, table, cols, rows):
        hostguard.checkpoint()
        data = io.StringIO()
        w = csv.writer(data, lineterminator="\n")
        for r in rows:
            w.writerow(["\\N" if r[k] is None else r[k] for k in cols])
        data.seek(0)
        self.con.cursor().copy_expert(
            f"COPY {table} ({', '.join(cols)}) FROM STDIN WITH (FORMAT csv, NULL '\\N')", data)

    def load(self, prep_dir: str) -> None:
        os.makedirs(self.workdir, exist_ok=True)
        self.datadir = os.path.join(self.workdir, f"pg_{self.layout}")
        stop_postgres(self.datadir)  # a server of an earlier run must not outlive the rmtree
        shutil.rmtree(self.datadir, ignore_errors=True)
        self.srv = get_fresh_server(self.datadir)
        hostguard.register_pidfile(os.path.join(self.datadir, "postmaster.pid"))
        self.con = psycopg2.connect(self.srv.get_uri())
        self.con.autocommit = True
        self._apply_settings()
        cur = self.con.cursor()
        RUN = ("run_id text PRIMARY KEY, source text, agent_type text, framework text, model text, task_id text, "
               "resolved smallint, reward double precision, status text, meta_json text, n_steps integer, n_tool_calls integer")
        if self.layout == "L1":
            # run columns as ordinary columns, `steps` as one jsonb column (the nested part)
            cur.execute(f"CREATE TABLE runs_nested ({RUN}, steps jsonb)")
            for b in pq.ParquetFile(f"{prep_dir}/nested.parquet").iter_batches(batch_size=500):
                rows = [{**{k: r[k] for k in RC}, "steps": dumps(r["steps"])} for r in b.to_pylist()]
                self._copy("runs_nested", RC + ["steps"], rows)
            cur.execute("CREATE VIEW runs AS SELECT " + ", ".join(RC) + " FROM runs_nested")
            cur.execute("CREATE VIEW steps AS SELECT d.run_id AS run_id, (e.s->>'step_idx')::integer AS step_idx, "
                        "e.s->>'role' AS role, e.s->>'kind' AS kind, e.s->>'tool_name' AS tool_name, "
                        "e.s->>'tool_args' AS tool_args, length(e.s->>'text') AS text_len, e.s->>'text' AS text "
                        "FROM runs_nested d, LATERAL jsonb_array_elements(d.steps) AS e(s)")
            cur.execute("CREATE VIEW steps_text AS SELECT * FROM steps")
            if self.variant == "gin":  # ablation X4
                cur.execute("CREATE INDEX runs_nested_steps_gin ON runs_nested USING gin (steps jsonb_path_ops)")
        else:
            cur.execute(f"CREATE TABLE runs ({RUN})")
            for b in pq.ParquetFile(f"{prep_dir}/runs.parquet").iter_batches(batch_size=20000):
                self._copy("runs", RC, b.to_pylist())
            common = "run_id text, step_idx integer, role text, kind text, tool_name text, tool_args text, text_len integer"
            if self.layout == "L2":
                cur.execute(f"CREATE TABLE steps ({common}, text text, PRIMARY KEY (run_id, step_idx))")
                for b in pq.ParquetFile(f"{prep_dir}/steps_l2.parquet").iter_batches(batch_size=20000):
                    self._copy("steps", SC + ["text"], b.to_pylist())
                cur.execute("CREATE VIEW steps_text AS SELECT * FROM steps")
                if self.variant == "trgm":  # ablation X2: GIN trigram index over the observation texts
                    cur.execute("SELECT 1 FROM pg_available_extensions WHERE name = 'pg_trgm'")
                    if cur.fetchone() is None:
                        raise RuntimeError("pg_trgm is not available in this PostgreSQL build (the pgserver bundle has only "
                                           "plpgsql and vector); ablation X2 for PostgreSQL needs a build with contrib")
                    cur.execute("CREATE EXTENSION pg_trgm")
                    cur.execute("CREATE INDEX steps_text_trgm ON steps USING gin (text gin_trgm_ops) WHERE kind = 'observation'")
            else:
                cur.execute(f"CREATE TABLE steps ({common}, text_hash text, PRIMARY KEY (run_id, step_idx))")
                for b in pq.ParquetFile(f"{prep_dir}/steps_l3.parquet").iter_batches(batch_size=20000):
                    self._copy("steps", SC + ["text_hash"], b.to_pylist())
                cur.execute("CREATE TABLE blobs (text_hash text PRIMARY KEY, text text)")
                for b in pq.ParquetFile(f"{prep_dir}/blobs.parquet").iter_batches(batch_size=5000):
                    self._copy("blobs", ["text_hash", "text"], b.to_pylist())
                cur.execute("CREATE VIEW steps_text AS SELECT s.run_id, s.step_idx, s.role, s.kind, s.tool_name, s.tool_args, "
                            "s.text_len, b.text FROM steps s LEFT JOIN blobs b ON b.text_hash = s.text_hash")
        cur.execute("VACUUM ANALYZE")

    def _apply_settings(self) -> None:
        """Write the PREREG settings to postgresql.auto.conf and restart (shared_buffers needs a restart)."""
        cur = self.con.cursor()
        for k, v in settings.postgres_settings().items():
            cur.execute("ALTER SYSTEM SET %s = '%s'" % (k, v))
        self.con.close()
        self.srv.cleanup()
        self.srv = get_fresh_server(self.datadir)
        self.con = psycopg2.connect(self.srv.get_uri())
        self.con.autocommit = True

    def settings(self) -> dict:
        cur = self.con.cursor()
        out = {}
        for k in ("shared_buffers", "effective_cache_size", "work_mem", "max_parallel_workers_per_gather"):
            cur.execute("SHOW " + k)
            out[k] = cur.fetchone()[0]
        return out

    def _data_present(self) -> bool:
        return os.path.exists(os.path.join(self.workdir, f"pg_{self.layout}", "PG_VERSION"))

    def open(self) -> None:
        self.datadir = os.path.join(self.workdir, f"pg_{self.layout}")
        self.srv = get_fresh_server(self.datadir)  # always a new postmaster: the block starts from a restart
        hostguard.register_pidfile(os.path.join(self.datadir, "postmaster.pid"))
        self.con = psycopg2.connect(self.srv.get_uri())
        self.con.autocommit = True
        self.stop_info = None

    def version(self) -> str:
        cur = self.con.cursor()
        cur.execute("SHOW server_version")
        return "postgresql " + cur.fetchone()[0]

    def table_sizes(self) -> dict:
        cur = self.con.cursor()
        cur.execute("SELECT relname, pg_total_relation_size(oid) FROM pg_class WHERE relkind = 'r' "
                    "AND relnamespace = 'public'::regnamespace")
        return {r[0]: int(r[1]) for r in cur.fetchall()}

    def pids(self) -> list:
        info = postmaster_info(getattr(self, "datadir", ""))
        return [info["pid"]] if info else [os.getpid()]

    def process_info(self) -> dict:
        info = postmaster_info(self.datadir)
        if not info:
            return {}
        try:
            return {"postmaster_pid": info["pid"], "postmaster_start": psutil.Process(info["pid"]).create_time()}
        except psutil.Error:
            return {"postmaster_pid": info["pid"]}

    def query(self, sql: str, timeout: float = 0):
        cur = self.con.cursor()
        cur.execute("SET statement_timeout = %d" % int(timeout * 1000))
        try:
            cur.execute(sql)
            return cur.fetchall()
        except psycopg2.errors.QueryCanceled as e:
            raise TimeoutError("query exceeded %s s" % timeout) from e

    def size_bytes(self) -> int:
        cur = self.con.cursor()
        cur.execute("SELECT pg_database_size(current_database())")
        return cur.fetchone()[0]

    def destroy(self) -> None:
        """Remove the data. A server left by an earlier run on this directory is stopped first (verified), and no
        process may still hold the directory, so that the removal cannot pull files from under a running postmaster."""
        datadir = os.path.join(self.workdir, f"pg_{self.layout}")
        stop_postgres(datadir)
        users = [p.pid for p in psutil.process_iter(["pid", "cmdline"]) if datadir in " ".join(p.info["cmdline"] or [])]
        if users:
            raise RuntimeError("processes %s still use %s" % (users, datadir))
        hostguard.unregister_pidfile(os.path.join(datadir, "postmaster.pid"))
        super().destroy()

    def close(self) -> None:
        """Close the connection and stop the server; the stop is verified (see `stop_postgres`)."""
        try:
            if getattr(self, "con", None) is not None:
                self.con.close()
        except Exception:
            pass
        try:
            if getattr(self, "srv", None) is not None:
                self.srv.cleanup()
        finally:
            self.stop_info = stop_postgres(self.datadir)
            hostguard.unregister_pidfile(os.path.join(self.datadir, "postmaster.pid"))
