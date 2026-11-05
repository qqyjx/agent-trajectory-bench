#!/usr/bin/env python3
"""Compare the outputs of the rerun steps with the records of the registered run (standard library only).

usage:
  check_outputs.py stats UNIFIED_DIR            stats.json of every converted source against docs/infra/source_stats.json
  check_outputs.py manifest NEW.json REC.json   scale manifest against a record; the field source_dir is ignored
  check_outputs.py reference NEW.json REC.json  reference digests ("scale/query" -> digest) against a record
  check_outputs.py smoke SMOKE.json             every engine/layout/query result of a smoke run agrees with the reference
  check_outputs.py selftest                     runs the checks on small inputs; the cases marked FAIL must fail
Exit code 0 when everything matches, 1 otherwise. The first differences are printed.
"""
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATS_KEYS = ("runs", "steps", "tool_calls", "text_bytes", "tool_args_bytes", "json_bytes", "kinds", "roles")


def load(p):
    with open(p) as f:
        return json.load(f)


def diff(a, b, path="", out=None):
    out = [] if out is None else out
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a or k not in b:
                out.append("%s/%s: only in %s" % (path, k, "record" if k not in a else "new"))
            else:
                diff(a[k], b[k], "%s/%s" % (path, k), out)
    elif a != b:
        out.append("%s: new %r, record %r" % (path, a, b))
    return out


def report(problems, what):
    for p in problems[:10]:
        print("  DIFF", p)
    print("%s: %s" % (what, "MATCH" if not problems else "%d difference(s)" % len(problems)))
    return not problems


def check_stats(unified, rec_path=os.path.join(ROOT, "docs", "infra", "source_stats.json")):
    rec = load(rec_path)
    problems = []
    for s in sorted(rec):
        p = os.path.join(unified, s, "stats.json")
        if not os.path.exists(p):
            problems.append("%s: %s is missing" % (s, p))
            continue
        new = load(p)
        problems += diff({k: new.get(k) for k in STATS_KEYS}, {k: rec[s].get(k) for k in STATS_KEYS}, s)
        if new.get("parquet_bytes") != rec[s].get("parquet_bytes"):  # depends on the pyarrow build; information only
            print("  note: %s parquet_bytes new %s, record %s" % (s, new.get("parquet_bytes"), rec[s].get("parquet_bytes")))
    return report(problems, "source statistics")


def check_manifest(new, rec):
    a, b = load(new), load(rec)
    a.pop("source_dir", None)
    b.pop("source_dir", None)
    return report(diff(a, b), "scale manifest %s" % os.path.basename(rec))


def check_reference(new, rec):
    return report(diff(load(new), load(rec)), "reference digests %s" % os.path.basename(rec))


def check_smoke(path):
    d = load(path)
    bad, n = [], 0
    for key, e in sorted(d["engines"].items()):
        for q, r in sorted(e.get("queries", {}).items()):
            n += 1
            if r.get("agree") is not True:
                bad.append("%s %s: %s" % (key, q, r.get("error") or "result differs from the reference"))
        if "error" in e:
            bad.append("%s: %s" % (key, e["error"]))
    print("smoke: %d results checked" % n)
    return report(bad, "smoke")


def selftest():
    ok = True
    with tempfile.TemporaryDirectory() as t:
        a = os.path.join(t, "a.json")
        b = os.path.join(t, "b.json")
        json.dump({"runs": 1, "source_dir": "/x", "files": {"f": 1}}, open(a, "w"))
        json.dump({"runs": 1, "source_dir": "/y", "files": {"f": 1}}, open(b, "w"))
        r1 = check_manifest(a, b)
        print("  selftest equal manifests (source_dir differs): %s" % ("PASS" if r1 else "WRONG"))
        json.dump({"runs": 1, "source_dir": "/y", "files": {"f": 2}}, open(b, "w"))
        r2 = check_manifest(a, b)
        print("  selftest changed file entry: %s" % ("FAILS as it must" if not r2 else "PASSES (wrong)"))
        s = os.path.join(t, "smoke.json")
        json.dump({"engines": {"duckdb/L1": {"queries": {"Q01": {"agree": True}}}}}, open(s, "w"))
        r3 = check_smoke(s)
        json.dump({"engines": {"duckdb/L1": {"queries": {"Q01": {"agree": False}}}}}, open(s, "w"))
        r4 = check_smoke(s)
        print("  selftest disagreeing smoke result: %s" % ("FAILS as it must" if not r4 else "PASSES (wrong)"))
        ok = r1 and not r2 and r3 and not r4
    print("selftest:", "OK" if ok else "BROKEN")
    return ok


if __name__ == "__main__":
    cmd, args = (sys.argv[1], sys.argv[2:]) if len(sys.argv) > 1 else ("", [])
    fn = {"stats": check_stats, "manifest": check_manifest, "reference": check_reference, "smoke": check_smoke,
          "selftest": lambda: selftest()}.get(cmd)
    if fn is None:
        sys.exit(__doc__)
    sys.exit(0 if fn(*args) else 1)
