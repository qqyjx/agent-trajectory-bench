"""F10: block-level resume without duplicate records, and a readout that refuses duplicates and incomplete cells."""
import json
import os
import time

import pytest

from harness.bench import readout as ro
from harness.bench import timing
from harness.bench.timing import digest
from tests.test_timing import data_root  # noqa: F401  (fixture)


def cores():
    return ",".join(str(c) for c in sorted(os.sched_getaffinity(0))[:2])


def args(data_root, out, engines="duckdb/L2,sqlite/L2", extra=()):
    return ["--data-root", str(data_root), "--scales", "dev", "--out", str(out), "--cores", cores(), "--build",
            "--dev-split", str(data_root / "dev_split.json"), "--engines", engines, "--queries", "Q01,Q05", "--timed", "2",
            "--warm", "1", "--load-limit", "1000", *extra]


def recs(path):
    return [json.loads(l) for l in open(path)]


def query_keys(rows):
    return [(r["engine"], r["layout"], r.get("variant"), r["scale"], r["query_id"], r["round"], r.get("attempt"), r["run_index"])
            for r in rows if r["record"] == "query"]


def test_a_rerun_skips_finished_blocks_and_adds_no_duplicates(data_root, tmp_path, monkeypatch):
    monkeypatch.delenv("HOSTGUARD_EVENTS", raising=False)
    out = tmp_path / "r.jsonl"
    timing.main(args(data_root, out))
    first = recs(out)
    keys = query_keys(first)
    assert len(keys) == 2 * 2 * 4 and len(set(keys)) == len(keys)
    timing.main(args(data_root, out))
    second = recs(out)
    assert query_keys(second) == keys  # nothing was added
    assert [r["record"] for r in second].count("env") == 2 and second[-1]["resumed"] == 1
    ro.readout(str(out))  # no duplicate


def test_an_unfinished_block_is_rerun_whole_and_its_partial_records_are_set_aside(data_root, tmp_path, monkeypatch):
    monkeypatch.delenv("HOSTGUARD_EVENTS", raising=False)
    out = tmp_path / "u.jsonl"
    timing.main(args(data_root, out))
    rows = recs(out)
    n_done = len(query_keys(rows))
    # cut the file in the middle of the sqlite block: its after record and the last four query records are gone
    last_after = max(i for i, r in enumerate(rows) if r["record"] == "block" and r["phase"] == "after" and r["engine"] == "sqlite")
    cut = [r for i, r in enumerate(rows) if i != last_after]
    drop = [i for i, r in enumerate(cut) if r["record"] == "query" and r["engine"] == "sqlite"][-4:]
    cut = [r for i, r in enumerate(cut) if i not in drop]
    out.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in cut))
    timing.main(args(data_root, out))
    rows = recs(out)
    keys = query_keys(rows)
    assert len(keys) == n_done and len(set(keys)) == n_done, "no duplicates, no loss"
    assert os.path.exists(str(out) + ".discarded.jsonl")
    discarded = recs(str(out) + ".discarded.jsonl")
    assert {r["engine"] for r in discarded} == {"sqlite"} and any(r["record"] == "query" for r in discarded)
    assert sum(1 for r in rows if r["record"] == "block" and r["phase"] == "after" and r["status"] == "done") == 2
    ro.readout(str(out))


def test_a_block_killed_by_the_guard_is_retried_once_at_the_end(data_root, tmp_path, monkeypatch):
    out = tmp_path / "k.jsonl"
    ev = tmp_path / "events.jsonl"
    monkeypatch.setenv("HOSTGUARD_EVENTS", str(ev))
    timing.main(args(data_root, out))
    rows = recs(out)
    # the duckdb block (first) is "killed": no after record, a kill event after its start
    first_after = next(i for i, r in enumerate(rows) if r["record"] == "block" and r["phase"] == "after" and r["engine"] == "duckdb")
    rows = [r for i, r in enumerate(rows) if i != first_after]
    out.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))
    ev.write_text(json.dumps({"event": "kill", "reason": "group RSS 49.0 GB > 48.0 GB", "ts": time.time() + 5}) + "\n")
    timing.main(args(data_root, out))
    rows = recs(out)
    afters = [(r["engine"], r["attempt"], r["status"]) for r in rows if r["record"] == "block" and r["phase"] == "after"]
    assert afters[0] == ("sqlite", 1, "done")  # the sqlite block was finished before the kill
    assert ("duckdb", 1, "failed: killed by the host guard (memory ceiling)") in afters
    assert afters[-1] == ("duckdb", 2, "done")  # rerun once, at the end
    assert any(r["record"] == "hostguard_event" and r["event"] == "kill" for r in rows)
    agg = ro.readout(str(out))
    assert {x["attempt"] for x in agg if x["engine"] == "duckdb"} == {2}  # the readout uses the rerun
    assert len(query_keys(rows)) == len(set(query_keys(rows)))
    # a second kill of the same block gets no third attempt
    state = timing.schedule.scan_output(timing.schedule.read_records(str(out)))
    k = next(k for k in state if k.engine == "duckdb")
    assert [(a.n, a.status) for a in state[k]] == [(1, "failed: killed by the host guard (memory ceiling)"), (2, "done")]


def test_resume_refuses_a_run_that_differs_from_the_first(data_root, tmp_path, monkeypatch):
    monkeypatch.delenv("HOSTGUARD_EVENTS", raising=False)
    out = tmp_path / "d.jsonl"
    timing.main(args(data_root, out, engines="sqlite/L2"))
    with pytest.raises(SystemExit, match="cannot resume"):
        timing.main(args(data_root, out, engines="sqlite/L2") + ["--timed", "3"])


def test_a_block_that_waited_for_the_load_goes_to_the_end_of_the_plan(data_root, tmp_path, monkeypatch):
    monkeypatch.delenv("HOSTGUARD_EVENTS", raising=False)
    calls = []

    def wait(limit, poll=30, max_wait=7200):
        calls.append(1)
        return (7200, False) if len(calls) == 1 else (0, True)

    monkeypatch.setattr(timing, "wait_for_load", wait)
    out = tmp_path / "w.jsonl"
    timing.main(args(data_root, out))
    rows = recs(out)
    assert [r["status"][:8] for r in rows if r.get("phase") == "deferred"] == ["deferred"]
    order = [r["engine"] for r in rows if r["record"] == "block" and r["phase"] == "after"]
    assert order == ["sqlite", "duckdb"]  # duckdb waited and was moved behind sqlite; nothing was skipped
    assert len(query_keys(rows)) == 16


def test_readout_refuses_duplicates_incomplete_cells_and_wrong_digests(data_root, tmp_path, monkeypatch):
    monkeypatch.delenv("HOSTGUARD_EVENTS", raising=False)
    out = tmp_path / "o.jsonl"
    timing.main(args(data_root, out))
    rows = recs(out)
    good = ro.readout(str(out))
    assert len(good) == 4 and all(x["n_timed"] == 2 and x["status"] == "ok" for x in good)
    # duplicate record
    dup = tmp_path / "dup.jsonl"
    q = next(r for r in rows if r["record"] == "query")
    dup.write_text(out.read_text() + json.dumps(q, sort_keys=True) + "\n")
    with pytest.raises(SystemExit, match="duplicate"):
        ro.readout(str(dup))
    # incomplete: one timed run missing
    inc = tmp_path / "inc.jsonl"
    victim = next(r for r in rows if r["record"] == "query" and r["run_index"] == 3)
    inc.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows if r is not victim))
    with pytest.raises(SystemExit, match="incomplete"):
        ro.readout(str(inc))
    assert len(ro.readout(str(inc), allow_incomplete=True)) == 4
    # digests against a reference: right digest passes, a wrong one marks the cell
    ref = {"dev/Q01": next(r["digest"] for r in rows if r["record"] == "query" and r["query_id"] == "Q01"),
           "dev/Q05": next(r["digest"] for r in rows if r["record"] == "query" and r["query_id"] == "Q05")}
    assert all(x["status"] == "ok" for x in ro.readout(str(out), reference=ref))
    bad = dict(ref, **{"dev/Q05": digest([(0,)])})
    res = ro.readout(str(out), reference=bad)
    assert {x["status"] for x in res if x["query"] == "Q05"} == {"wrong_result"}
    assert all(x["median_ms"] is None for x in res if x["query"] == "Q05")
    assert all(x["status"] == "ok" for x in res if x["query"] == "Q01")


def test_registered_readout_needs_a_reference_and_forbids_incomplete(tmp_path):
    p = tmp_path / "x.jsonl"
    p.write_text(json.dumps({"record": "env", "prereg_merged": "abc", "warm": 1, "timed": 5, "plan": [], "queries": []}) + "\n")
    with pytest.raises(SystemExit, match="needs --reference"):
        ro.readout(str(p))
    with pytest.raises(SystemExit, match="not allowed"):
        ro.readout(str(p), reference={}, allow_incomplete=True)


def test_a_torn_last_line_is_set_aside_and_the_run_resumes(data_root, tmp_path, monkeypatch):
    """R2-4: a cut last record (power loss) must not make the output unreadable."""
    monkeypatch.delenv("HOSTGUARD_EVENTS", raising=False)
    out = tmp_path / "t.jsonl"
    timing.main(args(data_root, out))
    keys = query_keys(recs(out))
    text = out.read_text()
    out.write_text(text + '{"record": "query", "engine": "duckdb", "lay')  # cut in the middle of a write
    with pytest.raises(ValueError, match="not valid JSON"):
        timing.schedule.read_records(str(out))  # the strict reader
    timing.main(args(data_root, out))
    rows = recs(out)
    assert query_keys(rows) == keys and rows[-1]["torn_tail_set_aside"] is True
    torn = recs(str(out) + ".torn")
    assert len(torn) == 1 and torn[0]["record"] == "torn_line" and torn[0]["text"].startswith('{"record": "query", "engine": "duckdb", "lay')
    ro.readout(str(out))


def test_a_torn_line_that_is_not_the_last_is_refused(data_root, tmp_path, monkeypatch):
    monkeypatch.delenv("HOSTGUARD_EVENTS", raising=False)
    out = tmp_path / "m.jsonl"
    timing.main(args(data_root, out, engines="sqlite/L2"))
    lines = out.read_text().splitlines()
    lines[3] = lines[3][:20]
    out.write_text("\n".join(lines) + "\n")
    before = out.read_text()
    with pytest.raises(SystemExit, match="corrupt output"):
        timing.main(args(data_root, out, engines="sqlite/L2"))
    assert out.read_text() == before and not os.path.exists(str(out) + ".torn")


def test_repair_keeps_a_complete_last_record_without_newline(tmp_path):
    from harness.bench import schedule
    p = tmp_path / "x.jsonl"
    p.write_text('{"a": 1}\n{"b": 2}')
    assert schedule.repair_torn_tail(str(p)) is False
    assert p.read_text() == '{"a": 1}\n{"b": 2}\n'
