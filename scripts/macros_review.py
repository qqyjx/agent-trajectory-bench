"""Macros that answer the review ledger rows R02, R05, R07, R09, R14, R16 and R20 (review/findings.md).

Called by scripts/macros_extra.py after the other sections. Every macro carries a source comment.
Inputs (a section is skipped when its input is absent):
  agg, pred   results/v1/agg.json, results/v1/predictions.json (always present)
  timing      results/v1/timing_registered.jsonl (env, block and query records)
  manifests   results/3090/manifest_{s001,s010,s100,x4}.json
  sizes       results/3090/sizes_s100.jsonl
  t1          results/t1/t1_readout.json
  prereg      docs/prereg/PREREG_V1.md   (CPU model)
  infra       docs/infra/INFRA_3090.md   (rotational disk)
Rounding: every value is formatted once from the raw value (see gen_macros.py). No value is typed in.
R13 (peak RSS per engine) needs no new macro: \\rssMaxEngineGiB of macros_extra.py is the maximum of peak_rss_mb over the
base blocks at s100, all layouts and queries, which is the quantity asked for.
"""
from __future__ import annotations

import hashlib
import json
import re
import statistics

import gen_macros as g
import predictions as pr

TWO20 = g.Decimal(2 ** 20)
FAST_MS = 10          # R07: "cells with a median below 10 ms"
COL = ("duckdb", "clickhouse")
RQ3_BLOCKS = (("duckdb", "L2"), ("clickhouse", "L2"), ("parquet", "L2"), ("postgres", "L2"), ("sqlite", "L2"), ("jsonl_zstd", "L1"))


def sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def load_jsonl(path):
    return [json.loads(line) for line in open(path) if line.strip()]


def add_all(m, c, agg, pred, extra):
    """`c`: macros_extra.Cells. Returns the header lines for the extra inputs."""
    header = []
    sec_dispersion(m, agg)
    sec_worst_case(m, c, pred)
    sec_scale_dependence(m, agg, pred)
    sec_rq3(m, c)
    if extra.get("manifests"):
        sec_growth(m, pred, [json.load(open(p)) for p in extra["manifests"]])
    if extra.get("timing"):
        rows = load_jsonl(extra["timing"])
        sec_x4_io(m, c, rows, load_jsonl(extra["sizes"]) if extra.get("sizes") else None)
        sec_host(m, rows, extra.get("prereg"), extra.get("infra"))
    if extra.get("t1"):
        sec_t1(m, json.load(open(extra["t1"])))
        header.append("%% extra inputs: t1_readout.json sha256 %s" % sha(extra["t1"]))
    for k in ("prereg", "infra"):
        if extra.get(k):
            header.append("%% extra inputs: %s sha256 %s" % (extra[k].replace("\\", "/").split("/")[-1], sha(extra[k])))
    return header


def mib_to_unit(mib, unit_bytes, places):
    """disk_read_mb is MiB (harness/bench/timing.py: sectors * 512 / 2**20); shown in 10**6 or 10**9 bytes."""
    return g.fmt_fixed(g._dec(mib) * TWO20 / g.Decimal(unit_bytes), places)


# ---------------------------------------------------------------- R07: dispersion of the timed runs
def dispersion_cells(agg):
    """Cells with 5 timed runs, all ok: agg.json holds min_ms, max_ms and median_ms of exactly those runs."""
    return [r for r in agg if r["status"] == "ok" and r["n_timed"] == 5]


def sec_dispersion(m, agg):
    cells = dispersion_cells(agg)
    s = "agg.json: cells with status ok and n_timed 5; max_ms over min_ms of the timed runs"
    sets = (("disp", cells, "all such cells"),
            ("dispFast", [r for r in cells if r["median_ms"] < FAST_MS], "such cells with median_ms below %d" % FAST_MS))
    for p, rs, what in sets:
        rat = [r["max_ms"] / r["min_ms"] for r in rs]
        m.add(p + "Cells", len(rs), s + ", number of " + what)
        m.add(p + "MedianMaxMin", g.fmt_ratio(statistics.median(rat)), s + ", median over " + what)
        m.add(p + "NAboveOnePointFive", sum(x > 1.5 for x in rat), s + ", " + what + " with ratio > 1.5")
        m.add(p + "NAboveTwo", sum(x > 2 for x in rat), s + ", " + what + " with ratio > 2")
    base = [r for r in cells if r["variant"] is None and r["scale"] == "s100"]
    m.add("dispBaseSHundredCells", len(base), s + ", base blocks (variant none) at s100")
    m.add("dispBaseSHundredNAboveTwo", sum(r["max_ms"] / r["min_ms"] > 2 for r in base), s + ", base blocks at s100 with ratio > 2")


# ---------------------------------------------------------------- R07: worst case of the P1, P7 and P6 units
def cell_of(c, name):
    e, l, sc, q = name.split("/")
    return c.D[(e, l, None, sc, q)]


def worst_case(c, num_name, den_name, kind):
    """kind "ge": minimum timed run of the numerator cell over the maximum of the denominator cell (P1, P7).
    kind "le": maximum timed run of the numerator cell over the minimum of the denominator cell (P6)."""
    a, b = cell_of(c, num_name), cell_of(c, den_name)
    if a["status"] != "ok" or b["status"] != "ok" or a["n_timed"] != 5 or b["n_timed"] != 5:
        return None
    return a["min_ms"] / b["max_ms"] if kind == "ge" else a["max_ms"] / b["min_ms"]


def sec_worst_case(m, c, pred):
    P = pred["predictions"]
    for pid, name in (("P1", "pOne"), ("P7", "pSeven")):
        tr = [u for u in P[pid]["units"] if u["result"] == "true"]
        w = {}
        for u in tr:
            x = worst_case(c, u["num"]["cell"], u["den"]["cell"], "ge")
            if x is not None:
                w[u["unit"]] = x
                # the unit's registered ratio is the ratio of the two medians of these cells
                assert u["num"]["ms"] == cell_of(c, u["num"]["cell"])["median_ms"] and u["den"]["ms"] == cell_of(c, u["den"]["cell"])["median_ms"]
        lo = min(w, key=w.get)
        s = "predictions.json:predictions.%s.units[result=true] with agg.json min_ms of the row cell (num.cell) over max_ms of the column cell (den.cell)" % pid
        m.add("worst%sNUnits" % g.word(pid), len(tr), "predictions.json:predictions.%s.units, result true" % pid)
        m.add("worst%sNWithRuns" % g.word(pid), len(w), s + ", units whose two cells are ok with 5 timed runs")
        m.add("worst%sMinRatio" % g.word(pid), g.fmt_ratio(w[lo]), s + ", smallest ratio")
        m.add("worst%sMinUnit" % g.word(pid), lo, s + ", unit of the smallest ratio")
        m.add("worst%sNReachFive" % g.word(pid), sum(x >= 5 for x in w.values()), s + ", units with ratio >= 5")
    us = P["P6"]["pooled"]["units"]
    w = {}
    for u in us:
        x = worst_case(c, u["num"]["cell"], u["den"]["cell"], "le")
        if x is not None:
            w[u["unit"]] = x
    hi = max(w, key=w.get)
    s = "predictions.json:predictions.P6.pooled.units with agg.json max_ms of the s100 cell (num.cell) over min_ms of the s010 cell (den.cell)"
    m.add("worstPSixNPairs", len(us), "predictions.json:predictions.P6.pooled.units")
    m.add("worstPSixNWithRuns", len(w), s + ", pairs whose two cells are ok with 5 timed runs")
    m.add("worstPSixNAtMostTwelve", sum(x <= 12 for x in w.values()), s + ", pairs with ratio <= 12")
    m.add("worstPSixMaxRatio", g.fmt_ratio(w[hi]), s + ", largest ratio")
    m.add("worstPSixMaxUnit", g.tex_escape(hi), s + ", pair of the largest ratio")


# ---------------------------------------------------------------- R16: P1 and P7 at s001 and s010
def units_at(cells, queries, scale):
    """The registered unit definition of scripts/predictions.py (_col_vs_row), at another scale. Nothing else changes."""
    units = []
    for q in queries:
        row, _ = cells.best([(e, "L2") for e in pr.ROW_ENGINES], scale, q)
        col, _ = cells.best([(e, "L2") for e in pr.COL_ENGINES], scale, q)
        units.append(pr._unit(q, row, col, "ge", 5))
    return units


def sec_scale_dependence(m, agg, pred):
    cells = pr.Cells(agg, pred["policy"])
    for pid, name, qs in (("P1", "pOne", pr.Q_COL), ("P7", "pSeven", pr.Q_H)):
        reg = pred["predictions"][pid]
        for sc in ("s001", "s010", "s100"):
            us = units_at(cells, qs, sc)
            nt = sum(u["result"] == "true" for u in us)
            if sc == "s100":  # the function must reproduce the registered judgment
                assert [u["result"] for u in us] == [u["result"] for u in reg["units"]] and nt == reg["n_true"]
            s = "agg.json: unit definition of scripts/predictions.py %s under the policy of predictions.json, applied at %s" % (pid, sc)
            m.add("scaleDep%s%sNTrue" % (g.word(pid), g.word(sc)), nt, s + ", units with result true")
            m.add("scaleDep%s%sNUnits" % (g.word(pid), g.word(sc)), len(us), s + ", number of units")
            m.add("scaleDep%s%sNUndetermined" % (g.word(pid), g.word(sc)), sum(u["result"] == "undetermined" for u in us), s + ", units with result undetermined")


# ---------------------------------------------------------------- R09: growth of the data against growth of the time (P6)
def sec_growth(m, pred, mans):
    d = {x["name"]: x for x in mans}
    r = d["s100"]["steps"] / d["s010"]["steps"]
    us = pred["predictions"]["P6"]["pooled"]["units"]
    m.add("pSixStepRatio", g.fmt_ratio(r), "manifest_s100.json:steps over manifest_s010.json:steps")
    m.add("pSixNBelowStepRatio", sum(u["ratio"] is not None and u["ratio"] < r for u in us),
          "predictions.json:predictions.P6.pooled.units[*].ratio below manifest_s100.json:steps over manifest_s010.json:steps")
    m.add("pSixNPairs", len(us), "predictions.json:predictions.P6.pooled.units")


# ---------------------------------------------------------------- R20: RQ3, total query time at s100
def sec_rq3(m, c):
    for e, l in RQ3_BLOCKS:
        ok = [c.ms(e, l, None, "s100", q) for q in c.queries if c.ok(e, l, None, "s100", q)]
        p = "rqThreeSum" + g.word(e) + g.word(l)
        s = "agg.json: %s %s s100, sum of the median_ms of the cells with status ok" % (e, l)
        m.add(p + "S", g.fmt_fixed(g._dec(sum(ok)) / g.Decimal(1000), 1), s + ", seconds")
        m.add(p + "NCells", len(ok), s)
        m.add(p + "NMissing", len(c.queries) - len(ok), "agg.json: %s %s s100, cells of the 19 queries without a value" % (e, l))
        m.add(p + "Complete", "yes" if len(ok) == len(c.queries) else "no", "agg.json: %s %s s100, all 19 cells have a value" % (e, l))


# ---------------------------------------------------------------- R05: I/O of the x4 cells of DuckDB L2
def timed_runs(rows, agg_by_key, key):
    """The timed query records of the final attempt of one cell, in run order."""
    e, l, v, sc, q = key
    att = agg_by_key[key]["attempt"]
    rs = [r for r in rows if r.get("record") == "query" and (r["engine"], r["layout"], r["variant"], r["scale"], r["query_id"]) == (e, l, v, sc, q)
          and r["attempt"] == att and r["kind"] == "timed" and r["status"] == "ok"]
    rs.sort(key=lambda r: r["run_index"])
    if len(rs) != 5:
        raise SystemExit("cell %s has %d ok timed runs, expected 5" % (key, len(rs)))
    return rs


def ge_ten_queries(c, e):
    """Queries whose time at x4 is 10 times the time at s100 or more (the list of \\growthXFourGeTen<Engine>List)."""
    out = []
    for q in c.queries:
        if c.ok(e, "L2", None, "x4", q) and c.ok(e, "L2", None, "s100", q) and c.ms(e, "L2", None, "x4", q) / c.ms(e, "L2", None, "s100", q) >= 10:
            out.append(q)
    return out


def sec_x4_io(m, c, rows, sizes):
    agg_by_key = c.D
    qs = ge_ten_queries(c, "duckdb")
    for q in qs:
        w = g.word(q)
        for sc in ("x4", "s100"):
            rs = timed_runs(rows, agg_by_key, ("duckdb", "L2", None, sc, q))
            rd = [r["disk_read_mb"] for r in rs]
            if any(x is None for x in rd):
                raise SystemExit("disk_read_mb missing in duckdb L2 %s %s" % (sc, q))
            s = "timing_registered.jsonl:query[duckdb/L2/base/%s/%s,kind=timed]" % (sc, q)
            p = "ioDuckdbLTwo" + g.word(sc) + w
            if sc == "x4":
                m.add(p + "ReadGB", mib_to_unit(statistics.median(rd), 10 ** 9, 1), s + ".disk_read_mb, median of 5 runs, MiB shown in 10^9 bytes")
                fr = [r["disk_io_ms"] / r["wall_ms"] for r in rs]
                m.add(p + "IoPct", g.fmt_fixed(g._dec(statistics.median(fr)) * 100, 0), s + ".disk_io_ms over wall_ms, median of the 5 per-run ratios, percent")
            else:
                m.add(p + "ReadMB", mib_to_unit(statistics.median(rd), 10 ** 6, 1), s + ".disk_read_mb, median of 5 runs, MiB shown in 10^6 bytes")
        rs = timed_runs(rows, agg_by_key, ("parquet", "L2", None, "x4", q))
        s = "timing_registered.jsonl:query[parquet/L2/base/x4/%s,kind=timed]" % q
        p = "ioParquetLTwoXFour" + w
        m.add(p + "ReadMB", mib_to_unit(statistics.median(r["disk_read_mb"] for r in rs), 10 ** 6, 1), s + ".disk_read_mb, median of 5 runs, MiB shown in 10^6 bytes")
        m.add(p + "Ms", g.fmt_ms(c.ms("parquet", "L2", None, "x4", q)), "agg.json: parquet L2 x4 %s median_ms" % q)
    if sizes is not None:
        by = {(r["engine"], r["layout"]): r for r in sizes if r.get("record") == "engine"}
        d, p = by[("duckdb", "L2")]["size_bytes"], by[("parquet", "L2")]["size_bytes"]
        m.add("szDuckdbOverParquetLTwoRatio", g.fmt_ratio(d / p), "sizes_s100.jsonl: duckdb L2 size_bytes over parquet L2 size_bytes (sources of szDuckdbLTwoGB and szParquetLTwoGB)")


# ---------------------------------------------------------------- R14: host
def final_blocks(rows, phase):
    """{(engine, layout, variant, scale): record} of the given phase, final attempt of each block (the attempt with an 'after' record)."""
    fin = {}
    for r in rows:
        if r.get("record") == "block" and r["phase"] == "after":
            k = (r["engine"], r["layout"], r["variant"], r["scale"])
            fin[k] = max(fin.get(k, 0), r["attempt"])
    out = {}
    for r in rows:
        if r.get("record") == "block" and r["phase"] == phase:
            k = (r["engine"], r["layout"], r["variant"], r["scale"])
            if fin.get(k) == r["attempt"]:
                out[k] = r
    return out


def find_line(path, pattern):
    for i, line in enumerate(open(path, encoding="utf-8"), 1):
        mt = re.search(pattern, line)
        if mt:
            return i, mt
    raise SystemExit("%s: no line matches %s" % (path, pattern))


def sec_host(m, rows, prereg, infra):
    env = [r for r in rows if r.get("record") == "env"][0]
    mt = re.fullmatch(r"Linux-(.+)-x86_64-with-glibc([0-9.]+)", env["platform"])
    if not mt:
        raise SystemExit("cannot read the env platform string %r" % env["platform"])
    s = "timing_registered.jsonl:env."
    m.add("hostKernel", mt.group(1), s + "platform")
    m.add("hostGlibc", mt.group(2), s + "platform")
    m.add("hostName", env["host"], s + "host (host name, not a distribution name)")
    m.add("hostDiskDevice", env["disk_device"], s + "disk_device")
    if infra:
        i, mm = find_line(infra, r"`/dev/(\w+)` 是旋转盘\(`rotational=1`\)")
        if mm.group(1) != env["disk_device"]:
            raise SystemExit("INFRA_3090.md names /dev/%s, the env record names %s" % (mm.group(1), env["disk_device"]))
        m.add("hostDiskRotational", "yes", "docs/infra/INFRA_3090.md:%d (/dev/%s, rotational=1)" % (i, mm.group(1)))
    if prereg:
        i, mm = find_line(prereg, r"Xeon Gold \d+\w*")
        m.add("hostCpuModel", mm.group(0), "docs/prereg/PREREG_V1.md:%d (typed in the registration, not in a result record)" % i)
    before = final_blocks(rows, "before")
    after = final_blocks(rows, "after")
    ram = {sum(v["numa_before"][n]["MemFree_kb"] + v["numa_before"][n]["MemUsed_kb"] for n in v["numa_before"]) for v in before.values()}
    node0 = {v["numa_before"]["node0"]["MemFree_kb"] + v["numa_before"]["node0"]["MemUsed_kb"] for v in before.values()}
    if len(ram) != 1 or len(node0) != 1:
        raise SystemExit("memory totals differ between block records: %s %s" % (ram, node0))
    sr = "timing_registered.jsonl:block[phase=before].numa_before.node*.MemFree_kb + MemUsed_kb (same in every block record)"
    m.add("hostRamGiB", g.fmt_fixed(g._dec(ram.pop()) / g.Decimal(2 ** 20), 1), sr + ", summed over the nodes, KiB shown in GiB")
    m.add("hostRamNodeZeroGiB", g.fmt_fixed(g._dec(node0.pop()) / g.Decimal(2 ** 20), 1), sr + ", node0 only, KiB shown in GiB")
    m.add("hostNBlocks", len(before), "timing_registered.jsonl: blocks, final attempt of each")
    l1 = [v["load1"] for v in before.values()]
    s = "timing_registered.jsonl:block[phase=before,final attempt].load1 (1-minute load at block start)"
    m.add("hostLoadOneMedian", g.fmt_fixed(statistics.median(l1), 2), s + ", median over blocks")
    m.add("hostLoadOneMax", g.fmt_fixed(max(l1), 2), s + ", maximum over blocks")
    fc = [v["foreign_cpu_cores_node0"] for v in after.values()]
    s = "timing_registered.jsonl:block[phase=after,final attempt].foreign_cpu_cores_node0 (block average, not the value at block start)"
    m.add("hostForeignCpuMedian", g.fmt_fixed(statistics.median(fc), 2), s + ", median over blocks, cores")
    m.add("hostForeignCpuMax", g.fmt_fixed(max(fc), 2), s + ", maximum over blocks, cores")


# ---------------------------------------------------------------- R02: check T1 (same names and values as results/t1/t1_macros.tex)
def sec_t1(m, out):
    f = "results/t1/t1_readout.json:"
    for u in out["units"]:
        base = "tOne" + g.word(u["prediction"]) + g.word(u["unit"])
        s = f + "units[prediction=%s,unit=%s]." % (u["prediction"], u["unit"])
        m.add(base + "NumMs", g.fmt_ms(u["num_ms"]), s + "num_ms")
        m.add(base + "RegisteredRatio", g.fmt_ratio(u["registered_ratio"]), s + "registered_ratio")
        for k in ("3", "1"):
            r = u["k" + k]
            kw = g.word("k" + k)
            m.add(base + kw + "Ms", g.fmt_ms(r["median_ms"]), s + "k%s.median_ms" % k)
            m.add(base + kw + "Ratio", g.fmt_ratio(r["ratio"]), s + "k%s.ratio" % k)
            m.add(base + kw + "Status", r["status"].replace("_", " "), s + "k%s.status" % k)
            m.add(base + kw + "Met", "n/a" if r["ratio"] is None else ("yes" if r["met"] else "no"), s + "k%s.met" % k)
    for p in sorted(out["reading_k3"]):
        base = "tOne" + g.word(p)
        r, cnt = out["reading_k3"][p], out["counts_k1"][p]
        s, s1 = f + "reading_k3.%s." % p, f + "counts_k1.%s." % p
        m.add(base + "KThreeNMet", r["n_met"], s + "n_met")
        m.add(base + "KThreeNUnits", r["of"], s + "of")
        m.add(base + "KThreeNeed", "%d of %d" % (r["need"], r["of"]), s + "need, of")
        m.add(base + "KThreeNotRun", r["n_not_run"], s + "n_not_run")
        m.add(base + "KThreeNoResult", r["n_no_result"], s + "n_no_result")
        m.add(base + "KThreeReading", r["reading"].replace("_", " "), s + "reading")
        m.add(base + "KThreeReadingIfOpenMet", r["reading_if_open_met"].replace("_", " "), s + "reading_if_open_met")
        m.add(base + "KOneNMet", cnt["n_met"], s1 + "n_met")
        m.add(base + "KOneNUnits", cnt["of"], s1 + "of")
        m.add(base + "KOneNotRun", cnt["n_not_run"], s1 + "n_not_run")
    blocks = [b for k in sorted(out["blocks"]) for b in out["blocks"][k].values()]
    flagged = [b for b in blocks if b["flagged"]]
    m.add("tOneFlaggedBlocks", len(flagged), f + "blocks.*.*.flagged")
    m.add("tOneBlocks", len(blocks), f + "blocks.*.* (blocks of k=3 and k=1)")
    cores = [b["foreign_cpu_cores_node0"] for b in flagged]
    m.add("tOneFlaggedForeignCoresMin", g.fmt_fixed(min(cores), 2), f + "blocks.*.*.foreign_cpu_cores_node0, flagged blocks, minimum, cores")
    m.add("tOneFlaggedForeignCoresMax", g.fmt_fixed(max(cores), 2), f + "blocks.*.*.foreign_cpu_cores_node0, flagged blocks, maximum, cores")
