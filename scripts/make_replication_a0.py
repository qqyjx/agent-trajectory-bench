#!/usr/bin/env python3
"""Write the amendment file for a timing rerun on another host (the registered A0.json names the host of the paper).

usage: python3 scripts/make_replication_a0.py --cores 3-8,10-19 [--prereg-commit SHA]
The registered-run guard (`harness.prereg_a0.check_registered_run`) binds a run to three things that differ in this
repository: the commit of the registration, the code identifier and the NUMA node 0 core list of the host.
This script writes
  docs/prereg/A0_replication.json   A0.json with prereg_commit (default: the commit that first added PREREG_V1.md
                                    to this repository), code_id (computed now) and cores replaced; everything
                                    else (k, plan, params sha256, x2_postgres) is copied from A0.json
  docs/prereg/REGISTERED_CODE_ID    the code identifier computed now
Then commit both files and run the timing with `--a0 docs/prereg/A0_replication.json`
and PREREG_MERGED set to the prereg_commit. The records of such a run carry the replication values in their
`env` record; they are not the registered records.
"""
import argparse
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from harness import codeid, prereg_a0  # noqa: E402


def git(*a):
    r = subprocess.run(["git", "-C", ROOT, *a], capture_output=True, text=True)
    if r.returncode:
        sys.exit("git %s: %s" % (" ".join(a), r.stderr.strip()))
    return r.stdout.strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cores", required=True, help="16 logical cores on NUMA node 0 of this host, e.g. 3-8,10-19")
    ap.add_argument("--prereg-commit", default=None)
    a = ap.parse_args()
    if len(prereg_a0.parse_core_list(a.cores)) != 16:
        sys.exit("--cores must name exactly 16 cores")
    commit = a.prereg_commit or git("log", "--diff-filter=A", "--format=%H", "--", "docs/prereg/PREREG_V1.md").splitlines()[-1]
    commit = git("rev-parse", "--verify", commit + "^{commit}")
    new_id = codeid.code_id(ROOT)
    d = json.load(open(os.path.join(ROOT, "docs/prereg/A0.json")))
    d.update({"prereg_commit": commit, "code_id": new_id, "cores": a.cores})
    with open(os.path.join(ROOT, "docs/prereg/A0_replication.json"), "w") as f:
        json.dump(d, f, indent=1, sort_keys=True)
        f.write("\n")
    with open(os.path.join(ROOT, "docs/prereg/REGISTERED_CODE_ID"), "w") as f:
        f.write(new_id + "\n")
    print("prereg_commit", commit)
    print("code_id      ", new_id)
    print("wrote docs/prereg/A0_replication.json and docs/prereg/REGISTERED_CODE_ID; commit both before the timing run")


if __name__ == "__main__":
    main()
