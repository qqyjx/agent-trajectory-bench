"""F2: the Python baseline (and reference) makes one pass and keeps aggregates, so memory is bounded."""
import copy
import random
import tracemalloc
from collections import Counter, defaultdict

import pytest

from harness.queries.defs import QUERIES, norm_rows
from tests.test_engines import corpus, mk_run, mk_step

P = {"run": "nebius_sweagent:000", "runs": ["nebius_sweagent:001", "swegym_openhands:012"], "src": "nebius_sweagent",
     "obs": "ok zzzzz", "task": "task-1"}


def with_counts(d):
    d["n_steps"] = len(d["steps"])
    d["n_tool_calls"] = sum(1 for s in d["steps"] if s["kind"] == "tool_call")
    return d


def stream(n, pad):
    """A generator of n documents with `pad` bytes of text each; nothing is kept by the generator."""
    base = corpus()
    for i in range(n):
        d = with_counts(copy.deepcopy(base[i % len(base)]))
        d["run_id"] = "%s#%d" % (d["run_id"], i)
        d["steps"][-1]["text"] = "x" * pad + str(i)
        yield d


@pytest.mark.parametrize("qdef", QUERIES, ids=[q[0] for q in QUERIES])
def test_every_python_query_streams(qdef):
    """5,000 documents of 40 kB (200 MB) pass through; materializing them would peak far above 40 MB."""
    qid, cls, title, sqlf, pyf = qdef
    tracemalloc.start()
    try:
        pyf(stream(5000, 40_000), P)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 40 * 2 ** 20, "%s peaked at %.0f MB" % (qid, peak / 2 ** 20)


def random_docs(seed, n):
    rnd = random.Random(seed)
    docs = []
    for k in range(n):
        steps = [mk_step(0, "user", "message", rnd.choice(["fix a", "fix b", None, "fix c"]))]
        for j in range(rnd.randint(0, 9)):
            tool = rnd.choice(["open", "run", None])
            args = rnd.choice(['{"x": 1}', '{"x": 2}', None])
            steps.append(mk_step(len(steps), "assistant", "tool_call", None, tool, args))
            steps.append(mk_step(len(steps), "tool", "observation", rnd.choice(["ok", "Error: x", None, "ERROR"]), tool))
        docs.append(mk_run("r%03d" % k, rnd.choice(["s1", "s2"]), rnd.choice(["m1", "m2", None]), rnd.choice(["t1", "t2", "t3", None]),
                           rnd.choice([0, 1, None]), steps))
        docs[-1]["n_steps"] = len(steps)
        docs[-1]["n_tool_calls"] = sum(1 for s in steps if s["kind"] == "tool_call")
    return docs


def naive_p09(docs):
    docs = list(docs)
    rep = {d["run_id"] for d in docs if _naive_repeat(d)}
    return sorted(Counter(d["source"] for d in docs if d["run_id"] in rep).items())


def _naive_repeat(d):
    tcs = [s for s in sorted(d["steps"], key=lambda s: s["step_idx"]) if s["kind"] == "tool_call"]
    return any(tcs[i]["tool_name"] is not None and tcs[i]["tool_name"] == tcs[i - 1]["tool_name"] == tcs[i - 2]["tool_name"]
               and tcs[i]["tool_args"] is not None and tcs[i]["tool_args"] == tcs[i - 1]["tool_args"] == tcs[i - 2]["tool_args"]
               for i in range(2, len(tcs)))


def naive_p13(docs):
    rows = []
    for d in list(docs):
        if d["resolved"] != 1 or not 5 <= d["n_steps"] <= 200 or _naive_repeat(d):
            continue
        obs = [s for s in d["steps"] if s["kind"] == "observation"]
        errs = [s for s in obs if s["text"] is not None and "error" in s["text"].lower()]
        if obs and not len(errs) / len(obs) < 0.2:
            continue
        rows.append((d["run_id"], d["n_steps"]))
    return sorted(rows, key=lambda r: (r[1], r[0]))[:100]


def naive_p14(docs):
    c = Counter()
    for d in docs:
        for s in sorted(d["steps"], key=lambda s: s["step_idx"]):
            if s["role"] == "user" and s["kind"] == "message":
                c[s["text"]] += 1
                break
    return sorted(Counter(n for n in c.values() if n > 1).items(), key=lambda r: -r[0])[:20]


def naive_p16(docs):
    g = defaultdict(list)
    for d in docs:
        if d["task_id"] is not None:
            g[d["task_id"]].append(d)
    rows = []
    for t, ds in g.items():
        models = {d["model"] for d in ds if d["model"] is not None}
        if len(models) > 1:
            solved = [d["resolved"] for d in ds if d["resolved"] is not None]
            rows.append((t, len(ds), len(models), sum(solved) if solved else None))
    return sorted(rows, key=lambda r: (-r[2], -r[1], r[0]))[:20]


@pytest.mark.parametrize("seed", range(8))
def test_streaming_versions_equal_the_materializing_ones(seed):
    by = {q[0]: q[4] for q in QUERIES}
    docs = random_docs(seed, 120) + [with_counts(d) for d in corpus()]
    for qid, naive in (("Q09", naive_p09), ("Q13", naive_p13), ("Q14", naive_p14), ("Q16", naive_p16)):
        got, want = by[qid](iter(docs), P), naive(iter(docs))
        assert got == want, (qid, seed)
    assert by["Q09"](iter(docs), P), "the corpus must contain repeating runs"
    assert by["Q13"](iter(docs), P) and by["Q14"](iter(docs), P) and by["Q16"](iter(docs), P)


def test_the_memory_check_can_fail():
    """A check that can fail: a version that keeps the documents breaks the bound."""
    def materializing(docs, P):
        docs = list(docs)
        return sorted(Counter(d["source"] for d in docs).items())

    tracemalloc.start()
    try:
        materializing(stream(5000, 40_000), P)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak > 100 * 2 ** 20
