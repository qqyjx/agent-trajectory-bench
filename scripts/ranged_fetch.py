#!/usr/bin/env python3
"""Parallel, resumable range downloader with SHA-256 / SHA-512 check (standard library only).

usage: ranged_fetch.py JOBS.json [--threads 8] [--chunk-mb 4]
JOBS.json: [{"url": ..., "dest": ..., "size": N, "sha256": ... | "sha512": ...}, ...]
Writes dest.part, renames to dest after the hash matches. The free space of the destination
filesystem is checked before each chunk (stop below --min-free-gb).
"""
import argparse
import hashlib
import json
import os
import shutil
import sys
import threading
import time
import urllib.request


def fetch_range(url, start, end, tries=8):
    for a in range(tries):
        try:
            req = urllib.request.Request(url, headers={"Range": "bytes=%d-%d" % (start, end), "User-Agent": "curl/7.88.1"})
            with urllib.request.urlopen(req, timeout=60) as r:
                data = r.read()
            if len(data) == end - start + 1:
                return data
        except Exception:
            pass
        time.sleep(min(60, 2 ** a))
    raise RuntimeError("range %d-%d of %s failed" % (start, end, url))


def run_job(job, threads, chunk, min_free):
    dest, size = job["dest"], job["size"]
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    if os.path.exists(dest) and os.path.getsize(dest) == size:
        return "present"
    part = dest + ".part"
    done_path = part + ".done"
    done = set(json.load(open(done_path))) if os.path.exists(done_path) else set()
    if not os.path.exists(part):
        with open(part, "wb") as f:
            f.truncate(size)
        done = set()
    chunks = [i for i in range((size + chunk - 1) // chunk) if i not in done]
    lock = threading.Lock()
    it = iter(chunks)
    err = []

    def worker():
        with open(part, "r+b") as f:
            while True:
                with lock:
                    i = next(it, None)
                if i is None or err:
                    return
                if shutil.disk_usage(os.path.dirname(dest)).free < min_free:
                    err.append("disk below guard")
                    return
                s, e = i * chunk, min(size, (i + 1) * chunk) - 1
                try:
                    data = fetch_range(job["url"], s, e)
                except Exception as ex:
                    err.append(str(ex))
                    return
                f.seek(s)
                f.write(data)
                with lock:
                    done.add(i)
                    if len(done) % 8 == 0:
                        json.dump(sorted(done), open(done_path, "w"))

    ts = [threading.Thread(target=worker) for _ in range(threads)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    json.dump(sorted(done), open(done_path, "w"))
    if err:
        return "FAILED: " + err[0]
    algo = "sha256" if "sha256" in job else "sha512"
    h = hashlib.new(algo)
    with open(part, "rb") as f:
        for b in iter(lambda: f.read(1 << 22), b""):
            h.update(b)
    if h.hexdigest() != job[algo]:
        return "HASH MISMATCH"
    os.replace(part, dest)
    os.remove(done_path)
    return "ok"


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("jobs")
    ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--chunk-mb", type=int, default=4)
    ap.add_argument("--min-free-gb", type=float, default=20)
    a = ap.parse_args()
    jobs = json.load(open(a.jobs))
    for j in jobs:
        t = time.time()
        res = run_job(j, a.threads, a.chunk_mb << 20, a.min_free_gb * 1e9)
        print(time.strftime("%H:%M:%S"), os.path.basename(j["dest"]), j["size"], res, "%.0fs" % (time.time() - t), flush=True)
        if res.startswith(("FAILED", "HASH")):
            sys.exit(1)
    print("ALLDONE", flush=True)
