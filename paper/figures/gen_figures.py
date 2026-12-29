#!/usr/bin/env python3
"""Writes the five figures of the paper (docs/PAPER_FIGURES.md: F1, F4-F7) as vector PDFs next to this script.

  python3 paper/figures/gen_figures.py              (from any directory)
  python3 paper/figures/gen_figures.py --manifest   (also prints every number drawn and its source)

Outputs, labels and data sources (all inputs are read only):
  fig_overview.pdf  F1 fig:overview  TikZ source fig_overview.tex, built here with pdflatex. Every count in it is a macro
                                     of paper/macros.tex or of fig_overview_data.tex, which this script writes from
                                     harness/ingest/sources.py (SOURCES), harness/queries/defs.py (QUERIES, CLASSES),
                                     the caption of tab:queries, results/v1/agg.json and the scale manifests.
  fig_speedup.pdf   F4 fig:speedup   results/v1/predictions.json predictions.P1.units and predictions.P7.units
  fig_scaling.pdf   F5 fig:scaling   results/v1/agg.json (duckdb and clickhouse, L2, base blocks, four scales);
                                     steps per scale from results/3090/manifest_{s001,s010,s100,x4}.json
  fig_nested.pdf    F6 fig:nested    results/v1/agg.json (s100, base blocks): median_ms(L1) / median_ms(L2), status ok
  fig_fts.pdf       F7 fig:fts       results/v1/predictions.json predictions.P5.units
Checks: every value drawn is compared with a second source (agg.json against predictions.json, both against the macros
of paper/macros.tex), and the unit counts of docs/PAPER_FIGURES.md are asserted. All checks run before the first PDF
is written. Engine colours are defined once here (ENGINES) and passed to the TikZ figure through fig_overview_data.tex.
LaTeX sets all text (text.usetex): Times (ptm), Courier (pcr) for query and scale names as in the paper, Type 1 fonts.
Each figure is drawn at the width of its placeholder (\\columnwidth = 252 pt, \\textwidth = 516 pt) and the height of
docs/PAPER_FIGURES.md, so \\includegraphics[width=...] does not scale it. The output is byte-reproducible.
Ran with Python 3.10.12, matplotlib 3.10.1, numpy 2.2.6, pdfTeX 3.141592653-2.6-1.40.22 (TeX Live 2022/Debian).
"""
import ast
import collections
import hashlib
import json
import math
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile

os.environ["SOURCE_DATE_EPOCH"] = "0"
import matplotlib  # noqa: E402

matplotlib.use("pdf")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib import transforms  # noqa: E402
from matplotlib.colors import to_rgb  # noqa: E402
from matplotlib.legend_handler import HandlerTuple  # noqa: E402
from matplotlib.lines import Line2D  # noqa: E402
from matplotlib.patches import Patch  # noqa: E402
from matplotlib.text import Text  # noqa: E402
from matplotlib.ticker import NullLocator  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
PAPER = os.path.dirname(HERE)
ROOT = os.path.dirname(PAPER)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.dont_write_bytecode = True  # no __pycache__ in scripts/
import gen_macros as gm  # noqa: E402  (rounding of the paper macros: word, fmt_ratio)
import macros_extra as mx  # noqa: E402  (ROW, RUN_ONLY and fmt_int as the macros use them)

V1 = os.path.join(ROOT, "results", "v1")
SCALES = ("s001", "s010", "s100", "x4")
# One colour per engine in every figure (blue family: column stores; red and orange: row stores; purple: script).
# Validated with the dataviz skill's validate_palette.py (--pairs all): worst CVD dE 11.6, worst normal-vision dE 16.5.
ENGINES = (
    ("duckdb", "DuckDB", "#12477D"),
    ("clickhouse", "ClickHouse", "#4A9BD5"),
    ("parquet", "Parquet", "#A6D1EE"),
    ("postgres", "PostgreSQL", "#C0392B"),
    ("sqlite", "SQLite", "#E8963A"),
    ("jsonl_zstd", "JSONL", "#7E5FA3"),
)
ECOL = {e: c for e, _, c in ENGINES}
ENAME = {e: n for e, n, _ in ENGINES}
INK, MUTED, FAINT = "#000000", "#6F6F6F", "#BDBDBD"  # text and reference lines; no engine uses a grey
TEX_PT = 1 / 72.27  # inch
COL_W = 252 * TEX_PT  # IEEEtran conference \columnwidth; F1 (TikZ) is 516 pt = \textwidth


def cm(x):
    return x / 2.54


MIN_PT = 6.95  # smallest text size in matplotlib points (7 TeX pt = 6.97 bp); ticks, labels and legends use 8 pt

matplotlib.rcdefaults()  # a matplotlibrc of the user must not change the figures (figure.dpi moves the legend of F4)
plt.rcParams.update({
    "text.usetex": True,
    "font.family": "serif",
    "font.serif": ["serif"], "font.sans-serif": ["sans-serif"], "font.monospace": ["courier"], "font.cursive": ["cursive"],
    "text.latex.preamble": r"\usepackage[T1]{fontenc}\renewcommand{\rmdefault}{ptm}\renewcommand{\ttdefault}{pcr}"
                           r"\usepackage{amsmath}",
    "font.size": 8, "axes.titlesize": 8, "axes.labelsize": 8, "xtick.labelsize": 8, "ytick.labelsize": 8,
    "legend.fontsize": 8, "axes.linewidth": 0.6, "axes.titlepad": 3, "axes.labelpad": 2,
    "xtick.major.width": 0.6, "ytick.major.width": 0.6, "xtick.major.size": 2.5, "ytick.major.size": 2.5,
    "xtick.major.pad": 2, "ytick.major.pad": 2, "xtick.minor.size": 0, "ytick.minor.size": 0,
    "lines.linewidth": 0.8, "hatch.linewidth": 0.5, "hatch.color": "black", "legend.frameon": False,
    "legend.handlelength": 1.4, "legend.handletextpad": 0.4, "legend.columnspacing": 1.0, "legend.borderaxespad": 0.2,
    "svg.hashsalt": "gen_figures", "pdf.compression": 6,
})

MAN = []  # (figure, element, value, source) for --manifest


def man(fig, element, value, source):
    MAN.append((fig, element, value, source))


def tt(s):
    return r"\texttt{%s}" % s


# ----------------------------------------------------------------------------------------------- inputs
def sha256_file(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def load_json(*p):
    with open(os.path.join(*p)) as f:
        return json.load(f)


def macros(path):
    with open(path) as f:
        return dict(re.findall(r"\\newcommand\{\\(\w+)\}\{([^}]*)\}", f.read()))


def query_defs(path):
    """QUERIES (query id, class) and CLASSES of harness/queries/defs.py, read with ast (the module imports duckdb)."""
    with open(path) as f:
        tree = ast.parse(f.read())
    out = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name == "CLASSES":
                out["classes"] = ast.literal_eval(node.value)
            elif name == "QUERIES":
                out["queries"] = [(e.elts[0].value, e.elts[1].value) for e in node.value.elts]
    return out


def load():
    agg_path = os.path.join(V1, "agg.json")
    D = {
        "agg": load_json(agg_path),
        "pred": load_json(V1, "predictions.json"),
        "man": {s: load_json(ROOT, "results", "3090", "manifest_%s.json" % s) for s in SCALES},
        "mac": macros(os.path.join(PAPER, "macros.tex")),
        "src": load_json(ROOT, "docs", "infra", "source_stats.json"),
        "qdefs": query_defs(os.path.join(ROOT, "harness", "queries", "defs.py")),
    }
    # The readout was computed from this agg.json, and macros.tex records the same file.
    sha = sha256_file(agg_path)
    assert D["pred"]["agg_sha256"] == sha, "predictions.json was not computed from this agg.json"
    assert "agg.json sha256 " + sha in open(os.path.join(PAPER, "macros.tex")).read(), "macros.tex: other agg.json"
    D["cell"] = {(r["engine"], r["layout"], r["variant"], r["scale"], r["query"]): r for r in D["agg"]}
    assert len(D["cell"]) == len(D["agg"]), "duplicate cells in agg.json"
    return D


def mac_eq(D, name, value):
    assert D["mac"][name] == value, (name, D["mac"][name], value)


def cell_of(D, ref):
    """agg.json row of a predictions.json cell reference 'engine/layout[+variant]/scale/query'."""
    e, lv, s, q = ref.split("/")
    layout, _, variant = lv.partition("+")
    return D["cell"][(e, layout, variant or None, s, q)]


def check_side(D, side):
    """A num or den record of predictions.json equals its agg.json cell."""
    r = cell_of(D, side["cell"])
    assert r["status"] == side["status"] == "ok", side
    assert r["median_ms"] == side["ms"], side
    assert r["interference_flagged"] == side["flagged"], side
    return r


# ----------------------------------------------------------------------------------------------- checks and derived data
def derive_speedup(D):
    """F4: the units of P1 and P7 in the order of tab:units. Each ratio is rebuilt from agg.json."""
    P = D["pred"]["predictions"]
    units = []
    for p, word, n_spec in (("P1", "POne", 8), ("P7", "PSeven", 3)):
        us = P[p]["units"]
        assert len(us) == P[p]["n_units"] == P[p]["denominator"] == n_spec, p  # docs/PAPER_FIGURES.md F4
        mac_eq(D, "pred%sNUnits" % word, str(len(us)))
        assert sum(u["result"] == "true" for u in us) == P[p]["n_true"], p
        for u in us:
            q = u["unit"]
            num, den = check_side(D, u["num"]), check_side(D, u["den"])
            assert u["test"] == "ge 5" and u["ratio"] == num["median_ms"] / den["median_ms"], u
            assert u["result"] == ("true" if u["ratio"] >= 5 else "false"), u
            # Column: fastest DuckDB or ClickHouse L2 cell; row: fastest PostgreSQL or SQLite L2 cell (tab:units).
            for side, engines in ((den, ("duckdb", "clickhouse")), (num, ("postgres", "sqlite"))):
                best = min((D["cell"][(e, "L2", None, "s100", q)] for e in engines), key=lambda r: r["median_ms"])
                assert side is best and side["scale"] == "s100", (q, side["engine"])
            mac_eq(D, "pred%s%sRatio" % (word, gm.word(q)), gm.fmt_ratio(u["ratio"]))
            mac_eq(D, "pred%s%sResult" % (word, gm.word(q)), u["result"])
            units.append(dict(p=p, q=q, ratio=u["ratio"], ok=u["result"] == "true", den=den["engine"], num=num["engine"]))
            man("F4", "%s %s bar (row/column)" % (p, q), round(u["ratio"], 4),
                "predictions.json predictions.%s.units[%s].ratio = num.ms / den.ms" % (p, q))
            man("F4", "%s %s column engine" % (p, q), den["engine"], "predictions.json ...units[%s].den.cell" % q)
    assert len(units) == 11 and sum(u["ok"] for u in units) == 9  # spec: 9 of 11 units above the line
    assert [u["q"] for u in units if not u["ok"]] == ["Q07", "Q17"]  # spec: the two below it
    return units


def derive_scaling(D):
    """F5: L2 medians at the four scales; the P6 queries in the engine colour, the others grey."""
    P6 = D["pred"]["predictions"]["P6"]
    steps = {s: D["man"][s]["steps"] for s in SCALES}
    for s in SCALES:
        mac_eq(D, "scale%sSteps" % gm.word(s), mx.fmt_int(steps[s]))
        man("F5", "x position of %s (steps)" % s, steps[s], "results/3090/manifest_%s.json:steps" % s)
    assert steps["s001"] < steps["s010"] < steps["s100"] < steps["x4"]
    p6q = [u["unit"].split("/")[1] for u in P6["per_engine"]["duckdb"]["units"]]
    assert p6q == ["Q05", "Q06", "Q07", "Q08", "Q09", "Q10", "Q13", "Q14"]  # spec: Q05 to Q10, Q13, Q14
    assert len(P6["pooled"]["units"]) == 16 and P6["pooled"]["n_true"] == 16
    queries = sorted({r["query"] for r in D["agg"]})
    assert len(queries) == 19
    out = {}
    for e in ("duckdb", "clickhouse"):
        pe = P6["per_engine"][e]
        assert [u["unit"] for u in pe["units"]] == ["%s/%s" % (e, q) for q in p6q]
        lines = {}
        for q in queries:
            rows = [D["cell"][(e, "L2", None, s, q)] for s in SCALES]
            assert all(r["status"] == "ok" for r in rows), (e, q)  # all 76 cells of both engines have a value
            lines[q] = [r["median_ms"] for r in rows]
        for u in pe["units"]:
            q = u["unit"].split("/")[1]
            num, den = check_side(D, u["num"]), check_side(D, u["den"])
            assert (num["scale"], den["scale"]) == ("s100", "s010") and num["layout"] == den["layout"] == "L2"
            assert u["ratio"] == lines[q][2] / lines[q][1] and u["result"] == "true", u
            mac_eq(D, "predPSix%s%sRatio" % (gm.word(e), gm.word(q)), gm.fmt_ratio(u["ratio"]))
        for q in queries:
            for s, v in zip(SCALES, lines[q]):
                man("F5", "%s %s %s median_ms" % (e, q, s), round(v, 3), "agg.json %s/L2/base/%s/%s median_ms" % (e, s, q))
        out[e] = lines
    return dict(steps=steps, p6=p6q, lines=out, queries=queries)


NEST_ENGINES = ("postgres", "sqlite", "duckdb", "clickhouse", "parquet")  # the order of tab:layout
EXPECT = "#EAEAEA"  # F6: the side of the dashed line that P3 expected


def derive_nested(D):
    """F6: L1 over L2 median at s100 per engine and query; pairs with a cell that is not ok are skipped."""
    P3 = D["pred"]["predictions"]["P3"]
    p3 = {u["unit"]: u for k in ("col_engines_l1_within_2x", "row_engines_l1_10x_slower") for u in P3[k]["units"]}
    queries = sorted({r["query"] for r in D["agg"]})
    out, skipped = {}, []
    for e in NEST_ENGINES:
        rs = {}
        for q in queries:
            a, b = D["cell"][(e, "L1", None, "s100", q)], D["cell"][(e, "L2", None, "s100", q)]
            r = a["median_ms"] / b["median_ms"] if a["status"] == b["status"] == "ok" else None
            mac_eq(D, "nestRatio%s%s" % (gm.word(e), gm.word(q)), gm.fmt_ratio(r))
            if e != "parquet":  # P3 judges the other four engines on the same cells
                u = p3["%s/%s" % (e, q)]
                assert (u["ratio"] == r) if r is not None else (u["ratio"] is None and u["result"] == "undetermined"), u
            if r is None:
                skipped.append((e, q, a["status"], b["status"]))
                continue
            rs[q] = r
            man("F6", "%s %s dot (L1/L2)" % (e, q), round(r, 4), "agg.json %s L1 and L2 base s100 %s median_ms" % (e, q))
        w = gm.word(e)
        mac_eq(D, "nestMedian" + w, gm.fmt_ratio(statistics.median(rs.values())))
        top = max(rs, key=rs.get)
        mac_eq(D, "nestMax" + w, gm.fmt_ratio(rs[top]))
        mac_eq(D, "nestMaxQuery" + w, top)
        mac_eq(D, "nestRunOnlyMax" + w, gm.fmt_ratio(max(rs[q] for q in mx.RUN_ONLY if q in rs)))
        out[e] = rs
    # One pair is lost: ClickHouse L1 Q19 stopped at the memory limit (sec:completeness, the undetermined P3 unit).
    assert skipped == [("clickhouse", "Q19", "error", "ok")], skipped
    assert sum(len(v) for v in out.values()) == len(NEST_ENGINES) * len(queries) - 1
    return dict(ratios=out, skipped=skipped, queries=queries)


FTS = (("sqlite+fts", "sqlite", "fts", "SQLite FTS5", "SqliteFts"),
       ("postgres+trgm", "postgres", "trgm", "PostgreSQL trigram", "PostgresTrgm"),
       ("clickhouse+skipidx", "clickhouse", "skipidx", "ClickHouse skip index", "ClickhouseSkipidx"))


def derive_fts(D):
    """F7: P5 units; num = base L2 cell (no index), den = the index variant (flagged cells in ClickHouse)."""
    P5 = D["pred"]["predictions"]["P5"]
    us = {u["unit"]: u for u in P5["units"]}
    assert len(us) == P5["n_units"] == 6  # spec: three engines x (Q11, Q12)
    mac_eq(D, "predPFiveNUnits", "6")
    out = []
    for key, e, v, label, word in FTS:
        for q in ("Q11", "Q12"):
            u = us["%s/%s" % (key, q)]
            num, den = check_side(D, u["num"]), check_side(D, u["den"])
            assert (num["engine"], num["layout"], num["variant"]) == (e, "L2", None)
            assert (den["engine"], den["layout"], den["variant"]) == (e, "L2", v)
            assert num["scale"] == den["scale"] == "s100" and u["test"] == "ge 10"
            assert u["ratio"] == num["median_ms"] / den["median_ms"]
            assert u["result"] == ("true" if u["ratio"] >= 10 else "false")
            assert den["interference_flagged"] == (e == "clickhouse") and not num["interference_flagged"]
            mac_eq(D, "predPFive%s%sRatio" % (word, gm.word(q)), gm.fmt_ratio(u["ratio"]))
            out.append(dict(e=e, label=label, q=q, no=num["median_ms"], idx=den["median_ms"], ratio=u["ratio"],
                            ok=u["result"] == "true", flagged=den["interference_flagged"]))
            man("F7", "%s %s without index" % (label, q), round(num["median_ms"], 3), "predictions.json P5 %s num.ms" % key)
            man("F7", "%s %s with index" % (label, q), round(den["median_ms"], 3), "predictions.json P5 %s den.ms" % key)
            man("F7", "%s %s speed-up text" % (label, q), gm.fmt_ratio(u["ratio"]), "predictions.json P5 ratio")
    assert sum(o["ok"] for o in out) == P5["n_true"] == 1 and [o["q"] for o in out if o["ok"]] == ["Q11"]
    return out


# ----------------------------------------------------------------------------------------------- F1 data
# Agent kinds (harness/ingest/sources.py SOURCES[name][0]) with the words of sec:design (sources) and an icon.
KINDS = (("coding", "coding", r"\faCode"), ("tool_dialogue", "tool dialogue", r"\faComments"),
         ("web", "web", r"\faGlobe"), ("computer_use", "computer use", r"\faDesktop"), ("sql", "SQL agent", r"\faTerminal"))
# Engine icon by the kind column of tab:engines: embedded, server, file, script.
EICON = {"duckdb": r"\faDatabase", "clickhouse": r"\faServer", "parquet": r"\faFile", "postgres": r"\faServer",
         "sqlite": r"\faDatabase", "jsonl_zstd": r"\faFileCode"}
SIDE_S100 = 13.0  # pt; F1 draws each scale as a square whose area is proportional to its steps


def literal_assign(path, name):
    with open(path) as f:
        tree = ast.parse(f.read())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise KeyError(name)


def derive_overview(D):
    """F1: the counts that the TikZ figure draws as glyphs (dots, matrix cells, squares); text counts are macros."""
    src_kind = literal_assign(os.path.join(ROOT, "harness", "ingest", "sources.py"), "SOURCES")
    assert sorted(src_kind) == sorted(D["src"]), "sources.py and source_stats.json name other sources"
    D_ = {}
    kinds = collections.Counter(v[0] for v in src_kind.values())
    assert set(kinds) == {k for k, _, _ in KINDS}
    assert sum(kinds.values()) == len(D["src"]) and D["mac"]["corpusSources"] == str(len(D["src"]))
    D_["kinds"] = [(name, kinds[k], icon) for k, name, icon in KINDS]
    for k, name, _ in KINDS:
        man("F1", "dots of %s (sources)" % name, kinds[k], "harness/ingest/sources.py SOURCES, agent_type %s" % k)
    # Query classes: letters and counts from defs.py, names from the caption of tab:queries.
    qd = D["qdefs"]
    # The class names are the text of the caption of tab:queries in the paper; the package keeps them in this file.
    with open(os.path.join(HERE, "query_class_names.txt")) as f:
        cap = f.read().strip()
    names = [c.split(" ", 1) for c in cap.split(", ")]
    assert [l for l, _ in names] == sorted(qd["classes"]), names
    per = collections.Counter(c for _, c in qd["queries"])
    assert sum(per.values()) == len(qd["queries"]) == int(D["mac"]["nQueries"])
    assert [q for q, _ in qd["queries"]] == sorted({r["query"] for r in D["agg"]})
    D_["classes"] = [(l, n, per[l]) for l, n in names]
    for l, n, c in D_["classes"]:
        man("F1", "dots of class %s %s (queries)" % (l, n), c, "harness/queries/defs.py QUERIES")
    # Engines and layouts: the base blocks of agg.json.
    base = {(r["engine"], r["layout"]) for r in D["agg"] if r["variant"] is None}
    layouts = sorted({l for _, l in base})
    assert len(base) == int(D["mac"]["nBaseCombos"]) and len(layouts) == int(D["mac"]["nLayouts"])
    assert sorted({e for e, _ in base}) == sorted(ECOL) and len(ECOL) == int(D["mac"]["nEngines"])
    D_["matrix"] = [(e, [l in {l2 for e2, l2 in base if e2 == e} for l in layouts]) for e, _, _ in ENGINES]
    D_["layouts"] = layouts
    man("F1", "filled matrix cells (engine, layout)", len(base), "agg.json base blocks")
    # Scales: square sides from the steps of the manifests; x4 is replicas copies of s100.
    st = {s: D["man"][s]["steps"] for s in SCALES}
    assert len(SCALES) == int(D["mac"]["nScales"]) == len({r["scale"] for r in D["agg"]})
    rep = D["man"]["x4"]["replicas"]
    assert st["x4"] == rep * st["s100"] and D["man"]["x4"]["runs"] == rep * D["man"]["s100"]["runs"]
    assert str(rep) == D["mac"]["scaleXFourReplicas"]
    D_["side"] = {s: SIDE_S100 * math.sqrt(st[s] / st["s100"]) for s in ("s001", "s010", "s100")}
    D_["replicas"] = rep
    for s in ("s001", "s010", "s100"):
        man("F1", "square side of %s (pt)" % s, round(D_["side"][s], 3), "manifest_%s.json:steps, area ~ steps" % s)
    return D_


def write_overview_data(O):
    """fig_overview_data.tex: the generated part of the TikZ source (colours, glyph counts, square sides)."""
    L = ["% Generated by paper/figures/gen_figures.py. Do not edit.",
         "% Sources: ENGINES in gen_figures.py (colours), harness/ingest/sources.py (agent kind of each source),",
         "% harness/queries/defs.py and the caption of tab:queries (query classes), results/v1/agg.json (base blocks),",
         "% results/3090/manifest_*.json (steps per scale)."]
    for e, _, c in ENGINES:
        L.append(r"\definecolor{eng%s}{HTML}{%s}" % (e.replace("_", ""), c.lstrip("#")))
    L.append(r"\newcommand{\figKinds}{%s}" % ", ".join("%s/%d/%s" % (n, c, i) for n, c, i in O["kinds"]))
    L.append(r"\newcommand{\figClasses}{%s}" % ", ".join("%s/%s/%d" % (l, n, c) for l, n, c in O["classes"]))
    L.append(r"\newcommand{\figEngines}{%s}" % ", ".join(
        "eng%s/%s/%s/%s" % (e.replace("_", ""), ENAME[e], EICON[e], "/".join("1" if h else "0" for h in has))
        for e, has in O["matrix"]))
    L.append(r"\newcommand{\figLayoutCount}{%d}" % len(O["layouts"]))
    for s in ("s001", "s010", "s100"):
        L.append(r"\newcommand{\figSide%s}{%.3f}" % (gm.word(s), O["side"][s]))
    L.append(r"\newcommand{\figReplicas}{%d}" % O["replicas"])
    return "\n".join(L) + "\n"


def build_overview(data_text):
    """Writes fig_overview_data.tex and builds fig_overview.pdf with pdflatex (no date, no trailer ID)."""
    with open(os.path.join(HERE, "fig_overview_data.tex"), "w") as f:
        f.write(data_text)
    tmp = tempfile.mkdtemp(prefix="fig_overview.")
    try:
        for name, src in (("fig_overview.tex", HERE), ("fig_overview_data.tex", HERE), ("macros.tex", PAPER)):
            shutil.copy(os.path.join(src, name), os.path.join(tmp, name))
        env = dict(os.environ, SOURCE_DATE_EPOCH="0", FORCE_SOURCE_DATE="1")
        r = subprocess.run(["pdflatex", "-interaction=nonstopmode", "-halt-on-error", "fig_overview.tex"], cwd=tmp,
                           env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        log = open(os.path.join(tmp, "fig_overview.log"), errors="replace").read()
        if r.returncode or "Missing character" in log or "Overfull" in log:
            sys.exit("fig_overview.tex: pdflatex failed or reported a problem:\n" + "\n".join(
                l for l in log.splitlines() if l.startswith("!") or "Missing character" in l or "Overfull" in l))
        out = os.path.join(HERE, "fig_overview.pdf")
        shutil.copy(os.path.join(tmp, "fig_overview.pdf"), out)
    finally:
        shutil.rmtree(tmp)
    return out


# ----------------------------------------------------------------------------------------------- helpers
def axes_in(fig, x, y, w, h):
    """Axes placed in inches from the lower-left corner of the figure."""
    W, H = fig.get_size_inches()
    return fig.add_axes([x / W, y / H, w / W, h / H])


def log_ticks(ax, axis, values, labels):
    getattr(ax, "set_%sticks" % axis)(values, labels=labels)
    getattr(ax, "%saxis" % axis).set_minor_locator(NullLocator())


def check_layout(fig, name, min_pt=MIN_PT):
    """Fails if a text is smaller than min_pt, two texts overlap, or anything is drawn outside the figure."""
    W, H = fig.get_size_inches()
    fig.draw_without_rendering()  # places legend texts and tick labels
    texts = [t for t in fig.findobj(Text) if t.get_visible() and t.get_text().strip()]
    small = [(t.get_text(), t.get_fontsize()) for t in texts if t.get_fontsize() < min_pt]
    assert not small, (name, small)
    tol = 0.6 * fig.dpi / 72  # boxes may touch by 0.6 pt (ascender and descender space)
    boxes = [(t.get_text(), t.get_window_extent()) for t in texts]
    hits = [(a, b) for i, (a, ba) in enumerate(boxes) for b, bb_ in boxes[i + 1:]
            if min(ba.x1, bb_.x1) - max(ba.x0, bb_.x0) > tol and min(ba.y1, bb_.y1) - max(ba.y0, bb_.y0) > tol]
    assert not hits, (name, "overlapping texts", hits)
    bb = fig.get_tightbbox()
    assert bb.x0 >= -1e-6 and bb.y0 >= -1e-6 and bb.x1 <= W + 1e-6 and bb.y1 <= H + 1e-6, (name, bb.bounds, W, H)


def save(fig, name):
    path = os.path.join(HERE, name)
    fig.savefig(path, format="pdf", metadata={"Creator": "paper/figures/gen_figures.py", "Producer": None,
                                             "CreationDate": None, "ModDate": None})
    plt.close(fig)
    return path


def spread(ys, sep):
    """1-D label placement: positions at least sep apart; each cluster is centred on the mean of its targets."""
    clusters = []  # [start, [indices]]
    for i in sorted(range(len(ys)), key=lambda i: ys[i]):
        clusters.append([ys[i], [i]])
        while len(clusters) > 1 and clusters[-2][0] + sep * len(clusters[-2][1]) > clusters[-1][0]:
            idx = clusters[-2][1] + clusters[-1][1]
            clusters[-2:] = [[sum(ys[j] for j in idx) / len(idx) - sep * (len(idx) - 1) / 2, idx]]
    out = [0.0] * len(ys)
    for start, idx in clusters:
        for k, j in enumerate(idx):
            out[j] = start + k * sep
    return out


def times(r):
    return r"%s$\times$" % gm.fmt_ratio(r)


# ----------------------------------------------------------------------------------------------- F4
FLAG_HATCH = "//////"  # F7: the flagged block (the only hatch in the five figures)
MISS_TINT = 0.25  # F4: share of the engine colour in the fill of a missed bar; the rest is white (opaque, no alpha)


def speedup_style(engine, met):
    """F4 bar and legend swatch. Met: engine colour, black edge. Missed: light tint, edge in the engine colour."""
    c = ECOL[engine]
    if met:
        return dict(facecolor=c, edgecolor=INK, linewidth=0.5)
    return dict(facecolor=[MISS_TINT * v + 1 - MISS_TINT for v in to_rgb(c)], edgecolor=c, linewidth=0.9)


def fig_speedup(D, units):
    FW, FH = COL_W, cm(4.6)
    fig = plt.figure(figsize=(FW, FH))
    x0, y0, x1, top = 0.40, 0.155, FW - 0.03, FH - 0.36
    ax = axes_in(fig, x0, y0, x1 - x0, top - y0)
    gap = 0.7  # between the P1 and the P7 group
    xs = [i + (gap if u["p"] == "P7" else 0) for i, u in enumerate(units)]
    ylo, yhi = 0.3, 420
    ax.set_yscale("log")
    ax.set_ylim(ylo, yhi)
    ax.set_xlim(-0.6, xs[-1] + 0.6)
    ax.axhline(1, color=INK, lw=0.6, zorder=4)  # above the bars: the coloured edge of a missed bar must not break it
    ax.axhline(5, color=INK, lw=0.8, ls=(0, (4, 2)), zorder=2)  # behind the bars: black has low contrast on DuckDB blue
    man("F4", "dashed line", 5, "registered criterion of P1 and P7 (tab:preds): at least 5")
    for x, u in zip(xs, units):
        ax.bar(x, u["ratio"] - 1, bottom=1, width=0.64, zorder=3, **speedup_style(u["den"], u["ok"]))
    ax.set_xticks(xs, labels=[tt(u["q"]) for u in units])
    ax.tick_params(axis="x", length=0, pad=2.5)
    log_ticks(ax, "y", [0.5, 1, 5, 10, 100], ["0.5", "1", "5", "10", "100"])
    ax.set_ylabel("row time / column time", labelpad=1.5)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    sep = (xs[7] + xs[8]) / 2
    ax.plot([sep, sep], [ylo, yhi], color=FAINT, lw=0.6, ls=(0, (1, 1.5)), zorder=0)
    for lo, hi, lab in ((xs[0], xs[7], "P1 (aggregation, sequence, filter)"), (xs[8], xs[10], "P7 (harness)")):
        ax.text((lo + hi) / 2, 175, lab, ha="center", va="bottom", fontsize=7)
    den = ("duckdb", "clickhouse")
    row1 = 0.11  # inches from the top of the figure to the centre of the first legend row
    t = fig.text(0.067 / FW, 1 - row1 / FH, "fastest column block:", ha="left", va="center")
    tx1 = t.get_window_extent().x1 / fig.dpi  # right end of the text, inches
    fig.legend(handles=[Patch(label=ENAME[e], **speedup_style(e, True)) for e in den], ncol=2, loc="center left",
               bbox_to_anchor=((tx1 + 0.06) / FW, 1 - row1 / FH), borderaxespad=0.0, borderpad=0.0, handlelength=1.2)
    hs = [tuple(Patch(**speedup_style(e, True)) for e in den), tuple(Patch(**speedup_style(e, False)) for e in den),
          Line2D([], [], color=INK, lw=0.8, ls=(0, (4, 2)))]
    fig.legend(hs, [r"test met ($\geq 5$)", "test missed", "criterion 5"], ncol=3, loc="upper left",
               bbox_to_anchor=(0.0, 1 - 0.145 / FH), handlelength=2.0, columnspacing=1.0,
               handler_map={tuple: HandlerTuple(ndivide=None, pad=0.15)})
    return fig, "fig_speedup.pdf"


# ----------------------------------------------------------------------------------------------- F5
def fig_scaling(D, S):
    FW, FH = COL_W, cm(4.8)
    fig = plt.figure(figsize=(FW, FH))
    x0, y0, x1, top, hgap = 0.57, 0.31, FW - 0.21, FH - 0.20, 0.27
    pw, ph = (x1 - x0 - hgap) / 2, top - y0
    st = S["steps"]
    xv = [st[s] for s in SCALES]
    ymin, ymax = 1.5, 6e5
    dec = ph / (math.log10(ymax) - math.log10(ymin))  # inches per decade of y
    for k, e in enumerate(("duckdb", "clickhouse")):
        ax = axes_in(fig, x0 + k * (pw + hgap), y0, pw, ph)
        ax.set_xscale("log")
        ax.set_yscale("log")
        ax.set_xlim(xv[0] / 1.6, xv[-1] * 1.6)
        ax.set_ylim(ymin, ymax)
        ax.axvspan(st["s010"], st["s100"], color="#EDEDED", lw=0, zorder=0)
        L = S["lines"][e]
        for q in S["queries"]:
            if q not in S["p6"]:
                ax.plot(xv, L[q], color=FAINT, lw=0.55, zorder=1, solid_capstyle="round")
        for q in S["p6"]:  # slope 1 (time proportional to steps) from the s010 point, across the P6 window
            t010 = L[q][1]
            ax.plot([st["s010"], st["s100"]], [t010, t010 * st["s100"] / st["s010"]], color=INK, lw=0.6,
                    ls=(0, (1, 1.2)), zorder=2)
        for q in S["p6"]:
            ax.plot(xv, L[q], color=ECOL[e], lw=0.9, marker="o", ms=2.2, mew=0, zorder=3)
        # Query labels right of the x4 point, spread so that no two overlap.
        ly = spread([math.log10(L[q][3]) for q in S["p6"]], 7.4 / 72 / dec)
        for q, yl in zip(S["p6"], ly):
            yt = L[q][3]
            ax.text(xv[3] * 1.30, 10 ** yl, tt(q), ha="left", va="center", fontsize=7, clip_on=False)
            ax.plot([xv[3] * 1.06, xv[3] * 1.27], [yt, 10 ** yl], color=MUTED, lw=0.4, clip_on=False, zorder=2)
        log_ticks(ax, "x", xv, [tt(s) for s in SCALES])
        log_ticks(ax, "y", [1e1, 1e2, 1e3, 1e4, 1e5], ["{:,}".format(10 ** i) for i in range(1, 6)])
        if k:
            ax.set_yticklabels([])
        ax.tick_params(axis="x", pad=1.5)
        for sp in ("top", "right"):
            ax.spines[sp].set_visible(False)
        ax.text(0.03, 0.97, ENAME[e], transform=ax.transAxes, ha="left", va="top")
        ax.text(math.sqrt(st["s010"] * st["s100"]), ymin * 1.25, "P6", ha="center", va="bottom", fontsize=7,
                color=MUTED)
    fig.text(0.04 / FW, (y0 + top) / 2 / FH, "median time (ms)", rotation=90, ha="left", va="center")
    fig.text((x0 + x1) / 2 / FW, 0.02 / FH, "scale, placed by its number of steps (log)", ha="center", va="bottom")
    hs = [(Line2D([], [], color=ECOL["duckdb"], lw=0.9), Line2D([], [], color=ECOL["clickhouse"], lw=0.9)),
          Line2D([], [], color=FAINT, lw=0.6), Line2D([], [], color=INK, lw=0.6, ls=(0, (1, 1.2)))]
    labs = ["P6 query", "other query", r"slope 1 from %s" % tt("s010")]
    fig.legend(hs, labs, ncol=3, loc="upper left", bbox_to_anchor=(0.0, 1.0), handlelength=2.0, columnspacing=1.0,
               handler_map={tuple: HandlerTuple(ndivide=None, pad=0.0)})
    return fig, "fig_scaling.pdf"


# ----------------------------------------------------------------------------------------------- F6
def fig_nested(D, N):
    FW, FH = COL_W, cm(4.8)
    fig = plt.figure(figsize=(FW, FH))
    x0, y0, x1, top = 0.66, 0.30, FW - 0.06, FH - 0.36
    ax = axes_in(fig, x0, y0, x1 - x0, top - y0)
    ax.set_xscale("log")
    xlo, xhi = 0.28, 520
    ax.set_xlim(xlo, xhi)
    n = len(NEST_ENGINES)
    ax.set_ylim(-0.5, n - 0.5)
    for v in (2, 10):
        ax.axvline(v, color=INK, lw=0.7, ls=(0, (4, 2)), zorder=1)
    # P3 as registered (tab:preds): at least 10 for PostgreSQL and SQLite, at most 2 for DuckDB and ClickHouse.
    for i, e in enumerate(NEST_ENGINES):
        yc = n - 1 - i
        if e in mx.ROW:
            ax.fill_between([10, xhi], yc - 0.5, yc + 0.5, color=EXPECT, lw=0, zorder=0)
        elif e in ("duckdb", "clickhouse"):
            ax.fill_between([xlo, 2], yc - 0.5, yc + 0.5, color=EXPECT, lw=0, zorder=0)
    ax.axvline(1, color=FAINT, lw=0.6, zorder=0)
    # Dots: one per query; ties in x are dodged vertically (beeswarm), deterministic.
    W_in = x1 - x0
    dpi_x = W_in / (math.log10(xhi) - math.log10(xlo))  # inches per decade
    row_h = (top - y0) / n  # inches per row
    d = 4.0 / 72  # marker spacing in inches
    for i, e in enumerate(NEST_ENGINES):
        yc = n - 1 - i
        rs = N["ratios"][e]
        placed = []
        for q in sorted(rs, key=lambda q: (rs[q], q)):
            xi = math.log10(rs[q]) * dpi_x
            k = 0
            while True:
                off = (0, 1, -1, 2, -2, 3, -3)[k] * d
                if all((xi - px) ** 2 + (off - po) ** 2 >= d * d * 0.98 for px, po in placed):
                    break
                k += 1
            placed.append((xi, off))
            run_only = q in mx.RUN_ONLY
            ax.plot([rs[q]], [yc + off / row_h], ls="none", marker="D" if run_only else "o",
                    ms=3.3 if run_only else 3.6, mfc="white" if run_only else ECOL[e], mec=INK,
                    mew=0.6 if run_only else 0.4, zorder=4 if run_only else 3)
        top_q = max(rs, key=rs.get)
        ax.text(rs[top_q] * 1.16, yc, tt(top_q), ha="left", va="center", fontsize=7)
        man("F6", "%s label at the largest ratio" % e, top_q, "agg.json; macros nestMaxQuery%s" % gm.word(e))
        med = statistics.median(rs.values())
        ax.plot([med, med], [yc - 0.36, yc + 0.36], color=INK, lw=1.1, zorder=5, solid_capstyle="butt")
        man("F6", "%s median tick" % e, round(med, 4), "median of the dots; macros nestMedian%s" % gm.word(e))
    # Row names; a row with a lost pair names it under the engine (ClickHouse Q19: L1 cell is an error).
    lost = collections.defaultdict(list)
    for e, q, _, _ in N["skipped"]:
        lost[e].append(q)
    name_at = transforms.offset_copy(ax.get_yaxis_transform(), fig=fig, x=-3.5 / 72, y=0, units="inches")
    for i, e in enumerate(NEST_ENGINES):
        yc = n - 1 - i
        if lost[e]:
            ax.text(0, yc + 0.15, ENAME[e], transform=name_at, ha="right", va="center")
            ax.text(0, yc - 0.24, r"%s: n/a" % ", ".join(tt(q) for q in lost[e]), transform=name_at, ha="right",
                    va="center", fontsize=7, color=MUTED)
        else:
            ax.text(0, yc, ENAME[e], transform=name_at, ha="right", va="center")
    ax.set_yticks([])
    for yy in range(n - 1):
        ax.axhline(yy + 0.5, color="#E3E3E3", lw=0.5, zorder=0)
    log_ticks(ax, "x", [0.5, 1, 2, 10, 100], ["0.5", "1", "2", "10", "100"])
    ax.set_xlabel("L1 time / L2 time (log)", labelpad=1.5)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    hs = [Line2D([], [], ls="none", marker="o", ms=3.6, mfc=MUTED, mec=INK, mew=0.4, label="query reads steps"),
          Line2D([], [], ls="none", marker="D", ms=3.3, mfc="white", mec=INK, mew=0.6,
                 label=r"runs only (%s)" % ", ".join(tt(q) for q in mx.RUN_ONLY)),
          Line2D([], [], color=INK, lw=1.1, label="median"),
          Patch(facecolor=EXPECT, edgecolor="none", label="registered expectation (P3)")]
    fig.legend(handles=hs[:2], ncol=2, loc="upper left", bbox_to_anchor=(0.0, 1.0), handletextpad=0.3, columnspacing=0.8)
    fig.legend(handles=hs[2:], ncol=2, loc="upper left", bbox_to_anchor=(0.0, 1 - 0.145 / FH), handletextpad=0.3,
               columnspacing=0.8)
    return fig, "fig_nested.pdf"


# ----------------------------------------------------------------------------------------------- F7
def fig_fts(D, F):
    FW, FH = COL_W, cm(4.4)
    fig = plt.figure(figsize=(FW, FH))
    x0, y0, x1, top = 0.53, 0.42, FW - 0.03, FH - 0.20
    ax = axes_in(fig, x0, y0, x1 - x0, top - y0)
    ax.set_yscale("log")
    ylo, yhi = 400, 9e4
    ax.set_ylim(ylo, yhi)
    bw = 0.17
    xt, xl = [], []
    for g, (key, e, v, label, _) in enumerate(FTS):
        for j, q in enumerate(("Q11", "Q12")):
            o = next(o for o in F if o["e"] == e and o["q"] == q)
            xc = g + (j - 0.5) * 0.44
            xa, xb = xc - bw / 2 - 0.01, xc + bw / 2 + 0.01
            ax.bar(xa, o["no"] - ylo, bottom=ylo, width=bw, color="white", edgecolor=ECOL[e], lw=0.9, zorder=3)
            ax.bar(xb, o["idx"] - ylo, bottom=ylo, width=bw, color=ECOL[e], edgecolor=INK, lw=0.5,
                   hatch=FLAG_HATCH if o["flagged"] else None, zorder=3)
            thr = o["no"] / 10
            ax.plot([xb - bw * 0.75, xb + bw * 0.75], [thr, thr], color=INK, lw=0.8, ls=(0, (2, 1.2)), zorder=4)
            man("F7", "%s %s dashed tick (1/10 of the time without index)" % (label, q), round(thr, 3),
                "predictions.json P5 num.ms / 10")
            txt = times(o["ratio"])
            ax.text(xc, max(o["no"], o["idx"]) * 1.22, (r"\textbf{%s}" % txt) if o["ok"] else txt, ha="center",
                    va="bottom", fontsize=7)
            xt.append(xc)
            xl.append(tt(q))
        ax.text(g, -0.155, label.replace(" ", "\n", 1), transform=ax.get_xaxis_transform(), ha="center", va="top",
                linespacing=1.0)
    ax.set_xticks(xt, labels=xl)
    ax.tick_params(axis="x", length=0, pad=2)
    ax.set_xlim(-0.55, len(FTS) - 0.45)
    log_ticks(ax, "y", [1e3, 1e4], ["1,000", "10,000"])
    fig.text(0.03 / FW, (y0 + top) / 2 / FH, "median time (ms)", rotation=90, ha="left", va="center")
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    hs = [Patch(facecolor="white", edgecolor=INK, lw=0.9, label="no index"),
          Patch(facecolor=MUTED, edgecolor=INK, lw=0.5, label="index"),
          Patch(facecolor=MUTED, edgecolor=INK, lw=0.5, hatch=FLAG_HATCH, label="index, flagged block"),
          Line2D([], [], color=INK, lw=0.8, ls=(0, (2, 1.2)), label="no-index time / 10")]
    fig.legend(handles=hs, ncol=4, loc="upper left", bbox_to_anchor=(0.0, 1.0), handlelength=1.2,
               handletextpad=0.3, columnspacing=0.7)
    return fig, "fig_fts.pdf"


# ----------------------------------------------------------------------------------------------- main
def main():
    D = load()
    units = derive_speedup(D)
    S = derive_scaling(D)
    N = derive_nested(D)
    F = derive_fts(D)
    O = derive_overview(D)
    figs = [fig_speedup(D, units), fig_scaling(D, S), fig_nested(D, N), fig_fts(D, F)]
    for fig, name in figs:  # every check passes before the first PDF is written
        check_layout(fig, name)
    paths = [build_overview(write_overview_data(O))] + [save(fig, name) for fig, name in figs]
    for p in paths:
        print(sha256_file(p), os.path.relpath(p, ROOT))
    if "--manifest" in sys.argv:
        for fig, el, val, src in MAN:
            print("[%s] %s: %s  <- %s" % (fig, el, val, src))


if __name__ == "__main__":
    main()
