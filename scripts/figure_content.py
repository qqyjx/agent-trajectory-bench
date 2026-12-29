#!/usr/bin/env python3
"""What the five figure PDFs show: every drawn shape (bars, lines, markers, clips) and every word, with positions.

usage:
  figure_content.py --write    write expected/figure_content.txt from paper/figures/*.pdf (done once, from the shipped PDFs)
  figure_content.py --check    compare paper/figures/*.pdf with expected/figure_content.txt (exit 1 on a difference)
A shape matches if its kind, colours and dashes are equal and its line width and every coordinate are within TOL. A word
matches if its text is equal and its box is within TOL. The colour of a word is not compared, and the expected positions
are rounded to 0.01. The tolerance is needed because PyMuPDF versions report slightly
different line widths. The bytes of a PDF can differ while its content is the same, for example when another version of a
font is embedded.
Needs PyMuPDF (requirements-figures.lock).
"""
import os
import re
import sys

import pymupdf

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXPECTED = os.path.join(ROOT, "expected", "figure_content.txt")
FIGURES = ("fig_fts", "fig_nested", "fig_overview", "fig_scaling", "fig_speedup")
TOL = 0.05  # bp
WIDTH = re.compile(r" width=([0-9.]+)")


def flat(v):
    """The numbers of a point, rectangle or quad, in order."""
    return [float(v)] if isinstance(v, (int, float)) else [x for w in v for x in flat(w)]


def style(d):
    rgb = lambda c: "none" if c is None else ",".join("%.3f" % x for x in c)  # noqa: E731
    width = "none" if d.get("width") is None else "%.3f" % d["width"]
    return "%s fill=%s stroke=%s width=%s dashes=%s ops=%s" % (
        d["type"], rgb(d.get("fill")), rgb(d.get("color")), width, (d.get("dashes") or "none").replace(" ", ","),
        "".join({"l": "l", "c": "c", "re": "r", "qu": "q"}[i[0]] for i in d.get("items", [])))


def content(name):
    """Lists of (style, coordinates) of the shapes and (word, box) of the words, in the order of the page."""
    shapes, words = [], []
    with pymupdf.open(os.path.join(ROOT, "paper", "figures", name + ".pdf")) as doc:
        for page in doc:
            for d in page.get_drawings(extended=True):
                box = d.get("scissor") if d["type"] == "clip" else d.get("rect")
                pts = [x for i in d.get("items", []) for v in i[1:] for x in flat(v)]
                shapes.append((style(d), pts + (flat(box) if box is not None else [])))
            words += [(w[4], [float(x) for x in w[:4]]) for w in page.get_text("words")]
    return {"shape": shapes, "word": words}


def same(a, b):
    """Equal styles or words; the line widths of two styles may differ by TOL."""
    w, x = WIDTH.search(a), WIDTH.search(b)
    if a == b or not (w and x):
        return a == b
    return WIDTH.sub("", a) == WIDTH.sub("", b) and abs(float(w.group(1)) - float(x.group(1))) <= TOL


def differences(want, got):
    out = [] if len(want) == len(got) else ["%d instead of %d" % (len(got), len(want))]
    for i, ((a, p), (b, q)) in enumerate(zip(want, got)):
        if not same(a, b):
            out.append("no. %d is %r instead of %r" % (i, b, a))
        elif len(p) != len(q) or any(abs(x - y) > TOL for x, y in zip(p, q)):
            out.append("no. %d (%s) is at %s instead of %s" % (i, a, [round(x, 2) for x in q[-4:]], p[-4:]))
    return out


def main():
    if sys.argv[1:] == ["--write"]:
        with open(EXPECTED, "w", encoding="utf-8") as f:
            for name in FIGURES:
                for kind, rows in content(name).items():
                    for a, p in rows:
                        f.write("%s\t%s\t%s\t%s\n" % (name, kind, a, " ".join("%.2f" % x for x in p)))
        return 0
    if sys.argv[1:] != ["--check"]:
        sys.exit(__doc__)
    expected = {name: {"shape": [], "word": []} for name in FIGURES}
    with open(EXPECTED, encoding="utf-8") as f:
        for line in f:
            name, kind, a, p = line.rstrip("\n").split("\t")
            expected[name][kind].append((a, [float(x) for x in p.split(" ")] if p else []))
    bad = 0
    for name in FIGURES:
        got = content(name)
        diff = {kind: differences(expected[name][kind], got[kind]) for kind in got}
        if any(diff.values()):
            bad += 1
            print("%s.pdf: FAILED" % name)
            for kind, d in diff.items():
                for x in d[:5]:
                    print("  %s: %s" % (kind, x))
                if len(d) > 5:
                    print("  %s: %d more" % (kind, len(d) - 5))
        else:
            print("%s.pdf: %d shapes and %d words, all as expected" % (name, len(got["shape"]), len(got["word"])))
    if bad:
        print("PyMuPDF %s; the expected content was written with 1.27.2.2" % pymupdf.__version__)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
