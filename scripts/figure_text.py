#!/usr/bin/env python3
"""Text of the five figure PDFs: every word on the page, sorted. It does not depend on the TeX Live release.

usage:
  figure_text.py --write    write expected/figure_text.txt from paper/figures/*.pdf (done once, from the shipped PDFs)
  figure_text.py --check    compare paper/figures/*.pdf with expected/figure_text.txt (exit 1 on a difference)
Needs PyMuPDF (requirements-figures.lock).
"""
import collections
import os
import sys

import pymupdf

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXPECTED = os.path.join(ROOT, "expected", "figure_text.txt")
FIGURES = ("fig_fts", "fig_nested", "fig_overview", "fig_scaling", "fig_speedup")


def words(name):
    with pymupdf.open(os.path.join(ROOT, "paper", "figures", name + ".pdf")) as doc:
        return sorted(w[4] for page in doc for w in page.get_text("words"))


def main():
    if sys.argv[1:] == ["--write"]:
        with open(EXPECTED, "w", encoding="utf-8") as f:
            for name in FIGURES:
                f.write("%s\t%s\n" % (name, " ".join(words(name))))
        return 0
    if sys.argv[1:] != ["--check"]:
        sys.exit(__doc__)
    with open(EXPECTED, encoding="utf-8") as f:
        expected = dict(line.rstrip("\n").split("\t") for line in f)
    bad = 0
    for name in FIGURES:
        want, got = collections.Counter(expected[name].split(" ")), collections.Counter(words(name))
        missing, extra = sorted((want - got).elements()), sorted((got - want).elements())
        if missing or extra:
            bad += 1
            print("%s.pdf: FAILED  missing %s, unexpected %s" % (name, missing[:10], extra[:10]))
        else:
            print("%s.pdf: %d words, all as expected" % (name, sum(got.values())))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
