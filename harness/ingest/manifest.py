"""SHA-256 of every downloaded data file.

usage: manifest.py RAW_DIR OUT_DIR
Writes OUT_DIR/<raw subdir>.sha256 (`hash  size  relative path`), skipping .git, .cache and image files
(the image files of the Git clones are Git LFS pointers, not data; no image is used).
"""
import hashlib
import os
import subprocess
import sys

SKIP_DIRS = {".git", ".cache"}
SKIP_EXT = {".png", ".jpg", ".jpeg"}


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 22), b""):
            h.update(chunk)
    return h.hexdigest()


def main(raw, out):
    os.makedirs(out, exist_ok=True)
    tops = []
    for name in sorted(os.listdir(raw)):
        p = os.path.join(raw, name)
        if name == "git":
            tops += [os.path.join(p, x) for x in sorted(os.listdir(p))]
        elif os.path.isdir(p):
            tops.append(p)
    for top in tops:
        lines, n, total = [], 0, 0
        for dp, dns, fns in os.walk(top):
            dns[:] = sorted(d for d in dns if d not in SKIP_DIRS)
            for fn in sorted(fns):
                if os.path.splitext(fn)[1].lower() in SKIP_EXT or fn.endswith(".part"):
                    continue
                fp = os.path.join(dp, fn)
                size = os.path.getsize(fp)
                lines.append("%s  %d  %s" % (sha256(fp), size, os.path.relpath(fp, top)))
                n += 1
                total += size
        head = ["# %s" % os.path.basename(top), "# files: %d  bytes: %d" % (n, total)]
        if os.path.isdir(os.path.join(top, ".git")):
            c = subprocess.run(["git", "-C", top, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
            head.append("# git HEAD: %s" % c)
        open(os.path.join(out, os.path.basename(top) + ".sha256"), "w").write("\n".join(head + lines) + "\n")
        print(os.path.basename(top), n, total, flush=True)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
