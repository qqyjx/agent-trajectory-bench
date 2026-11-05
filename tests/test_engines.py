"""All engines and layouts give the same answers to all queries on a small synthetic corpus."""
import os

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from harness.engines.prep import prepare
from harness.ingest.export import SCHEMA, run_to_row
from harness.queries.defs import QUERIES, derive_params, norm_rows, norm_value


def mk_step(i, role, kind, text=None, name=None, args=None):
    return {"step_idx": i, "role": role, "kind": kind, "text": text, "tool_name": name, "tool_args": args}


def mk_run(rid, source, model, task, resolved, steps, agent="coding", status=None):
    return {"run_id": rid, "source": source, "agent_type": agent, "framework": "fw", "model": model, "task_id": task,
            "resolved": resolved, "reward": None, "status": status, "meta_json": "{}", "steps": steps}


def corpus():
    sys_t = "You are an agent. Don't panic. ünicode 中文 and 'quotes' and \\ backslash"
    runs = []
    for k in range(20):
        src = "nebius_sweagent" if k < 8 else "swegym_openhands"
        steps = [mk_step(0, "system", "message", sys_t), mk_step(1, "user", "message", "Fix bug %d" % (k % 3))]
        for j in range(3 + k % 5):
            tool = ["open", "edit", "run"][j % 3] if k % 4 else "run"
            steps.append(mk_step(len(steps), "assistant", "message", "thinking %d %d" % (k, j)))
            steps.append(mk_step(len(steps), "assistant", "tool_call", None, tool, '{"x": %d}' % (0 if k % 2 else j)))
            obs = "Traceback (most recent call last)\nValueError" if j == 1 else ("ERROR: failed" if j == 2 and k % 2 else "ok " + "z" * (j * 5))
            steps.append(mk_step(len(steps), "tool", "observation", obs, tool))
        if k == 5:
            steps.append(mk_step(len(steps), "tool", "observation", None, None))
        if k == 6:  # a tool call whose observation has no text
            steps.append(mk_step(len(steps), "assistant", "tool_call", None, "open", '{"x": 9}'))
            steps.append(mk_step(len(steps), "tool", "observation", None, "open"))
        if k == 7:  # no tool call at all
            steps = steps[:2]
        runs.append(mk_run("%s:%03d" % (src, k), src, None if k == 3 else "m%d" % (k % 3), "task-%d" % (k % 4),
                           [1, 0, None][k % 3], steps, status="done" if k % 2 else None))
    # three identical consecutive calls in run 0
    r = runs[0]
    for j in range(3):
        r["steps"].append(mk_step(len(r["steps"]), "assistant", "tool_call", None, "run", '{"same": 1}'))
    return runs


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    root = tmp_path_factory.mktemp("traj")
    for src in ("nebius_sweagent", "swegym_openhands"):
        d = root / "unified" / src
        d.mkdir(parents=True)
        rows = [run_to_row(r) for r in corpus() if r["source"] == src]
        pq.write_table(pa.Table.from_pylist(rows, schema=SCHEMA), d / "part-0000.parquet")
    prepare(str(root / "unified"), str(root / "prep"))
    P = derive_params(str(root / "prep"))
    docs = pq.read_table(root / "prep" / "nested.parquet").to_pylist()
    ref = {q[0]: norm_rows(q[4](iter(docs), P)) for q in QUERIES}
    return root, P, ref


def run_engine(E, layout, prepared):
    root, P, ref = prepared
    eng = E(layout, str(root / "work"))
    eng.timed_load(str(root / "prep"))
    for qid, cls, title, sqlf, pyf in QUERIES:
        got = norm_rows(eng.query(sqlf(eng.dialect, P)))
        assert got == ref[qid], (E.name, layout, qid, got[:3], ref[qid][:3])
    assert eng.size_bytes() >= 0
    eng.close()


def test_reference_is_not_trivial(prepared):
    _, P, ref = prepared
    nonempty = [q for q, r in ref.items() if r]
    assert len(nonempty) >= 14, ref
    assert "'" in P["obs"] or len(P["obs"]) > 0


@pytest.mark.parametrize("layout", ["L1", "L2", "L3"])
def test_duckdb(prepared, layout):
    from harness.engines.duck import DuckEngine, ParquetEngine
    run_engine(DuckEngine, layout, prepared)
    run_engine(ParquetEngine, layout, prepared)


@pytest.mark.parametrize("layout", ["L1", "L2", "L3"])
def test_sqlite(prepared, layout):
    from harness.engines.sqlite_e import SqliteEngine
    run_engine(SqliteEngine, layout, prepared)


@pytest.mark.parametrize("layout", ["L1", "L2", "L3"])
def test_postgres(prepared, layout):
    pytest.importorskip("pgserver")
    from harness.engines.pg_e import PgEngine
    run_engine(PgEngine, layout, prepared)


@pytest.mark.parametrize("layout", ["L1", "L2", "L3"])
def test_clickhouse(prepared, layout):
    from harness.engines import ch_e
    if not os.path.exists(ch_e.CH_BIN):
        pytest.skip("ClickHouse binary not installed")
    run_engine(ch_e.ClickHouseEngine, layout, prepared)


def test_jsonl_zstd(prepared):
    from harness.engines.jsonl_e import JsonlZstdEngine
    root, P, ref = prepared
    eng = JsonlZstdEngine("L1", str(root / "work_j"))
    eng.timed_load(str(root / "prep"))
    for qid, cls, title, sqlf, pyf in QUERIES:
        assert norm_rows(pyf(eng.docs(), P)) == ref[qid], qid


def test_params_file_round_trip(prepared, tmp_path):
    from harness.queries import params
    root, P, ref = prepared
    out = tmp_path / "p.json"
    params.main(str(root / "prep"), str(out))
    assert __import__("json").load(open(out)) == P
    assert derive_params(str(root / "prep")) == P  # deterministic


def test_class_h_queries_are_not_trivial(prepared):
    _, P, ref = prepared
    assert P["task"].startswith("task-")
    q17, q18, q19 = ref["Q17"], ref["Q18"], ref["Q19"]
    assert len(q17) > 20 and {r[0].split(":")[0] for r in q17} == {"nebius_sweagent", "swegym_openhands"}
    assert any(r[2] is None for r in q18) and any(r[3] is None or r[3] == "message" for r in q18)  # run without tool calls
    assert len(q19) >= 4 and all(r[2] >= 1 and r[5] >= r[4] - 1e-9 for r in q19)


def test_class_h_checker_detects_wrong_sql(prepared):
    """Checks that can fail: each altered query must give a different result from the reference."""
    root, P, ref = prepared
    from harness.engines.duck import DuckEngine
    eng = DuckEngine("L2", str(root / "work_bad_h"))
    eng.timed_load(str(root / "prep"))
    byid = {q[0]: q for q in QUERIES}
    alt = {"Q17": lambda sql: sql.replace(P["task"], "task-1" if P["task"] != "task-1" else "task-2"),
           "Q18": lambda sql: sql.replace("r.resolved = 0", "r.resolved = 1"),
           "Q19": lambda sql: sql.replace("c.nxt_kind = 'observation'", "c.nxt_kind = 'message'")}
    for qid, f in alt.items():
        bad = f(byid[qid][3](eng.dialect, P))
        assert bad != byid[qid][3](eng.dialect, P)
        assert norm_rows(eng.query(bad)) != ref[qid], qid


def test_the_checker_detects_a_wrong_engine(prepared):
    """A check that can fail: break one query and the comparison must notice."""
    root, P, ref = prepared
    from harness.engines.duck import DuckEngine
    eng = DuckEngine("L2", str(root / "work_bad"))
    eng.timed_load(str(root / "prep"))
    qid, cls, title, sqlf, pyf = QUERIES[2]
    bad_sql = sqlf(eng.dialect, P).replace("resolved = 1", "resolved = 0")
    assert norm_rows(eng.query(bad_sql)) != ref[qid]


def test_norm_value():
    import decimal
    assert norm_value(decimal.Decimal("3")) == 3 and norm_value(decimal.Decimal("2.5")) == 2.5
    assert norm_value(True) == 1 and norm_value(0.1234567891) == 0.123457 and norm_value(None) is None
