"""Tests of scripts/gen_macros.py on synthetic aggregates."""
import hashlib
import importlib.util
import json
import os
import re

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def _load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, "scripts", name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


gm = _load("gen_macros")
pr = _load("predictions")
from tests.test_predictions import POL, holds_all  # noqa: E402


@pytest.fixture
def files(tmp_path):
    w = holds_all()
    w.set("sqlite", "L1", "s100", "Q05", status="timeout")
    w.set("duckdb", "L2", "s100", "Q06", ms=50.0, flagged=True)
    agg = tmp_path / "agg.json"
    agg.write_text(json.dumps(w.agg(), sort_keys=True))
    sizes = os.path.join(ROOT, "results", "3090", "sizes_s100.jsonl")
    pred = tmp_path / "pred.json"
    pol = tmp_path / "pol.json"
    pol.write_text(json.dumps(POL))
    assert pr.main([str(agg), "--policy", str(pol), "--sizes", sizes, "--out", str(pred)]) == 0
    return agg, pred, tmp_path / "macros.tex"


def test_formats_round_once_from_the_raw_value():
    assert gm.fmt_ratio(2.675) == "2.67"            # the binary value is 2.67499...; no second rounding from 2.68
    assert gm.fmt_ratio(4.995) == "5.00"            # binary value 4.99500000000000010658...
    assert gm.fmt_ratio(4.9949999) == "4.99"
    assert gm.fmt_ratio(12) == "12.00"
    assert gm.fmt_ms(1234.5) == "1230" and gm.fmt_ms(0.123456) == "0.123" and gm.fmt_ms(99.95) == "100"
    assert gm.fmt_ms(600000.0) == "600000" and gm.fmt_ms(123456) == "123000"
    assert gm.fmt_pct(-29.84) == "-29.8" and gm.fmt_pct(0.05) == "0.1"
    assert gm.fmt_gb(26914598912) == "26.9" and gm.fmt_gb(None) == "n/a"
    assert gm.fmt_ratio(None) == "n/a"


def test_macro_names():
    assert gm.word("Q05") == "QZeroFive"
    assert gm.word("jsonl_zstd") == "JsonlZstd"
    assert gm.word("sqlite+fts/Q11") == "SqliteFtsQOneOne"
    assert gm.word("P1") == "POne"


def test_output_has_letter_only_names_and_expected_values(files):
    agg, pred, out = files
    text = gm.render(str(agg), str(pred))
    names = re.findall(r"\\newcommand\{\\([^}]*)\}", text)
    assert names and all(re.fullmatch(r"[A-Za-z]+", n) for n in names) and len(set(names)) == len(names)
    vals = dict(re.findall(r"\\newcommand\{\\([^}]*)\}\{([^}]*)\}", text))
    assert vals["verdictPOne"] == "holds" and vals["predPOneNTrue"] == "8" and vals["predPOneNeed"] == "6 of 8"
    assert vals["predPOneQZeroFiveRatio"] == "10.00" and vals["predPOneQZeroSixDenMs"] == "50.0"   # flagged cell is included under "include"
    assert vals["predPOneQZeroSixDenCell"] == "duckdb/L2/s100/Q06" and vals["blocksFlagged"] == "1"
    assert vals["sizeDuckdbLThreeChangePct"] == "-29.8" and vals["sizeNLThreeTwentySmaller"] == "2"
    assert vals["policyTimeout"] == "directional" and vals["cellsAllTimeout"] == "1"
    assert vals["blocksFlaggedList"] == "duckdb L2 s100"
    assert "\\newcommand{\\verdictPSeven}{holds}" in text


def test_verify_passes_then_fails_on_a_changed_byte(files):
    agg, pred, out = files
    assert gm.main([str(agg), str(pred), "--out", str(out)]) == 0
    first = out.read_bytes()
    assert gm.main([str(agg), str(pred), "--out", str(out), "--verify"]) == 0
    out.write_bytes(first.replace(b"{holds}", b"{fails}", 1))
    assert gm.main([str(agg), str(pred), "--out", str(out), "--verify"]) == 1          # must fail
    out.write_bytes(first)
    assert gm.main([str(agg), str(pred), "--out", str(out), "--verify"]) == 0
    gm.main([str(agg), str(pred), "--out", str(out)])
    assert out.read_bytes() == first and hashlib.sha256(first).hexdigest() == hashlib.sha256(out.read_bytes()).hexdigest()


def test_other_aggregate_is_rejected(files, tmp_path):
    agg, pred, out = files
    other = tmp_path / "other.json"
    rows = json.loads(agg.read_text())
    rows[0]["median_ms"] += 1
    other.write_text(json.dumps(rows))
    with pytest.raises(SystemExit, match="sha256"):
        gm.render(str(other), str(pred))


def test_missing_verdict_value_is_na_not_a_number(tmp_path):
    w = holds_all().drop("postgres", "L2", "s100", "Q11", variant="trgm").drop("duckdb", "L2", "s100", "Q05")
    w.drop("clickhouse", "L2", "s100", "Q05")
    agg = tmp_path / "a.json"
    agg.write_text(json.dumps(w.agg()))
    pol = tmp_path / "p.json"
    pol.write_text(json.dumps(POL))
    pred = tmp_path / "pr.json"
    pr.main([str(agg), "--policy", str(pol), "--out", str(pred)])
    vals = dict(re.findall(r"\\newcommand\{\\([^}]*)\}\{([^}]*)\}", gm.render(str(agg), str(pred))))
    assert vals["predPOneQZeroFiveRatio"] == "n/a" and vals["predPOneQZeroFiveDenMs"] == "n/a" and vals["predPFiveNUndetermined"] == "1"


def test_every_macro_has_a_source_comment_and_extras_are_stable(tmp_path):
    r = os.path.join(ROOT, "results")
    ex = {"timing": os.path.join(r, "v1", "timing_registered.jsonl"), "sources": os.path.join(ROOT, "docs", "infra", "source_stats.json"),
          "manifests": [os.path.join(r, "3090", "manifest_%s.json" % s) for s in ("s001", "s010", "s100", "x4")],
          "sizes": os.path.join(r, "3090", "sizes_s100.jsonl")}
    agg, pred = os.path.join(r, "v1", "agg.json"), os.path.join(r, "v1", "predictions.json")
    text = gm.render(agg, pred, ex)
    lines = [l for l in text.splitlines() if l.startswith("\\newcommand")]
    assert lines and all(re.search(r"\}\s*%\s*\S", l) for l in lines)
    assert text == gm.render(agg, pred, ex)
    vals = dict(re.findall(r"\\newcommand\{\\([^}]*)\}\{([^}]*)\}", text))
    assert vals["lostXFourTimeoutTotal"] == vals["cellsAllTimeout"] and vals["errMemoryLimit"] == vals["cellsAllError"]


# ---------------------------------------------------------------- review-ledger macros (scripts/macros_review.py), registered artefacts
R = os.path.join(ROOT, "results")


@pytest.fixture(scope="module")
def reg():
    ex = {"timing": os.path.join(R, "v1", "timing_registered.jsonl"), "sources": os.path.join(ROOT, "docs", "infra", "source_stats.json"),
          "manifests": [os.path.join(R, "3090", "manifest_%s.json" % s) for s in ("s001", "s010", "s100", "x4")],
          "sizes": os.path.join(R, "3090", "sizes_s100.jsonl"), "t1": os.path.join(R, "t1", "t1_readout.json"),
          "prereg": os.path.join(ROOT, "docs", "prereg", "PREREG_V1.md")}
    infra = os.path.join(ROOT, "docs", "infra", "INFRA_3090.md")
    if os.path.exists(infra):  # the replication package does not ship this file (see README); the host-disk macro is then absent
        ex["infra"] = infra
    text = gm.render(os.path.join(R, "v1", "agg.json"), os.path.join(R, "v1", "predictions.json"), ex)
    return text, dict(re.findall(r"\\newcommand\{\\([^}]*)\}\{([^}]*)\}", text))


def _macro_dict(path):
    return dict(re.findall(r"\\newcommand\{\\([^}]*)\}\{([^}]*)\}", open(path).read()))


def test_t1_macros_equal_the_t1_readout_file(reg):
    _, vals = reg
    t1 = _macro_dict(os.path.join(R, "t1", "t1_macros.tex"))
    assert len(t1) == 131 and all(vals.get(k) == v for k, v in t1.items())
    assert vals["tOneBlocks"] == "4" and vals["tOneFlaggedBlocks"] == "3"
    # must fail: a changed value in the readout gives a macro that differs from the file
    out = json.load(open(os.path.join(R, "t1", "t1_readout.json")))
    out["units"][0]["k3"]["ratio"] += 1
    m = gm.Macros()
    import macros_review  # scripts/ is on sys.path once the fixture has rendered
    macros_review.sec_t1(m, out)
    changed = {n: v for n, v, _ in m.items}
    assert changed["tOnePOneQZeroFiveKThreeRatio"] != t1["tOnePOneQZeroFiveKThreeRatio"]


def test_review_macros_agree_with_the_raw_timing_records(reg):
    _, vals = reg
    rows = [json.loads(l) for l in open(os.path.join(R, "v1", "timing_registered.jsonl")) if l.strip()]
    qs = [r for r in rows if r.get("record") == "query"]
    fin = {}
    for r in rows:
        if r.get("record") == "block" and r["phase"] == "after":
            k = (r["engine"], r["layout"], r["variant"], r["scale"])
            fin[k] = max(fin.get(k, 0), r["attempt"])
    cells = {}
    for r in qs:
        if r["attempt"] == fin[(r["engine"], r["layout"], r["variant"], r["scale"])] and r["kind"] == "timed":
            cells.setdefault((r["engine"], r["layout"], r["variant"], r["scale"], r["query_id"]), []).append(r)
    good = {k: [r["wall_ms"] for r in rs] for k, rs in cells.items() if len(rs) == 5 and all(r["status"] == "ok" for r in rs)}
    rat = sorted(max(v) / min(v) for v in good.values())
    assert vals["dispCells"] == str(len(good)) and vals["dispNAboveTwo"] == str(sum(x > 2 for x in rat))
    assert vals["dispBaseSHundredNAboveTwo"] == str(sum(max(v) / min(v) > 2 for k, v in good.items() if k[2] is None and k[3] == "s100"))
    # x4 I/O of DuckDB L2: the query list is the one of the growth macro; read volumes from the raw records
    qlist = vals["growthXFourGeTenListDuckdb"].split(", ")
    for q in qlist:
        mib = sorted(r["disk_read_mb"] for r in cells[("duckdb", "L2", None, "x4", q)])[2]
        name = "ioDuckdbLTwoXFour" + gm.word(q) + "ReadGB"
        assert vals[name] == gm.fmt_fixed(gm.Decimal(mib) * 2 ** 20 / 10 ** 9, 1)
    assert len([k for k in vals if re.fullmatch(r"ioDuckdbLTwoXFourQ[A-Za-z]+ReadGB", k)]) == len(qlist) == 6
    # peak RSS (R13): the existing macros are the maximum over the records of the base blocks at s100
    for e in ("duckdb", "clickhouse"):
        mx = max(r["peak_rss_mb"] for r in qs if r["engine"] == e and r["variant"] is None and r["scale"] == "s100"
                 and r["attempt"] == fin[(e, r["layout"], None, "s100")] and r["peak_rss_mb"] is not None)
        assert vals["rssMax%sGiB" % gm.word(e)] == gm.fmt_fixed(gm.Decimal(mx) / 1024, 1)
    # the scale-dependence function reproduces the registered count at s100
    assert vals["scaleDepPOneSOneZeroZeroNTrue"] == vals["predPOneNTrue"] and vals["scaleDepPSevenSOneZeroZeroNTrue"] == vals["predPSevenNTrue"]
    assert vals["worstPSixNAtMostTwelve"] == "15" and vals["worstPSixMaxUnit"] == "duckdb/Q07"


def test_host_macros_stop_when_a_source_line_is_missing(tmp_path):
    import macros_review
    p = tmp_path / "infra.md"
    p.write_text("no disk line here\n")
    with pytest.raises(SystemExit, match="no line matches"):
        macros_review.find_line(str(p), r"rotational=1")
