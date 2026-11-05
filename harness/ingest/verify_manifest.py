"""Check downloaded files against docs/infra/source_manifests/*.sha256.

usage: verify_manifest.py RAW_DIR MANIFEST_DIR
A manifest `X.sha256` is checked against RAW_DIR/X (or RAW_DIR/git/X). Files missing on disk are reported
as missing (not an error for manifests of sources that were not fetched).
"""
import os
import sys

from .manifest import sha256


def main(raw, mdir):
    bad = missing = ok = 0
    for mf in sorted(os.listdir(mdir)):
        if not mf.endswith(".sha256"):
            continue
        name = mf[:-7]
        top = next((p for p in (os.path.join(raw, name), os.path.join(raw, "git", name)) if os.path.isdir(p)), None)
        if top is None:
            print("skip (not fetched):", name)
            continue
        n_ok = n_bad = n_miss = 0
        for line in open(os.path.join(mdir, mf)):
            if line.startswith("#") or not line.strip():
                continue
            h, size, rel = line.rstrip("\n").split("  ", 2)
            fp = os.path.join(top, rel)
            if not os.path.exists(fp):
                n_miss += 1
            elif os.path.getsize(fp) != int(size) or sha256(fp) != h:
                n_bad += 1
                print("MISMATCH", name, rel)
            else:
                n_ok += 1
        print("%-48s ok %6d  mismatch %d  missing %d" % (name, n_ok, n_bad, n_miss), flush=True)
        ok += n_ok
        bad += n_bad
        missing += n_miss
    print("TOTAL ok %d mismatch %d missing %d" % (ok, bad, missing))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2]))
