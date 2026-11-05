"""Engine memory and thread settings of PREREG v1, section 3 (one place; engines read them from here).

Query period (every timed block):
  DuckDB (and Parquet, which DuckDB reads)  memory_limit = 32GB
  ClickHouse                                max_server_memory_usage = 32 GiB
  PostgreSQL                                shared_buffers = 8GB, effective_cache_size = 24GB, work_mem = 256MB
  SQLite                                    cache_size = 8 GiB (PRAGMA cache_size = -8388608, KiB)
Load period: ClickHouse max_server_memory_usage = 40 GiB (affects ingest time only; stated in the paper).
All other settings are engine defaults. Threads: the number of cores the process may run on (the pinned
cores), for DuckDB `threads` and ClickHouse `max_threads`; PostgreSQL keeps its default parallelism.

Environment overrides exist for development machines with little memory (ENGINE_MEM, CH_MAX_MEMORY,
PG_SHARED_BUFFERS, PG_EFFECTIVE_CACHE_SIZE, PG_WORK_MEM, SQLITE_CACHE_KIB, ENGINE_THREADS). `effective()`
reports what is in force; `check_registered()` raises when any value differs from PREREG, and the timing
harness calls it before every non-dev scale.
"""
from __future__ import annotations

import os

GIB = 2 ** 30

PREREG = {
    "duckdb_memory_limit": "32GB",
    "clickhouse_max_server_memory_usage_query": 32 * GIB,
    "clickhouse_max_server_memory_usage_load": 40 * GIB,
    "postgres_shared_buffers": "8GB",
    "postgres_effective_cache_size": "24GB",
    "postgres_work_mem": "256MB",
    "sqlite_cache_size_kib": 8 * 1024 * 1024,
}


def duckdb_memory_limit() -> str:
    return os.environ.get("ENGINE_MEM", PREREG["duckdb_memory_limit"])


def clickhouse_max_memory(load: bool) -> int:
    default = PREREG["clickhouse_max_server_memory_usage_load" if load else "clickhouse_max_server_memory_usage_query"]
    return int(os.environ.get("CH_MAX_MEMORY", default))


def postgres_settings() -> dict:
    return {"shared_buffers": os.environ.get("PG_SHARED_BUFFERS", PREREG["postgres_shared_buffers"]),
            "effective_cache_size": os.environ.get("PG_EFFECTIVE_CACHE_SIZE", PREREG["postgres_effective_cache_size"]),
            "work_mem": os.environ.get("PG_WORK_MEM", PREREG["postgres_work_mem"])}


def sqlite_cache_kib() -> int:
    return int(os.environ.get("SQLITE_CACHE_KIB", PREREG["sqlite_cache_size_kib"]))


def threads() -> int:
    v = os.environ.get("ENGINE_THREADS")
    return int(v) if v else len(os.sched_getaffinity(0))


def effective() -> dict:
    return {"duckdb_memory_limit": duckdb_memory_limit(),
            "clickhouse_max_server_memory_usage_query": clickhouse_max_memory(False),
            "clickhouse_max_server_memory_usage_load": clickhouse_max_memory(True),
            "postgres_shared_buffers": postgres_settings()["shared_buffers"],
            "postgres_effective_cache_size": postgres_settings()["effective_cache_size"],
            "postgres_work_mem": postgres_settings()["work_mem"],
            "sqlite_cache_size_kib": sqlite_cache_kib(),
            "threads": threads()}


class SettingsMismatch(RuntimeError):
    pass


_UNITS = {"kib": 2 ** 10, "mib": 2 ** 20, "gib": 2 ** 30, "tib": 2 ** 40, "kb": 1e3, "mb": 1e6, "gb": 1e9, "tb": 1e12}


def parse_bytes(s) -> float:
    """'29.8 GiB', '32GB', '256MB' -> bytes."""
    import re
    m = re.fullmatch(r"\s*([0-9.]+)\s*([A-Za-z]+)\s*", str(s))
    if not m or m.group(2).lower() not in _UNITS:
        raise ValueError("cannot read a size from %r" % (s,))
    return float(m.group(1)) * _UNITS[m.group(2).lower()]


def check_live(engine: str, live: dict) -> list:
    """Problems of the settings read back from the open engine (`Engine.settings()`) against PREREG section 3.
    Only used in a registered run; the engines with no memory or thread setting return no problems."""
    out = []

    def same_size(name, got, want):
        try:
            if abs(parse_bytes(got) - parse_bytes(want)) > 0.01 * parse_bytes(want):
                out.append("%s is %s, registered %s" % (name, got, want))
        except ValueError as e:
            out.append("%s: %s" % (name, e))

    th = threads()
    if engine in ("duckdb", "parquet"):
        same_size("duckdb memory_limit", live.get("memory_limit"), PREREG["duckdb_memory_limit"])
        if live.get("threads") != th:
            out.append("duckdb threads is %s, registered %s" % (live.get("threads"), th))
    elif engine == "sqlite":
        want = -PREREG["sqlite_cache_size_kib"]
        if live.get("cache_size_pages_or_neg_kib") != want:
            out.append("sqlite cache_size is %s, registered %s" % (live.get("cache_size_pages_or_neg_kib"), want))
    elif engine == "postgres":
        for k, key in (("shared_buffers", "postgres_shared_buffers"), ("effective_cache_size", "postgres_effective_cache_size"),
                       ("work_mem", "postgres_work_mem")):
            same_size("postgres " + k, live.get(k), PREREG[key])
    elif engine == "clickhouse":
        want = PREREG["clickhouse_max_server_memory_usage_query"]
        if live.get("max_server_memory_usage") != want:
            out.append("clickhouse max_server_memory_usage is %s, registered %s" % (live.get("max_server_memory_usage"), want))
        if live.get("max_threads") != th:
            out.append("clickhouse max_threads is %s, registered %s" % (live.get("max_threads"), th))
    return out


def check_registered() -> None:
    eff = effective()
    bad = {k: (eff[k], v) for k, v in PREREG.items() if eff[k] != v}
    if bad:
        raise SystemExit("engine settings differ from PREREG (effective, registered): %s" % bad)
