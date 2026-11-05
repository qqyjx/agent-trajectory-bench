"""Engine interface and SQL dialect macros."""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable


@dataclass
class Dialect:
    name: str
    contains: Callable[[str, str], str]
    length: Callable[[str], str]
    substr: Callable[[str, int, int], str]
    to_double: Callable[[str], str]

    def lower(self, x: str) -> str:
        return f"lower({x})"


DUCKDB = Dialect("duckdb", lambda x, lit: f"contains({x}, {lit})", lambda x: f"length({x})",
                 lambda x, a, b: f"substr({x}, {a}, {b})", lambda x: f"CAST({x} AS DOUBLE)")
POSTGRES = Dialect("postgres", lambda x, lit: f"(position({lit} in {x}) > 0)", lambda x: f"length({x})",
                   lambda x, a, b: f"substr({x}, {a}, {b})", lambda x: f"CAST({x} AS DOUBLE PRECISION)")
SQLITE = Dialect("sqlite", lambda x, lit: f"(instr({x}, {lit}) > 0)", lambda x: f"length({x})",
                 lambda x, a, b: f"substr({x}, {a}, {b})", lambda x: f"CAST({x} AS REAL)")
CLICKHOUSE = Dialect("clickhouse", lambda x, lit: f"(position({x}, {lit}) > 0)", lambda x: f"lengthUTF8({x})",
                     lambda x, a, b: f"substringUTF8({x}, {a}, {b})", lambda x: f"CAST({x} AS Float64)")


class Engine:
    """One engine x one layout. Subclasses implement `load`, `query`, `size_bytes`."""
    name = "?"
    dialect: Dialect
    supports_sql = True

    prep_dir = None

    def __init__(self, layout: str, workdir: str, variant: str = None):
        assert layout in ("L1", "L2", "L3")
        if variant is not None:
            from .variants import ABLATIONS
            assert (self.name, layout, variant) in ABLATIONS, "unknown ablation variant %s/%s/%s" % (self.name, layout, variant)
        self.layout, self.workdir, self.variant = layout, workdir, variant
        self.load_seconds = None

    # ---- completion marker (see marker.py)
    def table_files(self) -> dict:
        """Base table -> prepared file it is loaded from."""
        return {"L1": {"runs_nested": "nested"}, "L2": {"runs": "runs", "steps": "steps_l2"},
                "L3": {"runs": "runs", "steps": "steps_l3", "blobs": "blobs"}}[self.layout]

    def marker_file(self) -> str:
        from . import marker
        return marker.marker_path(self.workdir, self.name, self.layout, self.variant)

    def table_counts(self) -> dict:
        """Row count of every base table, read from the open engine."""
        return {t: int(self.query(f"SELECT count(*) FROM {t}")[0][0]) for t in self.table_files()}

    def expected_counts(self, prep_dir: str) -> dict:
        from . import marker
        return marker.expected_counts(self.table_files(), marker.prep_manifest(prep_dir))

    def check_counts(self, prep_dir: str) -> dict:
        """Raise LoadError unless the row counts of the open engine equal the prepared files. Returns the counts."""
        from . import marker
        got, want = self.table_counts(), self.expected_counts(prep_dir)
        if got != want:
            raise marker.LoadError("%s/%s: loaded row counts %s differ from the prepared files %s" % (self.name, self.layout, got, want))
        return got

    def verify_loaded(self, prep_dir: str) -> dict:
        """Check an open engine before timing (engines may use a cheaper check than a full count)."""
        return self.check_counts(prep_dir)

    def finish_load(self, prep_dir: str) -> None:
        """After a successful load: check the counts against the prepared files, then write the marker."""
        from . import marker
        counts = self.check_counts(prep_dir)
        man = marker.prep_manifest(prep_dir)
        extra = self.marker_extra()
        marker.write_marker(self.marker_file(), engine=self.name, layout=self.layout, variant=self.variant, counts=counts,
                            expected_counts=marker.expected_counts(self.table_files(), man),
                            prep_manifest_sha256=man["sha256"], settings=marker.registered_settings(),
                            engine_version=self.version(), load_seconds=self.load_seconds, **extra)

    def marker_extra(self) -> dict:
        return {}

    def _data_present(self) -> bool:
        """True if the engine's files are in `workdir` (a partial load counts); `exists` adds the marker check."""
        return False

    def exists(self, prep_dir: str = None) -> bool:
        """True if the loaded data is present and complete: a valid marker whose row counts equal the counts the
        prep manifest implies. A partial load has no marker. The reason of a False is in `exists_reason`."""
        from . import marker
        self.exists_reason = ""
        if not self._data_present():
            self.exists_reason = "no data"
            return False
        prep = prep_dir or self.prep_dir
        try:
            ok, why = marker.check_marker(
                self.marker_file(), expected=self.expected_counts(prep) if prep else None,
                manifest_sha=marker.prep_manifest(prep)["sha256"] if prep else None, settings_now=marker.registered_settings())
        except (KeyError, OSError) as e:
            ok, why = False, "prep manifest unreadable: %r" % e
        self.exists_reason = why
        return ok

    def loaded_info(self) -> dict:
        from . import marker
        m = marker.read_marker(self.marker_file()) or {}
        return {"counts": m.get("counts"), "prep_manifest_sha256": m.get("prep_manifest_sha256")}

    def load(self, prep_dir: str) -> None:
        raise NotImplementedError

    def open(self) -> None:
        """Attach to data already loaded by `load` (after a restart). Default: nothing to do."""

    def version(self) -> str:
        return "?"

    def settings(self) -> dict:
        """Settings in force in the open engine (written to the timing records)."""
        return {}

    def process_info(self) -> dict:
        """Identity of the server process (pid, start time) for the block record; {} for in-process engines."""
        return {}

    def pids(self) -> list:
        """Process ids whose resident memory belongs to this engine (server processes or this process)."""
        import os
        return [os.getpid()]

    def query(self, sql: str, timeout: float = 0) -> list:
        """Run one query; `timeout` seconds (0 = none); raises TimeoutError when it is exceeded."""
        raise NotImplementedError

    def table_sizes(self) -> dict:
        """Bytes on disk per base table (best effort; used to project replicas)."""
        return {}

    def destroy(self) -> None:
        """Remove the loaded data from disk (and the marker)."""
        import shutil
        from . import marker
        marker.remove_marker(self.marker_file())
        shutil.rmtree(self.workdir, ignore_errors=True)

    def size_bytes(self) -> int:
        raise NotImplementedError

    def close(self) -> None:
        pass

    persists = True  # False for engines that only create views over the prepared files

    def timed_load(self, prep_dir: str) -> None:
        """Load and time it. The marker of an earlier load is removed first; the new one is written after the
        clock has stopped, and only when the loaded row counts equal the prepared files."""
        from . import marker
        marker.remove_marker(self.marker_file())
        t = time.perf_counter()
        self.load(prep_dir)
        self.load_seconds = time.perf_counter() - t
        if self.persists:
            self.finish_load(prep_dir)
