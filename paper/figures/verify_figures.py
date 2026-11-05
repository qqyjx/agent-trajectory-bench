#!/usr/bin/env python3
"""Checks for the five figures that gen_figures.py writes (F1, F4 to F7 of docs/PAPER_FIGURES.md).

  python3 paper/figures/verify_figures.py [--rebuild] [--selftest]

Checks per PDF:
  one page; page size equal to its placeholder (width \\columnwidth = 252 pt or \\textwidth = 516 pt, height of
  docs/PAPER_FIGURES.md); no creation or modification date; no raster image; every font Type 1 and embedded;
  every glyph at least 6.95 bp (7 TeX pt = 6.97 bp; ticks, axis labels and legends are 8 pt); no two glyphs of
  different text lines overlap (glyph boxes cut to their middle half in height; underscores and the parts of a
  ligature are skipped); every glyph and path inside the page; and the paper includes the PDF at the placeholder
  width, in the figure environment that carries the placeholder's label.
--rebuild runs gen_figures.py twice; the sha256 of all five PDFs must be equal before, after run 1 and after run 2.
--selftest writes a PDF with a 6 pt Type 3 glyph, two overlapping labels and a raster image at a wrong width; it
  passes only if the size, glyph, overlap, font and image checks fail on it.
Needs PyMuPDF (written against 1.27.2.2).
"""
import argparse
import glob
import hashlib
import os
import re
import subprocess
import sys
import tempfile

import fitz  # PyMuPDF

HERE = os.path.dirname(os.path.abspath(__file__))
PAPER = os.path.dirname(HERE)
BP = 72 / 72.27  # bp per TeX pt
# file, label, width macro, width in TeX pt, height in cm (docs/PAPER_FIGURES.md)
FIGS = (("fig_overview.pdf", "fig:overview", "textwidth", 516, 4.6),
        ("fig_speedup.pdf", "fig:speedup", "columnwidth", 252, 4.6),
        ("fig_scaling.pdf", "fig:scaling", "columnwidth", 252, 4.8),
        ("fig_nested.pdf", "fig:nested", "columnwidth", 252, 4.8),
        ("fig_fts.pdf", "fig:fts", "columnwidth", 252, 4.4))
GLYPH_MIN = 6.95  # bp
TOL = 0.05  # bp


def sha256(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def glyphs(page):
    out = []
    for block in page.get_text("rawdict")["blocks"]:
        for line in block.get("lines", []):
            for span in line["spans"]:
                for ch in span["chars"]:
                    if ch["c"].strip():
                        out.append((ch["c"], span["size"], span["font"], fitz.Rect(ch["bbox"])))
    return out


def overlaps(page, core=0.5):
    """Pairs of glyphs that overlap: glyphs of different lines, or more than 1.2 bp apart in one line."""
    flags = fitz.TEXTFLAGS_RAWDICT | fitz.TEXT_ACCURATE_BBOXES
    boxes = []
    for bi, block in enumerate(page.get_text("rawdict", flags=flags)["blocks"]):
        for li, line in enumerate(block.get("lines", [])):
            for span in line["spans"]:
                for ch in span["chars"]:
                    if ch["c"].strip() and ch["c"] != "_":
                        r = fitz.Rect(ch["bbox"])
                        dy = r.height * (1 - core) / 2
                        boxes.append(((bi, li), ch["c"], fitz.Rect(r.x0, r.y0 + dy, r.x1, r.y1 - dy)))
    hits = []
    for i, (ka, ca, ra) in enumerate(boxes):
        for kb, cb, rb in boxes[i + 1:]:
            if ka == kb and ra == rb:
                continue  # the parts of a ligature (fi, fl) share one box
            ix, iy = min(ra.x1, rb.x1) - max(ra.x0, rb.x0), min(ra.y1, rb.y1) - max(ra.y0, rb.y0)
            if iy > 0.3 and ix > (1.2 if ka == kb else 0.3):
                hits.append((ca, cb, tuple(round(v, 1) for v in ra)))
    return len(boxes), hits


def visible_paths(page):
    """Rectangles of the drawn paths (stroke width included), each cut to the clip regions that enclose it.
    Hatch patterns are tiles larger than their bar; only the part inside the bar's clip is drawn."""
    out, stack = [], []  # stack of (level, clip rectangle)
    for d in page.get_drawings(extended=True):
        lvl = d.get("level", 0)
        while stack and stack[-1][0] >= lvl:
            stack.pop()
        clip = stack[-1][1] if stack else None
        if d["type"] in ("clip", "group"):
            sc = d.get("scissor") if d["type"] == "clip" else None
            if sc is not None and clip is not None:
                sc = fitz.Rect(sc) & clip
            stack.append((lvl, sc if sc is not None else clip))
            continue
        lw = (d.get("width") or 0.0) / 2 if "s" in (d.get("type") or "") else 0.0
        r = d["rect"] + (-lw, -lw, lw, lw)
        if clip is not None:
            r = r & clip
        if not r.is_empty:
            out.append(r)
    return out


def check(path, width_pt, height_cm):
    """List of (name, ok, detail)."""
    res = []
    doc = fitz.open(path)
    res.append(("one page", doc.page_count == 1, "%d page(s)" % doc.page_count))
    page = doc[0]
    w, h = page.rect.width, page.rect.height
    W, H = width_pt * BP, height_cm / 2.54 * 72
    res.append(("size %g pt x %g cm" % (width_pt, height_cm), abs(w - W) < TOL and abs(h - H) < TOL,
                "%.2f x %.2f bp (want %.2f x %.2f)" % (w, h, W, H)))
    meta = doc.metadata or {}
    res.append(("no creation date", not meta.get("creationDate") and not meta.get("modDate"),
                "creationDate=%r modDate=%r" % (meta.get("creationDate"), meta.get("modDate"))))
    gl = glyphs(page)
    sizes = sorted({round(s, 2) for _, s, _, _ in gl})
    bad = sorted({(c, round(s, 2), f) for c, s, f, _ in gl if s < GLYPH_MIN})
    res.append(("glyphs >= %.2f bp" % GLYPH_MIN, bool(gl) and not bad,
                "%d glyphs; min %.2f bp; sizes %s" % (len(gl), min(s for _, s, _, _ in gl) if gl else 0, sizes)
                + ("; failing: %s" % bad[:6] if bad else "")))
    n, hits = overlaps(page)
    res.append(("no overlapping text", n > 0 and not hits, "%d glyphs checked; %d overlaps %s" % (n, len(hits), hits[:4])))
    n_img = len(page.get_images(full=True)) + sum(1 for b in page.get_text("dict")["blocks"] if b.get("type") == 1)
    res.append(("no raster image", n_img == 0, "%d image(s)" % n_img))
    fonts = page.get_fonts(full=True)
    badf = [(f[3], f[2], f[1]) for f in fonts if f[2] != "Type1" or f[1] not in ("pfa", "pfb")]
    res.append(("fonts Type 1, embedded", bool(fonts) and not badf,
                "%d font(s): %s" % (len(fonts), sorted({f[3].split("+")[-1] for f in fonts}))
                + ("; bad: %s" % badf if badf else "")))
    pr = page.rect + (-TOL, -TOL, TOL, TOL)
    outside = [c for c, _, _, r in gl if not pr.contains(r)]
    outside += ["path %s" % (tuple(round(v, 1) for v in r),) for r in visible_paths(page) if not pr.contains(r)]
    res.append(("everything inside page", not outside, "%d outside: %s" % (len(outside), outside[:5])))
    return res


def check_paper(name, label, macro):
    """The paper includes figures/<name> at \\<macro> width in the figure environment that carries <label>."""
    if not os.path.isdir(os.path.join(PAPER, "sections")):  # the package ships no paper sources
        return True, "skipped: paper sources are not part of the package"
    for p in sorted(glob.glob(os.path.join(PAPER, "sections", "*.tex"))):
        text = open(p).read()
        for env in re.findall(r"\\begin\{figure\*?\}.*?\\end\{figure\*?\}", text, re.S):
            if "\\label{%s}" % label in env:
                inc = re.findall(r"\\includegraphics\[width=\\(\w+)\]\{figures/([\w.]+)\}", env)
                ok = inc == [(macro, name)] and "\\figph" not in env
                return ok, "%s: %s" % (os.path.basename(p), inc or "no \\includegraphics")
    return False, "label %s not found" % label


def report(name, label, macro, width_pt, height_cm):
    path = os.path.join(HERE, name)
    print("%s  sha256 %s" % (name, sha256(path)))
    ok = True
    for what, good, detail in check(path, width_pt, height_cm) + [("in paper at \\%s" % macro,)
                                                                   + check_paper(name, label, macro)]:
        ok &= good
        print("  [%s] %s: %s" % ("PASS" if good else "FAIL", what, detail))
    return ok


def rebuild():
    paths = [os.path.join(HERE, f[0]) for f in FIGS]
    runs = [[sha256(p) for p in paths]]
    for _ in range(2):
        subprocess.run([sys.executable, os.path.join(HERE, "gen_figures.py")], check=True, stdout=subprocess.DEVNULL)
        runs.append([sha256(p) for p in paths])
    for f, a, b, c in zip(FIGS, *runs):
        print("  %s %s: %s %s %s" % ("PASS" if a == b == c else "FAIL", f[0], a[:16], b[:16], c[:16]))
    return all(r == runs[0] for r in runs)


def selftest():
    """A PDF with a 6 pt DejaVu glyph (Type 3), a raster image and a wrong width must fail those four checks."""
    import matplotlib
    matplotlib.use("pdf")
    import matplotlib.lines
    import matplotlib.pyplot as plt
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "bad.pdf")
        plt.rcParams.update({"text.usetex": False, "pdf.fonttype": 3})
        fig = plt.figure(figsize=(3.45, 4.6 / 2.54))
        fig.text(0.1, 0.5, "six point text", fontsize=6)
        fig.text(0.1, 0.8, "overlapping label", fontsize=8)
        fig.text(0.12, 0.81, "second label", fontsize=8)
        fig.text(0.9, 0.3, "off the page", fontsize=8)
        fig.add_artist(matplotlib.lines.Line2D([0.8, 1.3], [0.1, 0.1], lw=1))
        ax = fig.add_axes([0.6, 0.2, 0.3, 0.6])
        ax.imshow([[0, 1], [1, 0]])
        fig.savefig(p, metadata={"CreationDate": None})
        plt.close(fig)
        res = check(p, 252, 4.6)
    must_fail = [(name, good) for name, good, _ in res
                 if name.startswith(("size", "glyphs", "no overlapping", "no raster", "fonts", "everything"))]
    assert len(must_fail) == 6
    for name, good in must_fail:
        print("  selftest: %s %s" % (name, "FAILS as it must" if not good else "PASSES (wrong)"))
    return not any(good for _, good in must_fail)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rebuild", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    ok = all([report(*f) for f in FIGS])
    if a.rebuild:
        print("rebuild (sha256 before, after run 1, after run 2):")
        ok &= rebuild()
    if a.selftest:
        ok &= selftest()
    print("ALL PASS" if ok else "SOME CHECK FAILED")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
