"""Query parameters (amendment A0): drawn once from the 1% point, valid on 1%, 10% and 100%."""
import json

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from harness.engines.prep import prepare
from harness.ingest.export import SCHEMA, run_to_row
from harness.queries import defs, params
from harness.queries.defs import QUERIES, derive_params, norm_rows
from tests.test_engines import mk_run, mk_step

N = 60


def corpus_big():
    runs = []
    for k in range(N):
        src = "nebius_sweagent" if k % 2 else "swegym_openhands"
        steps = [mk_step(0, "system", "message", "You are an agent."), mk_step(1, "user", "message", "Fix bug %d" % (k % 5))]
        for j in range(2 + k % 4):
            steps.append(mk_step(len(steps), "assistant", "tool_call", None, "run", '{"x": %d}' % j))
            steps.append(mk_step(len(steps), "tool", "observation", "Traceback shared output that is long enough %d" % (j % 2), "run"))
        runs.append(mk_run("%s:%03d" % (src, k), src, "m%d" % (k % 3), "task-%d" % (k % 6), k % 2, steps))
    return runs


@pytest.fixture(scope="module")
def scales(tmp_path_factory):
    """Nested subsets: s001 (30 runs) in s010 (45) in s100 (60), by position in the sorted id list."""
    root = tmp_path_factory.mktemp("pp")
    runs = sorted(corpus_big(), key=lambda r: r["run_id"])
    # every second run first, so that each prefix mixes the two sources and several tasks
    order = runs[::2] + runs[1::2]
    sizes = {"s001": 30, "s010": 45, "s100": 60}
    out = {}
    for name, n in sizes.items():
        sub = order[:n]
        for src in ("nebius_sweagent", "swegym_openhands"):
            d = root / name / "unified" / src
            d.mkdir(parents=True)
            rows = [run_to_row(r) for r in sub if r["source"] == src]
            if rows:
                pq.write_table(pa.Table.from_pylist(rows, schema=SCHEMA), d / "part-0000.parquet")
        prepare(str(root / name / "unified"), str(root / name / "prep"))
        out[name] = (str(root / name / "prep"), sub)
    return out


def ref_rows(sub, P, qid):
    docs = [{**r, "n_steps": len(r["steps"])} for r in sub]
    q = next(x for x in QUERIES if x[0] == qid)
    return norm_rows(q[4](iter(docs), P))


def test_parameter_file_is_non_empty_on_every_scale(scales, tmp_path):
    out = tmp_path / "p.json"
    P = params.main(scales["s001"][0], str(out), scales["s100"][0])
    assert json.load(open(out)) == P
    for name, (prep, sub) in scales.items():
        for qid in ("Q01", "Q02", "Q15", "Q17"):
            assert ref_rows(sub, P, qid), (name, qid)


def test_q17_candidates_need_five_runs_in_s100_and_one_in_s001(scales):
    P = derive_params(scales["s001"][0], scales["s100"][0])
    s100 = [r for r in scales["s100"][1] if r["task_id"] == P["task"]]
    s001 = [r for r in scales["s001"][1] if r["task_id"] == P["task"]]
    assert len(s100) >= defs.TASK_MIN_RUNS and len(s001) >= 1


def test_a_task_with_no_run_in_s001_is_not_a_candidate(scales, tmp_path):
    """A check that can fail: a task absent from the draw point must not be drawn even when it has 5 runs in s100."""
    # all six tasks are present in s001 of this corpus, so build the situation directly: a draw point without task-0
    sub = [r for r in scales["s001"][1] if r["task_id"] != "task-0"]
    d = tmp_path / "u" / "nebius_sweagent"
    d.mkdir(parents=True)
    pq.write_table(pa.Table.from_pylist([run_to_row(r) for r in sub], schema=SCHEMA), d / "part-0000.parquet")
    prepare(str(tmp_path / "u"), str(tmp_path / "prep_no0"))
    for seed in range(8):
        defs.SEED = seed
        try:
            assert derive_params(str(tmp_path / "prep_no0"), scales["s100"][0])["task"] != "task-0"
        finally:
            defs.SEED = 0


def test_seed_changes_q02_and_q17(scales):
    base = derive_params(scales["s001"][0], scales["s100"][0])
    assert derive_params(scales["s001"][0], scales["s100"][0]) == base  # deterministic
    try:
        changed = []
        for seed in range(1, 6):
            defs.SEED = seed
            P = derive_params(scales["s001"][0], scales["s100"][0])
            changed.append((P["runs"] != base["runs"], P["task"] != base["task"]))
    finally:
        defs.SEED = 0
    assert any(c[0] for c in changed), "Q02 sample never changed with the seed"
    assert any(c[1] for c in changed), "Q17 task never changed with the seed"


def test_q02_sample_is_the_seed_0_sample(scales):
    import random
    import duckdb
    ids = [r[0] for r in duckdb.connect().execute(
        f"select run_id from read_parquet('{scales['s001'][0]}/runs.parquet') order by run_id").fetchall()]
    assert derive_params(scales["s001"][0])["runs"] == sorted(random.Random(0).sample(ids, 20))
