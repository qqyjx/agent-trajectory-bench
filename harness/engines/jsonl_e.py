"""JSONL + zstd, one JSON document per run, scanned by Python (the "one-off script" baseline)."""
from __future__ import annotations

import io
import json
import os

import pyarrow.parquet as pq
import zstandard

from .base import Engine
from harness import hostguard
from harness.ingest.common import dumps


class JsonlZstdEngine(Engine):
    name = "jsonl_zstd"
    supports_sql = False

    def load(self, prep_dir: str) -> None:
        assert self.layout == "L1", "JSONL is a nested layout"
        os.makedirs(self.workdir, exist_ok=True)
        self.path = os.path.join(self.workdir, "runs.jsonl.zst")
        cctx = zstandard.ZstdCompressor(level=3)
        with open(self.path, "wb") as fh, cctx.stream_writer(fh) as w:
            for b in pq.ParquetFile(f"{prep_dir}/nested.parquet").iter_batches(batch_size=500):
                hostguard.checkpoint()
                for r in b.to_pylist():
                    w.write((dumps(r) + "\n").encode("utf-8"))

    def docs(self):
        """Stream the documents (decompress + parse on every call, as a script would)."""
        with open(self.path, "rb") as fh:
            rd = zstandard.ZstdDecompressor().stream_reader(fh)
            for line in io.TextIOWrapper(rd, encoding="utf-8"):
                yield json.loads(line)

    def _data_present(self) -> bool:
        return os.path.exists(os.path.join(self.workdir, "runs.jsonl.zst"))

    def table_files(self) -> dict:
        return {"documents": "nested"}

    def table_counts(self) -> dict:
        """Documents in the file (one per line): a streamed decompression, no JSON parsing."""
        n = 0
        with open(self.path, "rb") as fh:
            rd = zstandard.ZstdDecompressor().stream_reader(fh)
            while True:
                b = rd.read(1 << 24)
                if not b:
                    break
                n += b.count(b"\n")
        return {"documents": n}

    def marker_extra(self) -> dict:
        return {"data_bytes": os.path.getsize(self.path)}

    def verify_loaded(self, prep_dir: str) -> dict:
        """At open time only the file size is compared with the marker (a full count takes minutes at 100%)."""
        from . import marker
        m = marker.read_marker(self.marker_file())
        if m is None or m.get("data_bytes") != os.path.getsize(self.path):
            raise marker.LoadError("jsonl_zstd: file size differs from the completion marker")
        if m["counts"] != self.expected_counts(prep_dir):
            raise marker.LoadError("jsonl_zstd: marker counts differ from the prepared files")
        return m["counts"]

    def open(self) -> None:
        self.path = os.path.join(self.workdir, "runs.jsonl.zst")

    def version(self) -> str:
        return "zstandard " + zstandard.__version__ + " + python json"

    def docs_with_deadline(self, timeout: float):
        import time
        end = time.monotonic() + timeout if timeout else None
        for d in self.docs():
            if end is not None and time.monotonic() > end:
                raise TimeoutError("query exceeded %s s" % timeout)
            yield d

    def size_bytes(self) -> int:
        return os.path.getsize(self.path)
