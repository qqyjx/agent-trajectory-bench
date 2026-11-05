#!/usr/bin/env python3
"""Fetch the raw trajectory sources and check every file against docs/infra/source_manifests/*.sha256.

usage: fetch_sources.py RAW_DIR MANIFEST_DIR [--only NAME ...] [--threads 16] [--hf-host https://huggingface.co]
Standard library only. Files that exist with the manifest size and hash are skipped (resumable).
Large files use the ranged downloader of scripts/ranged_fetch.py. A hash mismatch leaves no file in place.
Sources: HuggingFace datasets (pinned to the manifest's git HEAD when recorded, else `main`), the GitHub raw
host for sierra/tau-bench and the SWE-bench results files, the public S3 bucket for the SWE-bench trajectories.
Many-file datasets (gelato, webarena) are cloned with git (LFS pointers only) and then checked per file;
missing or wrong files fall back to single downloads. sql_traces is not fetched: the repository ships it in data/sql_traces/ (download/fetch_sql_react.sh copies and checks it).
"""
import argparse
import hashlib
import os
import subprocess
import sys
import threading
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ranged_fetch  # noqa: E402

HF = {
    "AgentSuite__tau-bench-trajectories": "AgentSuite/tau-bench-trajectories",
    "SWE-Gym__OpenHands-Sampled-Trajectories": "SWE-Gym/OpenHands-Sampled-Trajectories",
    "nebius__SWE-agent-trajectories": "nebius/SWE-agent-trajectories",
    "nebius__SWE-rebench-openhands-trajectories": "nebius/SWE-rebench-openhands-trajectories",
    "gelato-osworld-agent-trajectories": "mlfoundations/gelato-osworld-agent-trajectories",
    "webarena-infinity-trajectories": "webarena-x/webarena-infinity-trajectories",
}
GIT_DIRS = {"gelato-osworld-agent-trajectories", "webarena-infinity-trajectories"}  # stored under RAW/git/
S3 = "https://swe-bench-submissions.s3.amazonaws.com/"
GH = "https://raw.githubusercontent.com/"
BIG = 32 << 20


def read_manifest(path):
    head, rows = {}, []
    for line in open(path):
        if line.startswith("# git HEAD:"):
            head["rev"] = line.split(":", 1)[1].strip()
        if line.startswith("#") or not line.strip():
            continue
        h, size, rel = line.rstrip("\n").split("  ", 2)
        rows.append((h, int(size), rel))
    return head, rows


def url_for(name, rel, head, hf_host):
    if name in HF:
        return "%s/datasets/%s/resolve/%s/%s" % (hf_host, HF[name], head.get("rev", "main"), rel)
    if name == "sierra__tau-bench":
        return GH + "sierra-research/tau-bench/main/" + rel
    if name == "swebench_s3":
        parts = rel.split("/")
        if parts[0] == "verified":
            return S3 + rel
        sub, fn = parts[1], parts[2]
        tail = "metadata.yaml" if fn == "metadata.yaml" else "results/results.json"
        return GH + "SWE-bench/experiments/main/evaluation/verified/%s/%s" % (sub, tail)
    raise KeyError(name)


def dest_for(raw, name, rel):
    base = os.path.join(raw, "git", name) if name in GIT_DIRS else os.path.join(raw, name)
    return os.path.join(base, rel)


def git_clone(name, head, raw, hf_host):
    """Clone a many-file dataset in one pack (LFS pointers only), then check out the pinned revision."""
    d = os.path.join(raw, "git", name)
    if os.path.isdir(d) and os.listdir(d):  # present (clone, or files copied in): the per-file check decides
        return
    os.makedirs(os.path.dirname(d), exist_ok=True)
    env = dict(os.environ, GIT_LFS_SKIP_SMUDGE="1")
    url = "%s/datasets/%s" % (hf_host, HF[name])
    subprocess.run(["git", "clone", "-q", url, d], check=True, env=env)
    if head.get("rev"):
        subprocess.run(["git", "-C", d, "checkout", "-q", head["rev"]], check=True, env=env)


def sha_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 22), b""):
            h.update(b)
    return h.hexdigest()


def get_small(url, tries=8):
    for a in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "curl/7.88.1"}), timeout=60) as r:
                return r.read()
        except Exception:
            time.sleep(min(60, 2 ** a))
    raise RuntimeError("download failed: " + url)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("raw")
    ap.add_argument("manifests")
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--threads", type=int, default=16)
    ap.add_argument("--hf-host", default="https://huggingface.co")
    a = ap.parse_args()
    names = [f[:-7] for f in sorted(os.listdir(a.manifests)) if f.endswith(".sha256")]
    names = [n for n in names if n in HF or n in ("sierra__tau-bench", "swebench_s3")]
    if a.only:
        names = [n for n in names if n in a.only]
    lock = threading.Lock()
    stats = {"ok": 0, "skip": 0, "bad": 0}
    bad = []
    for name in names:
        head, rows = read_manifest(os.path.join(a.manifests, name + ".sha256"))
        if name in GIT_DIRS:
            git_clone(name, head, a.raw, a.hf_host)
        todo = []
        for h, size, rel in rows:
            if os.path.splitext(rel)[1].lower() in (".png", ".jpg", ".jpeg"):
                continue
            d = dest_for(a.raw, name, rel)
            if os.path.exists(d) and os.path.getsize(d) == size and sha_file(d) == h:
                stats["skip"] += 1
                continue
            todo.append((h, size, rel, d))
        small = [t for t in todo if t[1] < BIG]
        big = [t for t in todo if t[1] >= BIG]
        print(time.strftime("%H:%M:%S"), name, "todo small", len(small), "big", len(big), flush=True)
        it = iter(small)

        def worker():
            while True:
                with lock:
                    t = next(it, None)
                if t is None:
                    return
                h, size, rel, d = t
                url = url_for(name, rel, head, a.hf_host)
                try:
                    data = get_small(url)
                except Exception as ex:
                    with lock:
                        stats["bad"] += 1
                        bad.append((name, rel, str(ex)))
                    continue
                if hashlib.sha256(data).hexdigest() != h or len(data) != size:
                    with lock:
                        stats["bad"] += 1
                        bad.append((name, rel, "HASH MISMATCH"))
                    continue
                os.makedirs(os.path.dirname(d), exist_ok=True)
                tmp = d + ".part"
                with open(tmp, "wb") as f:
                    f.write(data)
                os.replace(tmp, d)
                with lock:
                    stats["ok"] += 1
                    if stats["ok"] % 500 == 0:
                        print(time.strftime("%H:%M:%S"), "files ok", stats["ok"], flush=True)

        ts = [threading.Thread(target=worker) for _ in range(a.threads)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        for h, size, rel, d in big:
            job = {"url": url_for(name, rel, head, a.hf_host), "dest": d, "size": size, "sha256": h}
            t0 = time.time()
            res = ranged_fetch.run_job(job, a.threads, 4 << 20, 50e9)
            print(time.strftime("%H:%M:%S"), rel, size, res, "%.0fs" % (time.time() - t0), flush=True)
            if res in ("ok", "present"):
                stats["ok"] += 1
            else:
                stats["bad"] += 1
                bad.append((name, rel, res))
    print("SUMMARY", stats, flush=True)
    for b in bad[:50]:
        print("BAD", *b, flush=True)
    return 1 if stats["bad"] else 0


if __name__ == "__main__":
    sys.exit(main())
