"""Digest of a normalized query result (shared by the timing driver, the readout and the reference)."""
from __future__ import annotations

import hashlib


def _canon(v):
    return int(v) if isinstance(v, float) and v == v and abs(v) < 1e15 and v == int(v) else v


def digest(rows) -> str:
    """Hash of the normalized result; integral floats count as integers (engines differ in AVG typing)."""
    canon = [tuple(_canon(v) for v in r) for r in rows]
    return hashlib.sha256(repr(canon).encode("utf-8", "replace")).hexdigest()[:16]
