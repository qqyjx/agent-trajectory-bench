"""Code identifier of the registered code (PREREG v1, header).

id = sha256 of the lines
  harness=<git tree hash of HEAD:harness>
  requirements.lock=<sha256 of the file>
  dev_runs=<sha256 of data/splits/dev_runs.json>
  source_manifests=<git tree hash of HEAD:docs/infra/source_manifests>
The working tree under harness/, requirements.lock, data/splits and the manifests must equal HEAD
(a dirty tree has no identifier). Amendment A0 writes the id to docs/prereg/REGISTERED_CODE_ID;
`check_registered()` is called by the timing harness before any registered block.

usage: python -m harness.codeid          prints the components and the id
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PATHS = ["harness", "requirements.lock", "data/splits/dev_runs.json", "docs/infra/source_manifests"]


def _git(repo, *args) -> str:
    r = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError("git %s failed: %s" % (" ".join(args), r.stderr.strip()))
    return r.stdout.strip()


def _sha256(path) -> str:
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def components(repo: str = REPO) -> dict:
    dirty = _git(repo, "status", "--porcelain", "--untracked-files=all", "--", *PATHS)
    if dirty:
        raise RuntimeError("registered code is not committed:\n" + dirty)
    return {"harness": _git(repo, "rev-parse", "HEAD:harness"),
            "requirements.lock": _sha256(os.path.join(repo, "requirements.lock")),
            "dev_runs": _sha256(os.path.join(repo, "data/splits/dev_runs.json")),
            "source_manifests": _git(repo, "rev-parse", "HEAD:docs/infra/source_manifests")}


def code_id(repo: str = REPO) -> str:
    c = components(repo)
    text = "".join("%s=%s\n" % (k, c[k]) for k in ("harness", "requirements.lock", "dev_runs", "source_manifests"))
    return hashlib.sha256(text.encode()).hexdigest()


def check_registered(repo: str = REPO) -> str:
    """Return the id; raise SystemExit when docs/prereg/REGISTERED_CODE_ID is missing or differs."""
    path = os.path.join(repo, "docs", "prereg", "REGISTERED_CODE_ID")
    if not os.path.exists(path):
        sys.exit("registered timing needs docs/prereg/REGISTERED_CODE_ID (written by amendment A0)")
    want = open(path).read().strip()
    try:
        got = code_id(repo)
    except RuntimeError as e:
        sys.exit(str(e))
    if got != want:
        sys.exit("code identifier %s differs from the registered %s" % (got, want))
    return got


if __name__ == "__main__":
    for k, v in components().items():
        print("%-18s %s" % (k, v))
    print("code id            %s" % code_id())
