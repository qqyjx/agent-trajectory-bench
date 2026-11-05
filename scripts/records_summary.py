#!/usr/bin/env python3
"""Host facts and block times from the registered timing JSONL (standard library only).

usage: python3 scripts/records_summary.py [results/v1/timing_registered.jsonl]
Prints the platform and host name, the pinned cores, the NUMA memory totals read from the first block record,
the engine settings in force, and the time of the run (sum of `block_seconds` per scale, first start to last
record, in America/Los_Angeles). Every value comes from the JSONL; nothing is estimated.
"""
import collections
import datetime
import json
import sys
import zoneinfo

path = sys.argv[1] if len(sys.argv) > 1 else "results/v1/timing_registered.jsonl"
rows = [json.loads(l) for l in open(path)]
env = next(r for r in rows if r["record"] == "env")
blocks = [r for r in rows if r["record"] == "block"]
before = next(r for r in blocks if r["phase"] == "before")
numa = json.loads(before["numa_before"]) if isinstance(before["numa_before"], str) else before["numa_before"]
print("platform        ", env["platform"])
print("host name       ", env["host"])
print("python          ", env["python"])
print("pinned cores    ", env["cores"], "(%d)" % len(env["cores"]))
print("disk device     ", env["disk_device"])
for node in sorted(numa):
    n = numa[node]
    if "MemFree_kb" in n:
        print("NUMA %-5s memory %d kB total (MemFree %d + MemUsed %d at the first block)" % (
            node, n["MemFree_kb"] + n["MemUsed_kb"], n["MemFree_kb"], n["MemUsed_kb"]))
print("engine settings ", json.dumps(env["engine_settings_configured"], sort_keys=True))
secs = collections.defaultdict(float)
nb = collections.Counter()
for r in blocks:
    if r["phase"] == "after":
        secs[r["scale"]] += r["block_seconds"]
        nb[r["scale"]] += 1
la = zoneinfo.ZoneInfo("America/Los_Angeles")
ts = [r["ts"] for r in blocks]
stamp = lambda t: datetime.datetime.fromtimestamp(t, la).strftime("%Y-%m-%d %H:%M %Z")
print("block records   ", {k: nb[k] for k in sorted(nb)}, "(after-records; one block ran twice)")
for k in sorted(secs):
    print("block time %-5s %.2f h" % (k, secs[k] / 3600))
print("block time total %.2f h" % (sum(secs.values()) / 3600))
print("first block start", stamp(min(ts)))
print("last block record", stamp(max(ts)), "(span %.2f h)" % ((max(ts) - min(ts)) / 3600))
