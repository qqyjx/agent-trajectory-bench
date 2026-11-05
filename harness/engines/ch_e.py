"""ClickHouse single binary run as a user-space server."""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import time
import urllib.parse
import urllib.request
import uuid

import clickhouse_connect

from . import settings
from .base import CLICKHOUSE, Engine

CH_BIN = os.environ.get("CLICKHOUSE_BIN", "/home/qq/data6/engines/clickhouse-common-static-26.8.32.14/usr/bin/clickhouse")
HTTP_PORT = int(os.environ.get("CH_HTTP_PORT", "18123"))
TCP_PORT = int(os.environ.get("CH_TCP_PORT", "19000"))

CONFIG = """<clickhouse>
  <logger><level>warning</level><log>{d}/server.log</log><errorlog>{d}/error.log</errorlog><size>50M</size><count>2</count></logger>
  <listen_host>127.0.0.1</listen_host>
  <http_port>{http}</http_port>
  <tcp_port>{tcp}</tcp_port>
  <path>{d}/data/</path>
  <tmp_path>{d}/tmp/</tmp_path>
  <user_files_path>{d}/user_files/</user_files_path>
  <format_schema_path>{d}/format_schemas/</format_schema_path>
  <max_server_memory_usage>{maxmem}</max_server_memory_usage>
  <macros><icde5_token>{token}</icde5_token></macros>
  <uncompressed_cache_size>0</uncompressed_cache_size>
  <users><default><password></password><networks><ip>127.0.0.1</ip></networks><profile>default</profile><quota>default</quota><access_management>1</access_management></default></users>
  <profiles><default><max_threads>{threads}</max_threads><join_use_nulls>1</join_use_nulls></default></profiles>
  <quotas><default/></quotas>
</clickhouse>
"""

STEP_T = ("Array(Tuple(step_idx Int32, role String, kind String, text Nullable(String), "
          "tool_name Nullable(String), tool_args Nullable(String)))")
RUN_COLS = ("run_id String, source String, agent_type String, framework String, model Nullable(String), "
            "task_id Nullable(String), resolved Nullable(Int8), reward Nullable(Float64), status Nullable(String), "
            "meta_json String, n_steps Int32, n_tool_calls Int32")
RC = "run_id, source, agent_type, framework, model, task_id, resolved, reward, status, meta_json, n_steps, n_tool_calls"
STEP_COLS = ("run_id String, step_idx Int32, role String, kind String, tool_name Nullable(String), "
             "tool_args Nullable(String), text_len Nullable(Int64)")


def port_answers(port: int, host: str = "127.0.0.1") -> bool:
    """True when something accepts connections on host:port."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(2)
    try:
        return s.connect_ex((host, port)) == 0
    finally:
        s.close()


class ClickHouseEngine(Engine):
    name = "clickhouse"
    dialect = CLICKHOUSE
    proc = None
    cl = None

    def _start(self, wipe: bool = True, load: bool = False) -> None:
        """Start the server. `load`: the larger memory limit of the load period (PREREG section 3).

        Refuses when one of the ports already answers (a server left by an earlier run would serve the wrong
        data). After the start the answering server must carry this start's token (a macro in the config)."""
        for port in (HTTP_PORT, TCP_PORT):
            if port_answers(port):
                raise RuntimeError("port %d already answers: a ClickHouse server is running (not started by this block); "
                                   "stop it before timing" % port)
        self.max_mem, self.threads = settings.clickhouse_max_memory(load), settings.threads()
        self.token = uuid.uuid4().hex
        d = os.path.join(self.workdir, f"ch_{self.layout}")
        if wipe:
            shutil.rmtree(d, ignore_errors=True)
            for sub in ("data", "tmp", "user_files", "format_schemas"):
                os.makedirs(os.path.join(d, sub))
        cfg = os.path.join(d, "config.xml")
        open(cfg, "w").write(CONFIG.format(d=d, http=HTTP_PORT, tcp=TCP_PORT, maxmem=self.max_mem, threads=self.threads,
                                              token=self.token))
        self.dir = d
        self.proc = subprocess.Popen([CH_BIN, "server", f"--config-file={cfg}"], stdout=subprocess.DEVNULL,
                                     stderr=open(os.path.join(d, "stderr.log"), "w"), cwd=d)
        try:
            for _ in range(120):
                if self.proc.poll() is not None:
                    raise RuntimeError("ClickHouse exited with code %s during start; see %s/stderr.log" % (self.proc.returncode, d))
                try:
                    self.cl = clickhouse_connect.get_client(host="127.0.0.1", port=HTTP_PORT, send_receive_timeout=3600)
                    got = self.cl.command("SELECT getMacro('icde5_token')")
                except Exception:
                    time.sleep(1)
                    continue
                if got != self.token:
                    raise RuntimeError("the server answering on port %d is not the one started here" % HTTP_PORT)
                return
            raise RuntimeError("ClickHouse did not start; see %s/stderr.log" % d)
        except BaseException:
            self._terminate()
            raise

    def _insert_parquet(self, table: str, path: str) -> None:
        q = urllib.parse.urlencode({"query": f"INSERT INTO {table} FORMAT Parquet",
                                    "input_format_parquet_allow_missing_columns": 1})
        req = urllib.request.Request(f"http://127.0.0.1:{HTTP_PORT}/?{q}", data=open(path, "rb"), method="POST")
        req.add_header("Content-Length", str(os.path.getsize(path)))
        with urllib.request.urlopen(req, timeout=3600) as r:
            r.read()

    def _cols(self, cols: str) -> str:
        """Column list for CREATE TABLE; ablation X3 (variant zstd) gives every column CODEC(ZSTD(1)); the base is LZ4."""
        if self.variant != "zstd":
            return cols
        return ", ".join(col + " CODEC(ZSTD(1))" for col in cols.split(", "))

    def load(self, prep_dir: str) -> None:
        self._start(load=True)
        c = self.cl.command
        if self.layout == "L1":
            c(f"CREATE TABLE runs_nested ({RUN_COLS}, steps {STEP_T}) ENGINE = MergeTree ORDER BY run_id")
            self._insert_parquet("runs_nested", f"{prep_dir}/nested.parquet")
            c(f"CREATE VIEW runs AS SELECT {RC} FROM runs_nested")
            c("CREATE VIEW steps AS SELECT run_id, s.1 AS step_idx, s.2 AS role, s.3 AS kind, s.5 AS tool_name, "
              "s.6 AS tool_args, lengthUTF8(s.4) AS text_len, s.4 AS text FROM runs_nested ARRAY JOIN steps AS s")
            c("CREATE VIEW steps_text AS SELECT * FROM steps")
        else:
            c(f"CREATE TABLE runs ({self._cols(RUN_COLS)}) ENGINE = MergeTree ORDER BY run_id")
            self._insert_parquet("runs", f"{prep_dir}/runs.parquet")
            if self.layout == "L2":
                skip = ""
                if self.variant == "skipidx":  # ablation X2: n-gram Bloom filter skipping indexes (not on Nullable): ifNull(text, '') and lower(ifNull(text, ''))
                    skip = (", INDEX idx_text ifNull(text, '') TYPE ngrambf_v1(3, 262144, 2, 0) GRANULARITY 1"
                            ", INDEX idx_lower lower(ifNull(text, '')) TYPE ngrambf_v1(3, 262144, 2, 0) GRANULARITY 1")
                c(f"CREATE TABLE steps ({self._cols(STEP_COLS + ', text Nullable(String)')}{skip}) "
                  "ENGINE = MergeTree ORDER BY (run_id, step_idx)")
                self._insert_parquet("steps", f"{prep_dir}/steps_l2.parquet")
                c("CREATE VIEW steps_text AS SELECT * FROM steps")
            else:
                c(f"CREATE TABLE steps ({STEP_COLS}, text_hash Nullable(String)) ENGINE = MergeTree ORDER BY (run_id, step_idx)")
                self._insert_parquet("steps", f"{prep_dir}/steps_l3.parquet")
                c("CREATE TABLE blobs (text_hash String, text String) ENGINE = MergeTree ORDER BY text_hash")
                self._insert_parquet("blobs", f"{prep_dir}/blobs.parquet")
                c("CREATE VIEW steps_text AS SELECT s.run_id AS run_id, s.step_idx AS step_idx, s.role AS role, s.kind AS kind, "
                  "s.tool_name AS tool_name, s.tool_args AS tool_args, s.text_len AS text_len, b.text AS text "
                  "FROM steps AS s LEFT JOIN blobs AS b ON b.text_hash = s.text_hash")
        tables = {"L1": ["runs_nested"], "L2": ["runs", "steps"], "L3": ["runs", "steps", "blobs"]}[self.layout]
        for t in tables:
            c(f"OPTIMIZE TABLE {t} FINAL")

    def _data_present(self) -> bool:
        return os.path.isdir(os.path.join(self.workdir, f"ch_{self.layout}", "data", "store"))

    def open(self) -> None:
        self._start(wipe=False)

    def table_sizes(self) -> dict:
        r = self.cl.query("SELECT table, sum(bytes_on_disk) FROM system.parts WHERE active AND database = currentDatabase() GROUP BY table")
        return {a: int(b) for a, b in r.result_rows}

    def settings(self) -> dict:
        r = self.cl.query("SELECT name, value FROM system.server_settings WHERE name IN "
                          "('max_server_memory_usage', 'mark_cache_size', 'uncompressed_cache_size')").result_rows
        out = {a: int(b) for a, b in r}
        out["max_threads"] = int(self.cl.query("SELECT value FROM system.settings WHERE name = 'max_threads'").result_rows[0][0])
        return out

    def version(self) -> str:
        return "clickhouse " + self.cl.query("SELECT version()").result_rows[0][0]

    def pids(self) -> list:
        return [self.proc.pid] if getattr(self, "proc", None) else [os.getpid()]

    def process_info(self) -> dict:
        return {"server_pid": self.proc.pid} if self.proc is not None else {}

    def query(self, sql: str, timeout: float = 0):
        qs = {"join_use_nulls": 1, "max_threads": self.threads}
        if timeout:
            qs["max_execution_time"] = int(timeout)
            qs["timeout_overflow_mode"] = "throw"
        try:
            r = self.cl.query(sql, settings=qs)
        except Exception as e:
            if "TIMEOUT_EXCEEDED" in str(e) or "Timeout exceeded" in str(e):
                raise TimeoutError("query exceeded %s s" % timeout) from e
            raise
        return [tuple(row) for row in r.result_rows]

    def size_bytes(self) -> int:
        r = self.cl.query("SELECT sum(bytes_on_disk) FROM system.parts WHERE active AND database = currentDatabase()")
        return int(r.result_rows[0][0] or 0)

    def _terminate(self) -> None:
        """Stop the server process started by this engine and wait for it (idempotent)."""
        proc, self.proc = self.proc, None
        if proc is None or proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=30)
        except Exception:
            proc.kill()
            proc.wait(timeout=30)

    def close(self) -> None:
        cl, self.cl = self.cl, None
        try:
            if cl is not None:
                cl.close()
        finally:
            self._terminate()
