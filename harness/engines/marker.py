"""Completion markers of loaded engine data and the manifest of the prepared Parquet files.

A load writes `loaded_<engine>_<layout>[_<variant>].json` into the engine's work directory, after the
load has finished and the row count of every base table equals the row count of the prepared file it came
from. `exists()` of every engine is true only for a directory with a valid marker: its counts equal the
counts the current prep manifest implies, its prep manifest hash equals the current one, and the PREREG
engine settings in force at load time equal the current ones. A load that was interrupted writes no marker.

Prep manifest: for every prepared Parquet file the row count (from the footer), the size and the sha256;
`manifest["sha256"]` is the sha256 of the canonical JSON of the `files` entry.
"""
from __future__ import annotations

import hashlib
import json
import os

import pyarrow.parquet as pq

PREP_FILES = ("runs", "steps_l2", "steps_l3", "blobs", "nested")

_CACHE = {}


class LoadError(RuntimeError):
    """The loaded row counts differ from the prepared files."""


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 22), b""):
            h.update(b)
    return h.hexdigest()


def prep_manifest(prep_dir: str) -> dict:
    """{"files": {name: {"rows", "bytes", "sha256"}}, "sha256": ...} of the Parquet files in `prep_dir`."""
    files = {}
    for name in PREP_FILES:
        p = os.path.join(prep_dir, name + ".parquet")
        if not os.path.exists(p):
            continue
        st = os.stat(p)
        key = (os.path.abspath(p), st.st_size, st.st_mtime_ns)
        if key not in _CACHE:
            _CACHE[key] = {"rows": pq.ParquetFile(p).metadata.num_rows, "bytes": st.st_size, "sha256": _sha256_file(p)}
        files[name] = _CACHE[key]
    return {"files": files, "sha256": hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()}


def expected_counts(table_files: dict, manifest: dict) -> dict:
    """{table: rows}: `table_files` maps each base table to the prepared file it is loaded from."""
    return {t: manifest["files"][f]["rows"] for t, f in table_files.items()}


def marker_path(workdir: str, name: str, layout: str, variant=None) -> str:
    return os.path.join(workdir, "loaded_%s_%s%s.json" % (name, layout, "_" + variant if variant else ""))


def remove_marker(path: str) -> None:
    try:
        os.remove(path)
    except FileNotFoundError:
        pass


def write_marker(path: str, **fields) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(fields, f, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def read_marker(path: str):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def check_marker(path: str, expected: dict = None, manifest_sha: str = None, settings_now: dict = None):
    """(ok, reason). With `expected` and `manifest_sha` the marker must match them; without, it must only
    be consistent with itself (its counts equal the counts it names as expected)."""
    m = read_marker(path)
    if m is None:
        return False, "no completion marker"
    if m.get("counts") != m.get("expected_counts"):
        return False, "marker counts differ from the counts it was written against"
    if expected is not None and m.get("counts") != expected:
        return False, "row counts %s differ from the prep manifest %s" % (m.get("counts"), expected)
    if manifest_sha is not None and m.get("prep_manifest_sha256") != manifest_sha:
        return False, "prep manifest hash differs"
    if settings_now is not None and m.get("settings") != settings_now:
        return False, "engine settings at load time differ from the current ones"
    return True, ""


def registered_settings() -> dict:
    """The settings that shape stored data or its access, as in force now (PREREG keys of settings.py, not threads)."""
    from . import settings
    eff = settings.effective()
    return {k: eff[k] for k in settings.PREREG if k in eff and k != "threads"}
