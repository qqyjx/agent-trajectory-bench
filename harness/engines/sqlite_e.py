"""SQLite (stdlib sqlite3, JSON1)."""
from __future__ import annotations

import os
import sqlite3

import pyarrow.parquet as pq

from . import settings
from .base import SQLITE, Engine
from harness import hostguard
from harness.ingest.common import dumps

RC = "run_id, source, agent_type, framework, model, task_id, resolved, reward, status, meta_json, n_steps, n_tool_calls".split(", ")
SC = "run_id, step_idx, role, kind, tool_name, tool_args, text_len".split(", ")


def _batches(path, size=20000):
    for b in pq.ParquetFile(path).iter_batches(batch_size=size):
        hostguard.checkpoint()
        yield b.to_pylist()


class SqliteEngine(Engine):
    name = "sqlite"
    dialect = SQLITE

    def load(self, prep_dir: str) -> None:
        os.makedirs(self.workdir, exist_ok=True)
        self.path = os.path.join(self.workdir, f"sqlite_{self.layout}.db")
        for suf in ("", "-wal", "-shm", "-journal"):
            if os.path.exists(self.path + suf):
                os.remove(self.path + suf)
        c = self.con = sqlite3.connect(self.path, check_same_thread=False)
        c.execute("PRAGMA cache_size=-%d" % settings.sqlite_cache_kib())
        c.execute("PRAGMA journal_mode=OFF")
        c.execute("PRAGMA synchronous=OFF")
        RUN = ("run_id TEXT PRIMARY KEY, source TEXT, agent_type TEXT, framework TEXT, model TEXT, task_id TEXT, "
               "resolved INTEGER, reward REAL, status TEXT, meta_json TEXT, n_steps INTEGER, n_tool_calls INTEGER")
        if self.layout == "L1":
            # run columns as ordinary columns, `steps` as one JSON text column (the nested part)
            c.execute(f"CREATE TABLE runs_nested ({RUN}, steps TEXT)")
            for rows in _batches(f"{prep_dir}/nested.parquet", 500):
                c.executemany("INSERT INTO runs_nested VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                              [tuple(r[k] for k in RC) + (dumps(r["steps"]),) for r in rows])
            c.execute("CREATE VIEW runs AS SELECT " + ", ".join(RC) + " FROM runs_nested")
            c.execute("CREATE VIEW steps AS SELECT d.run_id AS run_id, json_extract(e.value,'$.step_idx') AS step_idx, "
                      "json_extract(e.value,'$.role') AS role, json_extract(e.value,'$.kind') AS kind, "
                      "json_extract(e.value,'$.tool_name') AS tool_name, json_extract(e.value,'$.tool_args') AS tool_args, "
                      "length(json_extract(e.value,'$.text')) AS text_len, json_extract(e.value,'$.text') AS text "
                      "FROM runs_nested d, json_each(d.steps) e")
            c.execute("CREATE VIEW steps_text AS SELECT * FROM steps")
        else:
            c.execute(f"CREATE TABLE runs ({RUN})")
            for rows in _batches(f"{prep_dir}/runs.parquet"):
                c.executemany("INSERT INTO runs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", [tuple(r[k] for k in RC) for r in rows])
            if self.layout == "L2":
                c.execute("CREATE TABLE steps (run_id TEXT, step_idx INTEGER, role TEXT, kind TEXT, tool_name TEXT, "
                          "tool_args TEXT, text_len INTEGER, text TEXT, PRIMARY KEY (run_id, step_idx))")
                for rows in _batches(f"{prep_dir}/steps_l2.parquet"):
                    c.executemany("INSERT INTO steps VALUES (?,?,?,?,?,?,?,?)", [tuple(r[k] for k in SC + ["text"]) for r in rows])
                c.execute("CREATE VIEW steps_text AS SELECT * FROM steps")
                if self.variant == "fts":  # ablation X2: trigram FTS5 index over the observation texts
                    c.execute("CREATE VIRTUAL TABLE steps_fts USING fts5(text, content='steps', content_rowid='rowid', "
                              "tokenize='trigram')")
                    c.execute("INSERT INTO steps_fts(rowid, text) SELECT rowid, text FROM steps "
                              "WHERE kind = 'observation' AND text IS NOT NULL")
            else:
                c.execute("CREATE TABLE steps (run_id TEXT, step_idx INTEGER, role TEXT, kind TEXT, tool_name TEXT, "
                          "tool_args TEXT, text_len INTEGER, text_hash TEXT, PRIMARY KEY (run_id, step_idx))")
                for rows in _batches(f"{prep_dir}/steps_l3.parquet"):
                    c.executemany("INSERT INTO steps VALUES (?,?,?,?,?,?,?,?)", [tuple(r[k] for k in SC + ["text_hash"]) for r in rows])
                c.execute("CREATE TABLE blobs (text_hash TEXT PRIMARY KEY, text TEXT)")
                for rows in _batches(f"{prep_dir}/blobs.parquet", 5000):
                    c.executemany("INSERT INTO blobs VALUES (?,?)", [(r["text_hash"], r["text"]) for r in rows])
                c.execute("CREATE VIEW steps_text AS SELECT s.run_id, s.step_idx, s.role, s.kind, s.tool_name, s.tool_args, "
                          "s.text_len, b.text FROM steps s LEFT JOIN blobs b ON b.text_hash = s.text_hash")
        c.commit()
        c.execute("ANALYZE")
        c.commit()

    def _data_present(self) -> bool:
        return os.path.exists(os.path.join(self.workdir, f"sqlite_{self.layout}.db"))

    def open(self) -> None:
        self.path = os.path.join(self.workdir, f"sqlite_{self.layout}.db")
        self.con = sqlite3.connect(self.path, check_same_thread=False)
        self.con.execute("PRAGMA cache_size=-%d" % settings.sqlite_cache_kib())

    def settings(self) -> dict:
        return {"cache_size_pages_or_neg_kib": self.con.execute("PRAGMA cache_size").fetchone()[0],
                "page_size": self.con.execute("PRAGMA page_size").fetchone()[0]}

    def version(self) -> str:
        return "sqlite " + sqlite3.sqlite_version

    def table_sizes(self) -> dict:
        owner = dict(self.con.execute("select name, tbl_name from sqlite_master").fetchall())
        out = {}
        for name, sz in self.con.execute("select name, sum(pgsize) from dbstat group by name").fetchall():
            t = owner.get(name, name)
            out[t] = out.get(t, 0) + sz
        return out

    def query(self, sql: str, timeout: float = 0):
        import threading
        timer = None
        if timeout:
            timer = threading.Timer(timeout, self.con.interrupt)
            timer.start()
        try:
            return self.con.execute(sql).fetchall()
        except sqlite3.OperationalError as e:
            if "interrupted" in str(e):
                raise TimeoutError("query exceeded %s s" % timeout) from e
            raise
        finally:
            if timer:
                timer.cancel()

    def size_bytes(self) -> int:
        return os.path.getsize(self.path)

    def close(self) -> None:
        con, self.con = getattr(self, "con", None), None
        if con is not None:
            con.close()
