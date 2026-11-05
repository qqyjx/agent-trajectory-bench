"""DuckDB: a database file ("duckdb") or views over Parquet files ("parquet")."""
from __future__ import annotations

import os

import duckdb

from . import settings
from .base import DUCKDB, Engine

RUN_C = "run_id, source, agent_type, framework, model, task_id, resolved, reward, status, meta_json, n_steps, n_tool_calls"


class DuckEngine(Engine):
    name = "duckdb"
    dialect = DUCKDB
    persist = True

    @property
    def threads(self) -> int:
        return settings.threads()

    @property
    def mem(self) -> str:
        return settings.duckdb_memory_limit()

    def _mk(self, kind: str, name: str, sql: str) -> None:
        self.con.execute(f"CREATE {kind} {name} AS {sql}")

    def load(self, prep_dir: str) -> None:
        os.makedirs(self.workdir, exist_ok=True)
        path = os.path.join(self.workdir, f"{self.name}_{self.layout}.duckdb") if self.persist else ":memory:"
        if self.persist and os.path.exists(path):
            os.remove(path)
        self.path = path
        self.con = duckdb.connect(path)
        self.con.execute(f"SET threads={self.threads}; SET memory_limit='{self.mem}'")
        t = "TABLE" if self.persist else "VIEW"
        rp = lambda n: f"SELECT * FROM read_parquet('{prep_dir}/{n}.parquet')"
        if self.layout == "L1":
            self._mk(t, "runs_nested", rp("nested"))
            self._mk("VIEW", "runs", f"SELECT {RUN_C} FROM runs_nested")
            self._mk("VIEW", "steps", "SELECT run_id, s.step_idx AS step_idx, s.role AS role, s.kind AS kind, "
                     "s.tool_name AS tool_name, s.tool_args AS tool_args, length(s.text) AS text_len, s.text AS text "
                     "FROM (SELECT run_id, unnest(steps) AS s FROM runs_nested)")
            self._mk("VIEW", "steps_text", "SELECT * FROM steps")
        elif self.layout == "L2":
            self._mk(t, "runs", rp("runs"))
            self._mk(t, "steps", rp("steps_l2"))
            self._mk("VIEW", "steps_text", "SELECT * FROM steps")
        else:
            self._mk(t, "runs", rp("runs"))
            self._mk(t, "steps", rp("steps_l3"))
            self._mk(t, "blobs", rp("blobs"))
            self._mk("VIEW", "steps_text", "SELECT s.run_id, s.step_idx, s.role, s.kind, s.tool_name, s.tool_args, "
                     "s.text_len, b.text FROM steps s LEFT JOIN blobs b ON b.text_hash = s.text_hash")
        if self.persist:
            self.con.execute("CHECKPOINT")

    def _path(self) -> str:
        return os.path.join(self.workdir, f"{self.name}_{self.layout}.duckdb")

    def _data_present(self) -> bool:
        return self.persist and os.path.exists(self._path())

    def open(self) -> None:
        if self.persist:
            self.path = self._path()
            self.con = duckdb.connect(self.path)
            self.con.execute(f"SET threads={self.threads}; SET memory_limit='{self.mem}'")

    def version(self) -> str:
        return "duckdb " + duckdb.__version__

    def settings(self) -> dict:
        c = self.con.execute
        return {"memory_limit": c("SELECT current_setting('memory_limit')").fetchone()[0],
                "threads": int(c("SELECT current_setting('threads')").fetchone()[0])}

    def table_sizes(self) -> dict:
        """Approximation: distinct storage blocks of the table x 256 KiB."""
        if not self.persist:
            return {}
        out = {}
        for (t,) in self.con.execute("select table_name from duckdb_tables()").fetchall():
            n = self.con.execute(f"select count(distinct block_id) from pragma_storage_info('{t}') where block_id >= 0").fetchone()[0]
            out[t] = n * 262144
        return out

    def query(self, sql: str, timeout: float = 0):
        import threading
        timer = None
        if timeout:
            timer = threading.Timer(timeout, self.con.interrupt)
            timer.start()
        try:
            return self.con.execute(sql).fetchall()
        except duckdb.InterruptException as e:
            raise TimeoutError("query exceeded %s s" % timeout) from e
        finally:
            if timer:
                timer.cancel()

    def size_bytes(self) -> int:
        if self.persist:
            self.con.execute("CHECKPOINT")
            return os.path.getsize(self.path)
        return 0  # sizes of the Parquet files are reported by prep

    def close(self) -> None:
        con, self.con = getattr(self, "con", None), None
        if con is not None:
            con.close()


class ParquetEngine(DuckEngine):
    """Queries run by DuckDB directly on the Parquet files (no database file)."""
    name = "parquet"
    persist = False
    persists = False
