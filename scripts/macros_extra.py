"""Extra macros for the paper text: derived from the readout aggregate and from the registered artefacts.

Called by scripts/gen_macros.py when extra inputs are given. Every macro carries a source comment.
Inputs (all optional; a section is skipped when its input is absent):
  agg           results/v1/agg.json (always present): cell medians, winners, ratios, lost cells
  timing        results/v1/timing_registered.jsonl: env record, block records (load, size), error texts, interference
  sources       docs/infra/source_stats.json
  manifests     results/3090/manifest_{s001,s010,s100,x4}.json
  sizes         results/3090/sizes_s100.jsonl (pre-registration sizes, descriptive)
  t1, prereg, infra   results/t1/t1_readout.json, docs/prereg/PREREG_V1.md, docs/infra/INFRA_3090.md (see macros_review.py)
Rounding: every value is formatted once from the raw value (see gen_macros.py).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import statistics

import gen_macros as g

COLUMN = ("duckdb", "clickhouse", "parquet")   # column stores (Parquet is read by DuckDB)
ROW = ("postgres", "sqlite")                   # row stores
RUN_ONLY = ("Q03", "Q04", "Q07", "Q16")        # queries that read only the runs relation (docs/infra/nested_access.md)
BASE = None


def sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def fmt_int(n):
    return "{:,}".format(int(n))


def fmt_gib_from_mib(mib):
    return g.fmt_fixed(g._dec(mib) / g.Decimal(1024), 1)


def fmt_s(seconds):
    return g.fmt_fixed(seconds, 0)


class Cells:
    def __init__(self, agg):
        self.D = {(r["engine"], r["layout"], r["variant"], r["scale"], r["query"]): r for r in agg}
        self.engines = sorted({r["engine"] for r in agg})
        self.layouts = sorted({r["layout"] for r in agg})
        self.scales = ["s001", "s010", "s100", "x4"]
        self.queries = sorted({r["query"] for r in agg})
        self.base = sorted({(r["engine"], r["layout"]) for r in agg if r["variant"] is None})

    def ok(self, *k):
        r = self.D.get(k)
        return r is not None and r["status"] == "ok"

    def ms(self, *k):
        return self.D[k]["median_ms"]


def cell_text(r):
    if r["status"] == "ok":
        return g.fmt_ms(r["median_ms"])
    return {"timeout": "TO", "error": "ERR", "wrong_result": "WR"}[r["status"]]


def ratio_or_na(c, num, den):
    if c.ok(*num) and c.ok(*den):
        return c.ms(*num) / c.ms(*den)
    return None


def load_jsonl(path):
    return [json.loads(line) for line in open(path) if line.strip()]


def add_all(m, agg, pred, extra):
    header = []
    c = Cells(agg)
    sec_design(m, c)
    sec_cells(m, c)
    sec_winners(m, c)
    sec_p2(m, c)
    sec_p1_p7_p6(m, pred)
    sec_nested(m, c)
    sec_x1(m, c)
    sec_x3_x4(m, c)
    sec_x4_lost(m, c)
    sec_cold_rss(m, c)
    header.append("%% extra inputs: agg.json sha256 %s" % pred["agg_sha256"])
    if extra.get("timing"):
        sec_timing(m, c, load_jsonl(extra["timing"]))
        header.append("%% extra inputs: timing JSONL sha256 %s" % sha(extra["timing"]))
    if extra.get("sources"):
        sec_sources(m, json.load(open(extra["sources"])))
        header.append("%% extra inputs: source_stats.json sha256 %s" % sha(extra["sources"]))
    if extra.get("manifests"):
        sec_manifests(m, [json.load(open(p)) for p in extra["manifests"]])
        header.append("%% extra inputs: scale manifests sha256 %s" % ", ".join(sha(p)[:16] for p in extra["manifests"]))
    if extra.get("sizes"):
        sec_sizes(m, load_jsonl(extra["sizes"]))
        header.append("%% extra inputs: sizes_s100.jsonl sha256 %s" % sha(extra["sizes"]))
    import macros_review  # review-ledger macros (R02 ... R20); last, so the earlier macros keep their place
    header += macros_review.add_all(m, c, agg, pred, extra)
    return header


# ---------------------------------------------------------------- design counts
def sec_design(m, c):
    s = "agg.json: distinct values"
    m.add("nQueries", len(c.queries), s + " of query")
    m.add("nEngines", len(c.engines), s + " of engine")
    m.add("nBaseCombos", len(c.base), s + " of (engine, layout) in base blocks")
    m.add("nScales", len(c.scales), s + " of scale")
    variants = sorted({r[2] for r in c.D if r[2]})
    m.add("nVariants", len(variants), s + " of variant")
    m.add("variantList", ", ".join(variants), s + " of variant")
    m.add("nLayouts", len(c.layouts), s + " of layout")


# ---------------------------------------------------------------- one macro per cell
def sec_cells(m, c):
    for (e, l, v, s, q), r in sorted(c.D.items(), key=lambda kv: tuple(str(x) for x in kv[0])):
        name = "med" + g.word(e) + g.word(l) + (g.word(v) if v else "") + g.word(s) + g.word(q)
        m.add(name, cell_text(r), "agg.json: %s/%s/%s/%s/%s median_ms (TO timeout, ERR error)" % (e, l, v or "-", s, q))


# ---------------------------------------------------------------- fastest cell per query
def winner(c, q, scale="s100", engines=None, layouts=None):
    best = None
    for (e, l) in c.base:
        if engines and e not in engines:
            continue
        if layouts and l not in layouts:
            continue
        k = (e, l, None, scale, q)
        if c.ok(*k) and (best is None or c.ms(*k) < best[0]):
            best = (c.ms(*k), e, l)
    return best


def sec_winners(m, c):
    counts = {"row": 0, "column": 0, "other": 0}
    per_engine = {e: 0 for e in c.engines}
    for q in c.queries:
        w = winner(c, q)
        m.add("win%sMs" % g.word(q), g.fmt_ms(w[0]), "agg.json: min median_ms over base blocks at s100, %s" % q)
        m.add("win%sCell" % g.word(q), g.tex_escape("%s %s" % (w[1], w[2])), "agg.json: argmin of median_ms over base blocks at s100, %s" % q)
        counts["row" if w[1] in ROW else "column" if w[1] in COLUMN else "other"] += 1
        per_engine[w[1]] += 1
    m.add("winsRow", counts["row"], "agg.json: queries at s100 whose fastest base cell is PostgreSQL or SQLite")
    m.add("winsColumn", counts["column"], "agg.json: queries at s100 whose fastest base cell is DuckDB, ClickHouse or Parquet")
    m.add("winsOther", counts["other"], "agg.json: queries at s100 whose fastest base cell is JSONL")
    for e, n in sorted(per_engine.items()):
        m.add("wins%s" % g.word(e), n, "agg.json: queries at s100 whose fastest base cell is %s" % e)


# ---------------------------------------------------------------- P2 margin of the row store over the column store
def sec_p2(m, c):
    for q in ("Q01", "Q02"):
        r = winner(c, q, layouts=("L2",), engines=ROW)
        k = winner(c, q, layouts=("L2",), engines=("duckdb", "clickhouse"))
        base = "pTwoMargin" + g.word(q)
        s = "agg.json: base L2 s100 %s medians" % q
        m.add(base + "RowMs", g.fmt_ms(r[0]), s + ", fastest of PostgreSQL and SQLite")
        m.add(base + "RowCell", g.tex_escape("%s %s" % (r[1], r[2])), s + ", fastest of PostgreSQL and SQLite")
        m.add(base + "ColMs", g.fmt_ms(k[0]), s + ", fastest of DuckDB and ClickHouse")
        m.add(base + "ColCell", g.tex_escape("%s %s" % (k[1], k[2])), s + ", fastest of DuckDB and ClickHouse")
        m.add(base + "Ratio", g.fmt_ratio(k[0] / r[0]), s + ", column over row")
    pg = c.ms("postgres", "L2", None, "s100", "Q01")
    sq = c.ms("sqlite", "L2", None, "s100", "Q01")
    m.add("pTwoPgOverSqliteQZeroOne", g.fmt_ratio(pg / sq), "agg.json: postgres L2 over sqlite L2, Q01, s100")
    pg = c.ms("postgres", "L2", None, "s100", "Q02")
    sq = c.ms("sqlite", "L2", None, "s100", "Q02")
    m.add("pTwoPgOverSqliteQZeroTwo", g.fmt_ratio(pg / sq), "agg.json: postgres L2 over sqlite L2, Q02, s100")


# ---------------------------------------------------------------- ranges of the unit ratios of P1, P6 and P7
def sec_p1_p7_p6(m, pred):
    P = pred["predictions"]
    m.add("nPredJudged", len(P), "predictions.json:predictions (number of judged predictions)")
    m.add("nPredHold", sum(v["verdict"] == "holds" for v in P.values()), "predictions.json:predictions.*.verdict == holds")
    m.add("nPredFail", sum(v["verdict"] == "fails" for v in P.values()), "predictions.json:predictions.*.verdict == fails")
    cc = pred["descriptive"].get("P4_crosscheck")
    if cc:
        nz = [abs(d["rel_diff"]) for d in cc["different"] if d["engine"] != "parquet"]
        m.add("sizeCheckMaxRelDiffPct", g.fmt_fixed(g._dec(max(nz)) * 100, 1), "predictions.json:descriptive.P4_crosscheck.different[engine != parquet].rel_diff, maximum absolute value, percent")
    fl = pred["descriptive"]["flagged"]["flagged_blocks"]
    m.add("blocksFlaggedCells", sum(b["n_cells_flagged"] for b in fl), "predictions.json:descriptive.flagged.flagged_blocks[*].n_cells_flagged")
    for pid, name in (("P1", "pOne"), ("P7", "pSeven")):
        us = [u for u in P[pid]["units"] if u["ratio"] is not None]
        tr = [u for u in us if u["result"] == "true"]
        lo = min(tr, key=lambda u: u["ratio"])
        hi = max(us, key=lambda u: u["ratio"])
        s = "predictions.json:predictions.%s.units" % pid
        m.add(name + "TrueMinRatio", g.fmt_ratio(lo["ratio"]), s + ": smallest ratio among true units")
        m.add(name + "TrueMinQuery", lo["unit"], s + ": unit of the smallest true ratio")
        m.add(name + "MaxRatio", g.fmt_ratio(hi["ratio"]), s + ": largest ratio")
        m.add(name + "MaxQuery", hi["unit"], s + ": unit of the largest ratio")
        fs = [u for u in us if u["result"] != "true"]
        for u in fs:
            m.add(name + "FalseRatio" + g.word(u["unit"]), g.fmt_ratio(u["ratio"]), s + "[unit=%s].ratio (not true)" % u["unit"])
    us = P["P6"]["pooled"]["units"]
    hi = max(us, key=lambda u: u["ratio"])
    lo = min(us, key=lambda u: u["ratio"])
    s = "predictions.json:predictions.P6.pooled.units"
    m.add("pSixMaxRatio", g.fmt_ratio(hi["ratio"]), s + ": largest ratio")
    m.add("pSixMaxUnit", hi["unit"], s + ": unit of the largest ratio")
    m.add("pSixMinRatio", g.fmt_ratio(lo["ratio"]), s + ": smallest ratio")
    m.add("pSixMinUnit", lo["unit"], s + ": unit of the smallest ratio")
    m.add("pSixMedianRatio", g.fmt_ratio(statistics.median(u["ratio"] for u in us)), s + ": median ratio")


# ---------------------------------------------------------------- L1 over L2 (P3 and its explanation)
def sec_nested(m, c):
    for e in c.engines:
        if not (e, "L1") in c.base or (e, "L2") not in c.base:
            continue
        rs = {}
        for q in c.queries:
            r = ratio_or_na(c, (e, "L1", None, "s100", q), (e, "L2", None, "s100", q))
            rs[q] = r
            m.add("nestRatio%s%s" % (g.word(e), g.word(q)), g.fmt_ratio(r), "agg.json: %s L1 over L2 median, %s, s100" % (e, q))
        have = {q: r for q, r in rs.items() if r is not None}
        mx = max(have, key=have.get)
        w = g.word(e)
        s = "agg.json: %s L1 over L2 median at s100" % e
        m.add("nestMedian" + w, g.fmt_ratio(statistics.median(have.values())), s + ", median over queries")
        m.add("nestMax" + w, g.fmt_ratio(have[mx]), s + ", maximum")
        m.add("nestMaxQuery" + w, mx, s + ", query of the maximum")
        m.add("nestN" + w, len(have), s + ", number of queries with both cells ok")
        m.add("nestGeTen" + w, sum(r >= 10 for r in have.values()), s + ", queries with ratio >= 10")
        m.add("nestLeTwo" + w, sum(r <= 2 for r in have.values()), s + ", queries with ratio <= 2")
        ro = [have[q] for q in RUN_ONLY if q in have]
        st = [r for q, r in have.items() if q not in RUN_ONLY]
        m.add("nestRunOnlyMax" + w, g.fmt_ratio(max(ro)), s + ", maximum over Q03 Q04 Q07 Q16 (runs relation only)")
        m.add("nestStepMedian" + w, g.fmt_ratio(statistics.median(st)), s + ", median over the queries that read steps")


# ---------------------------------------------------------------- X1: L3 over L2 query time
def sec_x1(m, c):
    for e in c.engines:
        if (e, "L3") not in c.base:
            continue
        have = {}
        for q in c.queries:
            r = ratio_or_na(c, (e, "L3", None, "s100", q), (e, "L2", None, "s100", q))
            m.add("xOneRatio%s%s" % (g.word(e), g.word(q)), g.fmt_ratio(r), "agg.json: %s L3 over L2 median, %s, s100" % (e, q))
            if r is not None:
                have[q] = r
        mx = max(have, key=have.get)
        w = g.word(e)
        s = "agg.json: %s L3 over L2 median at s100" % e
        m.add("xOneFaster" + w, sum(r < 1 for r in have.values()), s + ", queries with ratio < 1")
        m.add("xOneN" + w, len(have), s + ", queries with both cells ok")
        m.add("xOneMedian" + w, g.fmt_ratio(statistics.median(have.values())), s + ", median over queries")
        m.add("xOneMax" + w, g.fmt_ratio(have[mx]), s + ", maximum")
        m.add("xOneMaxQuery" + w, mx, s + ", query of the maximum")


# ---------------------------------------------------------------- X3, X4: totals over the 19 queries
def total_s(c, e, l, v, scale="s100"):
    xs = [c.ms(e, l, v, scale, q) for q in c.queries if c.ok(e, l, v, scale, q)]
    return sum(xs) / 1000.0, len(xs)


def sec_x3_x4(m, c):
    for e, l, vs in (("parquet", "L2", (None, "snappy", "none")), ("clickhouse", "L2", (None, "zstd"))):
        for v in vs:
            t, n = total_s(c, e, l, v)
            m.add("xThreeTotal%s%sS" % (g.word(e), g.word(v) if v else "Base"), g.fmt_ms(t), "agg.json: sum of %d medians (s), %s %s %s, s100" % (n, e, l, v or "base"))
    for v in (None, "gin"):
        t, n = total_s(c, "postgres", "L1", v)
        m.add("xFourTotal%sS" % (g.word(v) if v else "Base"), g.fmt_ms(t), "agg.json: sum of %d medians (s), postgres L1 %s, s100" % (n, v or "base"))
    js = [c.ms("jsonl_zstd", "L1", None, "s100", q) / 1000.0 for q in c.queries if c.ok("jsonl_zstd", "L1", None, "s100", q)]
    m.add("jsonlMinS", g.fmt_ms(min(js)), "agg.json: jsonl_zstd L1 s100, smallest median over queries, seconds")
    m.add("jsonlMaxS", g.fmt_ms(max(js)), "agg.json: jsonl_zstd L1 s100, largest median over queries, seconds")
    for (e, l, v, sc) in sorted({(k[0], k[1], k[2], k[3]) for k in c.D if k[2] and k[3] == "s100"}):
        pairs = [(c.ms(e, l, v, sc, q), c.ms(e, l, None, sc, q)) for q in c.queries if c.ok(e, l, v, sc, q) and c.ok(e, l, None, sc, q)]
        m.add("varQuery%s%s%sTotalRatio" % (g.word(e), g.word(l), g.word(v)), g.fmt_ratio(sum(x for x, _ in pairs) / sum(y for _, y in pairs)),
              "agg.json: sum over queries of variant medians over base medians, %s %s %s, s100" % (e, l, v))
    rs = [c.ms("postgres", "L1", "gin", "s100", q) / c.ms("postgres", "L1", None, "s100", q) for q in c.queries]
    m.add("xFourRatioMin", g.fmt_ratio(min(rs)), "agg.json: postgres L1 gin over base, minimum over queries, s100")
    m.add("xFourRatioMax", g.fmt_ratio(max(rs)), "agg.json: postgres L1 gin over base, maximum over queries, s100")
    m.add("xFourFaster", sum(r < 1 for r in rs), "agg.json: postgres L1 gin over base, queries with ratio < 1, s100")


# ---------------------------------------------------------------- cells lost at x4 (and at other scales)
def sec_x4_lost(m, c):
    tot = {"timeout": 0, "error": 0}
    for (e, l) in c.base:
        for st in ("timeout", "error"):
            qs = [q for q in c.queries if (e, l, None, "x4", q) in c.D and c.D[(e, l, None, "x4", q)]["status"] == st]
            tot[st] += len(qs)
            m.add("lostXFour%s%s%s" % (g.word(e), g.word(l), g.word(st)), len(qs), "agg.json: %s %s x4 cells with status %s" % (e, l, st))
            m.add("lostXFour%s%s%sList" % (g.word(e), g.word(l), g.word(st)), ", ".join(qs) if qs else "none", "agg.json: %s %s x4 queries with status %s" % (e, l, st))
    m.add("lostXFourTimeoutTotal", tot["timeout"], "agg.json: x4 cells with status timeout")
    m.add("lostXFourErrorTotal", tot["error"], "agg.json: x4 cells with status error")
    other = [r for r in c.D.values() if r["status"] in ("timeout", "error") and r["scale"] != "x4"]
    m.add("lostOutsideXFour", len(other), "agg.json: cells with status timeout or error at s001, s010, s100")
    m.add("lostOutsideXFourList", ", ".join(g.tex_escape("%s %s %s %s%s" % (r["engine"], r["layout"], r["scale"], r["query"], "+" + r["variant"] if r["variant"] else "")) for r in other) or "none",
          "agg.json: cells with status timeout or error at s001, s010, s100")
    for e in c.engines:
        if (e, "L2") not in c.base:
            continue
        rs = [r for r in (ratio_or_na(c, (e, "L2", None, "x4", q), (e, "L2", None, "s100", q)) for q in c.queries) if r is not None]
        w = g.word(e)
        s = "agg.json: %s L2 x4 over s100 median" % e
        m.add("growthXFourMedian" + w, g.fmt_ratio(statistics.median(rs)), s + ", median over queries")
        m.add("growthXFourMin" + w, g.fmt_ratio(min(rs)), s + ", minimum")
        m.add("growthXFourMax" + w, g.fmt_ratio(max(rs)), s + ", maximum")
        m.add("growthXFourN" + w, len(rs), s + ", queries with both cells ok")
        byq = {q: r for q, r in ((q, ratio_or_na(c, (e, "L2", None, "x4", q), (e, "L2", None, "s100", q))) for q in c.queries) if r is not None}
        mxq = max(byq, key=byq.get)
        m.add("growthXFourMaxQuery" + w, mxq, s + ", query of the maximum")
        m.add("growthXFourGeTen" + w, sum(r >= 10 for r in byq.values()), s + ", queries with ratio >= 10")
        m.add("growthXFourGeTenList" + w, ", ".join(q for q in c.queries if q in byq and byq[q] >= 10) or "none", s + ", queries with ratio >= 10")


# ---------------------------------------------------------------- cold over warm, peak RSS
def sec_cold_rss(m, c):
    for e in c.engines:
        l = "L2" if (e, "L2") in c.base else "L1"
        rs = {q: c.D[(e, l, None, "s100", q)]["cold_ms"] / c.D[(e, l, None, "s100", q)]["median_ms"]
              for q in c.queries if c.ok(e, l, None, "s100", q) and c.D[(e, l, None, "s100", q)]["cold_ms"] is not None}
        mx = max(rs, key=rs.get)
        w = g.word(e)
        s = "agg.json: %s %s s100 cold_ms over median_ms" % (e, l)
        m.add("coldMedian" + w, g.fmt_ratio(statistics.median(rs.values())), s + ", median over queries")
        m.add("coldMax" + w, g.fmt_ratio(rs[mx]), s + ", maximum")
        m.add("coldMaxQuery" + w, mx, s + ", query of the maximum")
        rss = [r["peak_rss_mb"] for k, r in c.D.items() if k[0] == e and k[2] is None and k[3] == "s100" and r["peak_rss_mb"] is not None]
        m.add("rssMax%sGiB" % w, fmt_gib_from_mib(max(rss)), "agg.json: %s base s100, maximum of peak_rss_mb (MiB) over layouts and queries" % e)


# ---------------------------------------------------------------- timing JSONL: protocol, errors, interference, load times
def sec_timing(m, c, rows):
    env = [r for r in rows if r.get("record") == "env"][0]
    s = "timing_registered.jsonl:env."
    m.add("cfgTimeoutS", env["timeout_s"], s + "timeout_s")
    m.add("cfgWarm", env["warm"], s + "warm")
    m.add("cfgTimed", env["timed"], s + "timed")
    m.add("cfgCores", len(env["cores"]), s + "cores (count)")
    m.add("cfgCoreList", ",".join(str(x) for x in env["cores"]), s + "cores")
    cfg = env["engine_settings_configured"]
    m.add("cfgThreads", cfg["threads"], s + "engine_settings_configured.threads")
    m.add("cfgDuckdbMemory", cfg["duckdb_memory_limit"], s + "engine_settings_configured.duckdb_memory_limit")
    m.add("cfgChQueryGiB", g.fmt_fixed(g._dec(cfg["clickhouse_max_server_memory_usage_query"]) / g.Decimal(2 ** 30), 0), s + "engine_settings_configured.clickhouse_max_server_memory_usage_query")
    m.add("cfgChLoadGiB", g.fmt_fixed(g._dec(cfg["clickhouse_max_server_memory_usage_load"]) / g.Decimal(2 ** 30), 0), s + "engine_settings_configured.clickhouse_max_server_memory_usage_load")
    m.add("cfgPgSharedBuffers", cfg["postgres_shared_buffers"], s + "engine_settings_configured.postgres_shared_buffers")
    m.add("cfgPgEffectiveCache", cfg["postgres_effective_cache_size"], s + "engine_settings_configured.postgres_effective_cache_size")
    m.add("cfgPgWorkMem", cfg["postgres_work_mem"], s + "engine_settings_configured.postgres_work_mem")
    m.add("cfgSqliteCacheGiB", g.fmt_fixed(g._dec(cfg["sqlite_cache_size_kib"]) / g.Decimal(2 ** 20), 0), s + "engine_settings_configured.sqlite_cache_size_kib")
    m.add("cfgMaxForeignCpu", g.fmt_fixed(env["max_foreign_cpu_cores"], 0), s + "max_foreign_cpu_cores")
    m.add("cfgMaxForeignIo", g.fmt_fixed(env["max_foreign_io_mbps"], 0), s + "max_foreign_io_mbps")
    m.add("cfgLoadLimit", env["load_limit"], s + "load_limit")
    m.add("cfgHostMaxRssGB", g.fmt_fixed(float(env["hostguard_env"]["HOSTGUARD_MAX_RSS_GB"]), 0), s + "hostguard_env.HOSTGUARD_MAX_RSS_GB")
    m.add("cfgReplicas", ", ".join(sorted({str(v) for v in env["k"].values()})), s + "k (distinct values)")
    m.add("cfgPython", env["python"], s + "python")
    m.add("cfgHarnessCommit", env["git"]["commit"][:7], s + "git.commit")
    m.add("cfgPreregCommit", env["prereg_merged"][:7], s + "prereg_merged")
    m.add("cfgCodeId", env["a0"]["code_id"][:12], s + "a0.code_id")
    versions = {}
    for r in rows:
        if r.get("record") == "query":
            versions[r["engine"]] = r["engine_version"]
    for e, v in sorted(versions.items()):
        m.add("ver" + g.word(e), g.tex_escape(v), "timing_registered.jsonl:query.engine_version of %s" % e)
    # error texts of the lost cells
    errs = [r for r in rows if r.get("record") == "query" and r.get("status") == "error"]
    mem = [r for r in errs if "memory limit exceeded" in str(r.get("error"))]
    m.add("errRecords", len(errs), "timing_registered.jsonl: query records with status error")
    m.add("errMemoryLimit", len(mem), "timing_registered.jsonl: error records whose text contains 'memory limit exceeded'")
    m.add("errMemoryLimitEngines", ", ".join(sorted({r["engine"] + " " + r["layout"] for r in mem})), "timing_registered.jsonl: engines and layouts of those records")
    if mem and all("code: 241" in r["error"] for r in mem):
        m.add("errMemoryLimitCode", "241", "timing_registered.jsonl: ClickHouse exception code in the error text of those records")
    # interference: invalid first attempt and flagged rerun
    inv = [r for r in rows if r.get("record") == "block_invalid"]
    fl = [r for r in rows if r.get("record") == "block_flagged"]
    rx = re.compile(r"foreign CPU on NUMA node 0 ([0-9.]+) cores > ([0-9.]+) cores")
    if inv and fl:
        a = rx.search(inv[0]["reasons"][0])
        b = rx.search(fl[0]["reasons"][0])
        m.add("flagFirstCores", a.group(1), "timing_registered.jsonl:block_invalid.reasons (foreign CPU, first attempt)")
        m.add("flagSecondCores", b.group(1), "timing_registered.jsonl:block_flagged.reasons (foreign CPU, rerun)")
        m.add("flagLimitCores", g.fmt_fixed(a.group(2), 0), "timing_registered.jsonl:block_invalid.reasons (limit)")
        m.add("flagBlock", g.tex_escape("%s %s+%s %s" % (fl[0]["engine"], fl[0]["layout"], fl[0]["variant"], fl[0]["scale"])), "timing_registered.jsonl:block_flagged")
        m.add("flagAttempts", max(r["attempt"] for r in fl), "timing_registered.jsonl:block_flagged.attempt")
    # load seconds and size of the registered blocks (final attempt, phase before)
    last = {}
    for r in rows:
        if r.get("record") == "block" and r.get("phase") == "before":
            k = (r["engine"], r["layout"], r["variant"], r["scale"])
            if k not in last or r["attempt"] >= last[k]["attempt"]:
                last[k] = r
    for (e, l, v, sc), r in sorted(last.items(), key=lambda kv: tuple(str(x) for x in kv[0])):
        if sc == "x4" and v is None and r.get("size_bytes"):
            m.add("szXFour%s%sGB" % (g.word(e), g.word(l)), g.fmt_gb(r["size_bytes"]), "timing_registered.jsonl:block[%s/%s/base/x4].size_bytes" % (e, l))
        if sc != "s100":
            continue
        base = "ld" + g.word(e) + g.word(l) + (g.word(v) if v else "")
        ls = r.get("load_seconds")
        m.add(base + "Seconds", "n/a" if ls is None else fmt_s(ls), "timing_registered.jsonl:block[%s/%s/%s/s100].load_seconds" % (e, l, v or "-"))
        if v and e != "parquet":
            b = last[(e, l, None, sc)]
            m.add("varSize%s%s%sGB" % (g.word(e), g.word(l), g.word(v)), g.fmt_gb(r["size_bytes"]), "timing_registered.jsonl:block[%s/%s/%s/s100].size_bytes" % (e, l, v))
            m.add("varSize%s%s%sBaseGB" % (g.word(e), g.word(l), g.word(v)), g.fmt_gb(b["size_bytes"]), "timing_registered.jsonl:block[%s/%s/base/s100].size_bytes" % (e, l))
            m.add("varSize%s%s%sChangePct" % (g.word(e), g.word(l), g.word(v)), g.fmt_pct((g._dec(r["size_bytes"]) / g._dec(b["size_bytes"]) - 1) * 100),
                  "timing_registered.jsonl: size_bytes of variant over base, minus one, in percent")
            if r.get("load_seconds") is not None and b.get("load_seconds") is not None:
                m.add("varLoad%s%s%sRatio" % (g.word(e), g.word(l), g.word(v)), g.fmt_ratio(r["load_seconds"] / b["load_seconds"]), "timing_registered.jsonl: load_seconds of variant over base")


# ---------------------------------------------------------------- sources, scales, sizes
def sec_sources(m, st):
    tot = {"runs": 0, "steps": 0, "tool_calls": 0, "text_bytes": 0, "message": 0, "observation": 0, "tool_call": 0}
    for name, d in sorted(st.items()):
        w = "src" + g.word(name)
        s = "source_stats.json:%s." % name
        m.add(w + "Runs", fmt_int(d["runs"]), s + "runs")
        m.add(w + "Steps", fmt_int(d["steps"]), s + "steps")
        m.add(w + "TextGB", g.fmt_fixed(g._dec(d["text_bytes"]) / g.Decimal(10 ** 9), 2), s + "text_bytes in GB")
        tot["runs"] += d["runs"]
        tot["steps"] += d["steps"]
        tot["text_bytes"] += d["text_bytes"]
        for k in ("message", "observation", "tool_call"):
            tot[k] += d["kinds"].get(k, 0)
    s = "source_stats.json: sum over the sources of "
    m.add("corpusSources", len(st), "source_stats.json: number of sources")
    m.add("corpusRuns", fmt_int(tot["runs"]), s + "runs")
    m.add("corpusSteps", fmt_int(tot["steps"]), s + "steps")
    m.add("corpusTextGB", g.fmt_fixed(g._dec(tot["text_bytes"]) / g.Decimal(10 ** 9), 2), s + "text_bytes in GB")
    m.add("corpusMessages", fmt_int(tot["message"]), s + "kinds.message")
    m.add("corpusObservations", fmt_int(tot["observation"]), s + "kinds.observation")
    m.add("corpusToolCalls", fmt_int(tot["tool_call"]), s + "kinds.tool_call")


def sec_manifests(m, mans):
    for d in mans:
        w = "scale" + g.word(d["name"])
        s = "manifest_%s.json:" % d["name"]
        m.add(w + "Runs", fmt_int(d["runs"]), s + "runs")
        m.add(w + "Steps", fmt_int(d["steps"]), s + "steps")
        m.add(w + "ParquetGB", g.fmt_gb(d["bytes"]), s + "bytes")
        m.add(w + "Replicas", d["replicas"], s + "replicas")
        m.add(w + "Percent", g.fmt_fixed(g._dec(d["fraction"]) * 100, 0), s + "fraction")
        if d["name"] == "s100":
            m.add("devRuns", fmt_int(d["excluded_runs"]), s + "excluded_runs")
            for name, sd in sorted(d["sources"].items()):
                m.add("sHundredSrc%sRuns" % g.word(name), fmt_int(sd["runs"]), s + "sources.%s.runs" % name)
                m.add("sHundredSrc%sSteps" % g.word(name), fmt_int(sd["steps"]), s + "sources.%s.steps" % name)


def sec_sizes(m, sizes):
    eng = [r for r in sizes if r.get("record") == "engine"]
    for r in eng:
        w = "sz" + g.word(r["engine"]) + g.word(r["layout"])
        m.add(w + "GB", g.fmt_gb(r["size_bytes"]), "sizes_s100.jsonl: engine=%s layout=%s size_bytes" % (r["engine"], r["layout"]))
        if r.get("load_seconds"):
            m.add("szLoad" + g.word(r["engine"]) + g.word(r["layout"]) + "Seconds", fmt_s(r["load_seconds"]), "sizes_s100.jsonl: engine=%s layout=%s load_seconds (pre-registration, other tenants present)" % (r["engine"], r["layout"]))
    prep = [r for r in sizes if r.get("record") == "prep"][0]["files"]
    s = "sizes_s100.jsonl:prep.files."
    m.add("prepRunRows", fmt_int(prep["runs"]["rows"]), s + "runs.rows")
    m.add("prepStepRows", fmt_int(prep["steps_l2"]["rows"]), s + "steps_l2.rows")
    m.add("prepBlobRows", fmt_int(prep["blobs"]["rows"]), s + "blobs.rows")
    m.add("prepBlobSharePct", g.fmt_pct(g._dec(prep["blobs"]["rows"]) / g._dec(prep["steps_l3"]["rows"]) * 100), s + "blobs.rows over steps_l3.rows, percent")
    m.add("prepRunsMB", g.fmt_fixed(g._dec(prep["runs"]["bytes"]) / g.Decimal(10 ** 6), 1), s + "runs.bytes in MB")
    m.add("prepStepsLTwoGB", g.fmt_gb(prep["steps_l2"]["bytes"]), s + "steps_l2.bytes")
    m.add("prepStepsLThreeGB", g.fmt_gb(prep["steps_l3"]["bytes"]), s + "steps_l3.bytes")
    m.add("prepBlobsGB", g.fmt_gb(prep["blobs"]["bytes"]), s + "blobs.bytes")
    m.add("prepNestedGB", g.fmt_gb(prep["nested"]["bytes"]), s + "nested.bytes")
