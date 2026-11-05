"""The query set: 19 queries over the eight classes of the plan (C1); Q17-Q19 are class H (PREREG v1).

Every query exists as SQL (one builder per dialect macro set) over the relations

  runs(run_id, source, agent_type, framework, model, task_id, resolved, reward, status, meta_json, n_steps, n_tool_calls)
  steps(run_id, step_idx, role, kind, tool_name, tool_args, text_len)           -- "steps" may also carry `text`
  steps_text(run_id, step_idx, role, kind, tool_name, tool_args, text_len, text)

and as a Python function over nested run documents (the JSONL baseline). Each layout/engine
defines the three relations (views for the nested layout). All queries have a total ORDER BY.
"""
from __future__ import annotations

import decimal
import glob
import hashlib
import heapq
import random
from collections import Counter, defaultdict
from typing import Any, Callable, Optional

import duckdb

CLASSES = {"A": "point lookup of whole trajectories", "B": "filter on metadata", "C": "aggregate statistics",
           "D": "step-sequence patterns", "E": "full-text search over observations",
           "F": "RL data screening", "G": "provenance and lineage", "H": "harness diagnostics"}


def _lit(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


# --------------------------------------------------------------------------- SQL builders
def q01(d, P):
    return (f"SELECT step_idx, role, kind, tool_name, text_len, {d.substr('text', 1, 60)} AS head "
            f"FROM steps_text WHERE run_id = {_lit(P['run'])} ORDER BY step_idx")


def q02(d, P):
    ids = ", ".join(_lit(r) for r in P["runs"])
    return ("SELECT run_id, step_idx, kind, tool_name FROM (SELECT run_id, step_idx, kind, tool_name, "
            "ROW_NUMBER() OVER (PARTITION BY run_id ORDER BY step_idx DESC) AS rn FROM steps "
            f"WHERE run_id IN ({ids})) t WHERE rn <= 3 ORDER BY run_id, step_idx")


def q03(d, P):
    return (f"SELECT run_id, n_steps FROM runs WHERE source = {_lit(P['src'])} AND resolved = 1 "
            "AND n_steps BETWEEN 10 AND 60 ORDER BY n_steps DESC, run_id LIMIT 50")


def q04(d, P):
    return ("SELECT source, model, COUNT(*) AS n_runs, AVG(n_steps) AS mean_steps FROM runs "
            "WHERE resolved = 0 AND n_steps > 30 GROUP BY source, model "
            "ORDER BY n_runs DESC, source, model NULLS LAST LIMIT 30")


def q05(d, P):
    return ("SELECT r.source AS src, COUNT(DISTINCT s.run_id) AS n_runs, COUNT(*) AS n_step_rows, SUM(s.text_len) AS chars "
            "FROM steps s JOIN runs r ON r.run_id = s.run_id GROUP BY r.source ORDER BY src")


def q06(d, P):
    return ("SELECT r.agent_type AS atype, s.tool_name AS tool, COUNT(*) AS calls, COUNT(DISTINCT s.run_id) AS n_runs "
            "FROM steps s JOIN runs r ON r.run_id = s.run_id WHERE s.kind = 'tool_call' AND s.tool_name IS NOT NULL "
            "GROUP BY r.agent_type, s.tool_name ORDER BY calls DESC, atype, tool LIMIT 30")


def q07(d, P):
    return ("SELECT source, resolved, COUNT(*) AS n_runs, AVG(n_steps) AS mean_steps, AVG(n_tool_calls) AS mean_calls "
            "FROM runs WHERE resolved IS NOT NULL GROUP BY source, resolved ORDER BY source, resolved")


def q08(d, P):
    return ("SELECT tool, nxt, COUNT(*) AS c FROM (SELECT tool_name AS tool, LEAD(tool_name) OVER "
            "(PARTITION BY run_id ORDER BY step_idx) AS nxt FROM steps WHERE kind = 'tool_call') t "
            "WHERE nxt IS NOT NULL GROUP BY tool, nxt ORDER BY c DESC, tool NULLS LAST, nxt LIMIT 20")


def _repeat_runs(d):
    return ("SELECT DISTINCT run_id FROM (SELECT run_id, tool_name AS n0, tool_args AS a0, "
            "LAG(tool_name, 1) OVER (PARTITION BY run_id ORDER BY step_idx) AS n1, "
            "LAG(tool_args, 1) OVER (PARTITION BY run_id ORDER BY step_idx) AS a1, "
            "LAG(tool_name, 2) OVER (PARTITION BY run_id ORDER BY step_idx) AS n2, "
            "LAG(tool_args, 2) OVER (PARTITION BY run_id ORDER BY step_idx) AS a2 "
            "FROM steps WHERE kind = 'tool_call') t "
            "WHERE n0 = n1 AND n0 = n2 AND a0 = a1 AND a0 = a2")


def q09(d, P):
    return (f"SELECT r.source AS src, COUNT(*) AS n_runs FROM ({_repeat_runs(d)}) x JOIN runs r ON r.run_id = x.run_id "
            "GROUP BY r.source ORDER BY src")


def q10(d, P):
    return ("SELECT r.source AS src, f.tool_name AS tool, COUNT(*) AS c FROM (SELECT run_id, tool_name, ROW_NUMBER() OVER "
            "(PARTITION BY run_id ORDER BY step_idx) AS rn FROM steps WHERE kind = 'tool_call') f "
            "JOIN runs r ON r.run_id = f.run_id WHERE f.rn = 1 GROUP BY r.source, f.tool_name "
            "ORDER BY c DESC, src, tool NULLS LAST LIMIT 30")


def q11(d, P):
    return ("SELECT r.source AS src, COUNT(*) AS n_obs FROM steps_text s JOIN runs r ON r.run_id = s.run_id "
            f"WHERE s.kind = 'observation' AND {d.contains('s.text', _lit('Traceback'))} GROUP BY r.source ORDER BY src")


def q12(d, P):
    return ("SELECT run_id, COUNT(*) AS n_err FROM steps_text WHERE kind = 'observation' AND "
            f"{d.contains(d.lower('text'), _lit('error'))} GROUP BY run_id ORDER BY n_err DESC, run_id LIMIT 20")


def q13(d, P):
    ratio = (f"{d.to_double('SUM(CASE WHEN ' + d.contains(d.lower('text'), _lit('error')) + ' THEN 1 ELSE 0 END)')}"
             " / COUNT(*)")
    return (f"SELECT r.run_id, r.n_steps FROM runs r "
            f"LEFT JOIN (SELECT run_id, {ratio} AS er FROM steps_text WHERE kind = 'observation' GROUP BY run_id) e "
            "ON e.run_id = r.run_id "
            f"LEFT JOIN ({_repeat_runs(d)}) rp ON rp.run_id = r.run_id "
            "WHERE r.resolved = 1 AND r.n_steps BETWEEN 5 AND 200 AND rp.run_id IS NULL "
            "AND (e.er IS NULL OR e.er < 0.2) ORDER BY r.n_steps, r.run_id LIMIT 100")


def q14(d, P):
    return ("SELECT n, COUNT(*) AS n_groups FROM (SELECT text, COUNT(*) AS n FROM (SELECT text, ROW_NUMBER() OVER "
            "(PARTITION BY run_id ORDER BY step_idx) AS rn FROM steps_text WHERE role = 'user' AND kind = 'message') f "
            "WHERE rn = 1 GROUP BY text HAVING COUNT(*) > 1) g GROUP BY n ORDER BY n DESC LIMIT 20")


def q15(d, P):
    return (f"SELECT run_id, step_idx FROM steps_text WHERE kind = 'observation' AND text = {_lit(P['obs'])} "
            "ORDER BY run_id, step_idx")


def q16(d, P):
    return ("SELECT task_id, COUNT(*) AS n_runs, COUNT(DISTINCT model) AS n_models, SUM(resolved) AS n_solved FROM runs "
            "WHERE task_id IS NOT NULL GROUP BY task_id HAVING COUNT(DISTINCT model) > 1 "
            "ORDER BY n_models DESC, n_runs DESC, task_id LIMIT 20")


# Class H: queries a self-improving harness runs on its own trajectories (PREREG v1, "H class definition").
def q17(d, P):
    return ("SELECT s.run_id, s.step_idx, s.kind, s.tool_name, " + d.substr("s.text", 1, 60) + " AS head "
            "FROM steps_text s JOIN runs r ON r.run_id = s.run_id "
            f"WHERE r.task_id = {_lit(P['task'])} ORDER BY s.run_id, s.step_idx")


def q18(d, P):
    # failure mode = (tool_name of the last tool_call step, kind of the last step, status), runs with resolved = 0
    return ("SELECT r.source AS src, r.framework AS fw, lt.tool_name AS last_tool, ls.kind AS last_kind, r.status AS status, "
            "COUNT(*) AS n_runs, AVG(r.n_steps) AS mean_steps FROM runs r "
            "LEFT JOIN (SELECT run_id, tool_name FROM (SELECT run_id, tool_name, ROW_NUMBER() OVER "
            "(PARTITION BY run_id ORDER BY step_idx DESC) AS rn FROM steps WHERE kind = 'tool_call') t WHERE rn = 1) lt "
            "ON lt.run_id = r.run_id "
            "LEFT JOIN (SELECT run_id, kind FROM (SELECT run_id, kind, ROW_NUMBER() OVER "
            "(PARTITION BY run_id ORDER BY step_idx DESC) AS rn FROM steps) t WHERE rn = 1) ls ON ls.run_id = r.run_id "
            "WHERE r.resolved = 0 GROUP BY r.source, r.framework, lt.tool_name, ls.kind, r.status "
            "ORDER BY n_runs DESC, src, fw, last_tool NULLS LAST, last_kind NULLS LAST, status NULLS LAST LIMIT 50")


def q19(d, P):
    # cost of a tool call = characters of the observation step that directly follows it (missing text counts as 0)
    return ("SELECT r.source AS src, c.tool_name AS tool, COUNT(*) AS n_calls, SUM(c.cost) AS total_chars, "
            "AVG(c.cost) AS mean_chars, MAX(c.cost) AS max_chars FROM (SELECT run_id, kind, tool_name, "
            "LEAD(kind) OVER (PARTITION BY run_id ORDER BY step_idx) AS nxt_kind, "
            "LEAD(COALESCE(text_len, 0)) OVER (PARTITION BY run_id ORDER BY step_idx) AS cost FROM steps) c "
            "JOIN runs r ON r.run_id = c.run_id WHERE c.kind = 'tool_call' AND c.nxt_kind = 'observation' "
            "GROUP BY r.source, c.tool_name ORDER BY src, tool NULLS LAST")


# --------------------------------------------------------------------------- Python versions
def _none_last(v):
    return (v is None, v)


def _text_len(t):
    return None if t is None else len(t)


def _tool_calls(doc):
    return [s for s in sorted(doc["steps"], key=lambda s: s["step_idx"]) if s["kind"] == "tool_call"]


def _has_repeat(doc) -> bool:
    """Three identical consecutive tool calls (same non-null name and non-null arguments)."""
    tcs = _tool_calls(doc)
    for i in range(2, len(tcs)):
        a, b, c = tcs[i], tcs[i - 1], tcs[i - 2]
        if (a["tool_name"] is not None and a["tool_name"] == b["tool_name"] == c["tool_name"]
                and a["tool_args"] is not None and a["tool_args"] == b["tool_args"] == c["tool_args"]):
            return True
    return False


# The Python functions below are the JSONL baseline and the reference of the correctness check. Each makes
# one pass over `docs` (a generator at 100%) and keeps only aggregates, so its memory does not grow with the
# corpus (a few hundred bytes per run at most): no function materializes the documents.


def p01(docs, P):
    for doc in docs:
        if doc["run_id"] == P["run"]:
            return [(s["step_idx"], s["role"], s["kind"], s["tool_name"], _text_len(s["text"]),
                     None if s["text"] is None else s["text"][:60])
                    for s in sorted(doc["steps"], key=lambda s: s["step_idx"])]
    return []


def p02(docs, P):
    want = set(P["runs"])
    rows = []
    for doc in docs:
        if doc["run_id"] in want:
            for s in sorted(doc["steps"], key=lambda s: s["step_idx"])[-3:]:
                rows.append((doc["run_id"], s["step_idx"], s["kind"], s["tool_name"]))
    return sorted(rows)


def p03(docs, P):
    rows = [(d["run_id"], d["n_steps"]) for d in docs
            if d["source"] == P["src"] and d["resolved"] == 1 and 10 <= d["n_steps"] <= 60]
    return sorted(rows, key=lambda r: (-r[1], r[0]))[:50]


def p04(docs, P):
    g = defaultdict(lambda: [0, 0])  # count, sum of n_steps
    for d in docs:
        if d["resolved"] == 0 and d["n_steps"] > 30:
            x = g[(d["source"], d["model"])]
            x[0] += 1
            x[1] += d["n_steps"]
    rows = [(k[0], k[1], v[0], v[1] / v[0]) for k, v in g.items()]
    return sorted(rows, key=lambda r: (-r[2], r[0], _none_last(r[1])))[:30]


def p05(docs, P):
    g = defaultdict(lambda: [set(), 0, 0])
    for d in docs:
        for s in d["steps"]:
            x = g[d["source"]]
            x[0].add(d["run_id"])
            x[1] += 1
            x[2] += s_len(s)
    return sorted((k, len(v[0]), v[1], v[2]) for k, v in g.items())


def s_len(s):
    return 0 if s["text"] is None else len(s["text"])


def p06(docs, P):
    calls, runs = Counter(), defaultdict(set)
    for d in docs:
        for s in d["steps"]:
            if s["kind"] == "tool_call" and s["tool_name"] is not None:
                k = (d["agent_type"], s["tool_name"])
                calls[k] += 1
                runs[k].add(d["run_id"])
    rows = [(k[0], k[1], c, len(runs[k])) for k, c in calls.items()]
    return sorted(rows, key=lambda r: (-r[2], r[0], r[1]))[:30]


def p07(docs, P):
    g = defaultdict(lambda: [0, 0, 0])  # count, sum of n_steps, sum of n_tool_calls
    for d in docs:
        if d["resolved"] is not None:
            x = g[(d["source"], d["resolved"])]
            x[0] += 1
            x[1] += d["n_steps"]
            x[2] += d["n_tool_calls"]
    return sorted((k[0], k[1], v[0], v[1] / v[0], v[2] / v[0]) for k, v in g.items())


def p08(docs, P):
    c = Counter()
    for d in docs:
        tcs = _tool_calls(d)
        for a, b in zip(tcs, tcs[1:]):
            if b["tool_name"] is not None:
                c[(a["tool_name"], b["tool_name"])] += 1
    rows = [(k[0], k[1], v) for k, v in c.items()]
    return sorted(rows, key=lambda r: (-r[2], _none_last(r[0]), r[1]))[:20]


def p09(docs, P):
    c = Counter(d["source"] for d in docs if _has_repeat(d))
    return sorted(c.items())


def p10(docs, P):
    c = Counter()
    for d in docs:
        tcs = _tool_calls(d)
        if tcs:
            c[(d["source"], tcs[0]["tool_name"])] += 1
    rows = [(k[0], k[1], v) for k, v in c.items()]
    return sorted(rows, key=lambda r: (-r[2], r[0], _none_last(r[1])))[:30]


def p11(docs, P):
    c = Counter()
    for d in docs:
        for s in d["steps"]:
            if s["kind"] == "observation" and s["text"] is not None and "Traceback" in s["text"]:
                c[d["source"]] += 1
    return sorted(c.items())


def _has_err(s):
    return s["text"] is not None and "error" in s["text"].lower()


def p12(docs, P):
    c = Counter()
    for d in docs:
        for s in d["steps"]:
            if s["kind"] == "observation" and _has_err(s):
                c[d["run_id"]] += 1
    return sorted(c.items(), key=lambda r: (-r[1], r[0]))[:20]


def _p13_rows(docs):
    for d in docs:
        if d["resolved"] != 1 or not (5 <= d["n_steps"] <= 200) or _has_repeat(d):
            continue
        obs = [s for s in d["steps"] if s["kind"] == "observation"]
        if obs and not (sum(1 for s in obs if _has_err(s)) / len(obs) < 0.2):
            continue
        yield (d["run_id"], d["n_steps"])


def p13(docs, P):
    return heapq.nsmallest(100, _p13_rows(docs), key=lambda r: (r[1], r[0]))  # the 100 smallest, as sorted()[:100]


def p14(docs, P):
    c = Counter()  # keyed by a 128-bit hash of the text: only the group sizes are returned
    for d in docs:
        for s in sorted(d["steps"], key=lambda s: s["step_idx"]):
            if s["role"] == "user" and s["kind"] == "message":
                t = s["text"]
                c[None if t is None else hashlib.blake2b(t.encode("utf-8", "surrogatepass"), digest_size=16).digest()] += 1
                break
    sizes = Counter(n for n in c.values() if n > 1)
    return sorted(sizes.items(), key=lambda r: -r[0])[:20]


def p15(docs, P):
    rows = []
    for d in docs:
        for s in d["steps"]:
            if s["kind"] == "observation" and s["text"] == P["obs"]:
                rows.append((d["run_id"], s["step_idx"]))
    return sorted(rows)


def p16(docs, P):
    g = defaultdict(lambda: [0, set(), 0, 0])  # runs, models, sum of resolved, runs with resolved
    for d in docs:
        if d["task_id"] is not None:
            x = g[d["task_id"]]
            x[0] += 1
            if d["model"] is not None:
                x[1].add(d["model"])
            if d["resolved"] is not None:
                x[2] += d["resolved"]
                x[3] += 1
    rows = []
    for t, (n, models, solved_sum, solved_n) in g.items():
        if len(models) > 1:
            rows.append((t, n, len(models), solved_sum if solved_n else None))
    return sorted(rows, key=lambda r: (-r[2], -r[1], r[0]))[:20]


def p17(docs, P):
    rows = []
    for d in docs:
        if d["task_id"] == P["task"]:
            for s in d["steps"]:
                rows.append((d["run_id"], s["step_idx"], s["kind"], s["tool_name"],
                             None if s["text"] is None else s["text"][:60]))
    return sorted(rows, key=lambda r: (r[0], r[1]))


def p18(docs, P):
    g = defaultdict(lambda: [0, 0])  # runs, sum of n_steps
    for d in docs:
        if d["resolved"] != 0:
            continue
        steps = sorted(d["steps"], key=lambda s: s["step_idx"])
        tcs = [s for s in steps if s["kind"] == "tool_call"]
        key = (d["source"], d["framework"], tcs[-1]["tool_name"] if tcs else None,
               steps[-1]["kind"] if steps else None, d["status"])
        g[key][0] += 1
        g[key][1] += d["n_steps"]
    rows = [k + (v[0], v[1] / v[0]) for k, v in g.items()]
    return sorted(rows, key=lambda r: (-r[5], r[0], r[1], _none_last(r[2]), _none_last(r[3]), _none_last(r[4])))[:50]


def p19(docs, P):
    g = defaultdict(lambda: [0, 0, 0])  # calls, total characters, maximum
    for d in docs:
        steps = sorted(d["steps"], key=lambda s: s["step_idx"])
        for a, b in zip(steps, steps[1:]):
            if a["kind"] == "tool_call" and b["kind"] == "observation":
                x = g[(d["source"], a["tool_name"])]
                n = s_len(b)
                x[0] += 1
                x[1] += n
                x[2] = max(x[2], n)
    rows = [(k[0], k[1], v[0], v[1], v[1] / v[0], v[2]) for k, v in g.items()]
    return sorted(rows, key=lambda r: (r[0], _none_last(r[1])))


QUERIES = [
    ("Q01", "A", "all steps of one run, with the first 60 characters of each text", q01, p01),
    ("Q02", "A", "last three steps of 20 given runs", q02, p02),
    ("Q03", "B", "resolved runs of one source with 10-60 steps, longest first", q03, p03),
    ("Q04", "B", "unresolved runs with more than 30 steps, count and mean length per source and model", q04, p04),
    ("Q05", "C", "runs, step rows and text characters per source (join of steps and runs)", q05, p05),
    ("Q06", "C", "top tools by calls and distinct runs per agent type", q06, p06),
    ("Q07", "C", "mean steps and tool calls per source and outcome", q07, p07),
    ("Q08", "D", "most frequent pairs of consecutive tool calls", q08, p08),
    ("Q09", "D", "runs per source with three identical consecutive tool calls", q09, p09),
    ("Q10", "D", "distribution of the first tool call per source", q10, p10),
    ("Q11", "E", "observations containing 'Traceback' per source", q11, p11),
    ("Q12", "E", "top 20 runs by observations that mention 'error' (case-insensitive)", q12, p12),
    ("Q13", "F", "resolved runs without repeated tool calls and with an error ratio below 0.2", q13, p13),
    ("Q14", "F", "size distribution of groups of runs with identical first user message", q14, p14),
    ("Q15", "G", "runs and steps that contain one given observation text", q15, p15),
    ("Q16", "G", "tasks attempted with more than one model: runs, models, solved", q16, p16),
    ("Q17", "H", "every step of every run of one task (task has at least 5 runs), first 60 characters of each text", q17, p17),
    ("Q18", "H", "failure modes of unresolved runs per source and framework: runs and mean steps, top 50", q18, p18),
    ("Q19", "H", "cost of tool calls: observation characters after each call, per source and tool", q19, p19),
]


# --------------------------------------------------------------------------- parameters and result normalization
TASK_MIN_RUNS = 5
SEED = 0  # every random draw of the parameters (PREREG v1, amendment A0)


def derive_params(prep_dir: str, count_dir: Optional[str] = None) -> dict:
    """Deterministic query parameters.

    `prep_dir`: the prepared directory the parameters are drawn from (A0: the 1% point, so every run, task and
    text drawn also exists in the 10% and 100% points, which contain it). `count_dir`: the directory whose task
    counts define the Q17 candidates (A0: the 100% point); default `prep_dir`.
    Q17 candidates = task_id with at least TASK_MIN_RUNS runs in `count_dir` and at least one run in `prep_dir`.
    Every random draw uses Random(SEED).
    """
    count_dir = count_dir or prep_dir
    con = duckdb.connect()
    runs = f"read_parquet('{prep_dir}/runs.parquet')"
    steps = f"read_parquet('{prep_dir}/steps_l2.parquet')"
    run = con.execute(f"SELECT run_id FROM {runs} WHERE source = 'swegym_openhands' ORDER BY n_steps DESC, run_id LIMIT 1").fetchone()
    if run is None:
        run = con.execute(f"SELECT run_id FROM {runs} ORDER BY n_steps DESC, run_id LIMIT 1").fetchone()
    ids = [r[0] for r in con.execute(f"SELECT run_id FROM {runs} ORDER BY run_id").fetchall()]
    sample = sorted(random.Random(SEED).sample(ids, min(20, len(ids))))
    obs = con.execute(
        f"SELECT text FROM {steps} WHERE kind = 'observation' AND text IS NOT NULL AND length(text) BETWEEN 30 AND 400 "
        "AND NOT contains(text, '\\') AND NOT regexp_matches(text, '[\\x00-\\x08\\x0b-\\x1f]') "
        "GROUP BY text HAVING count(*) > 1 ORDER BY count(*) DESC, text LIMIT 1").fetchone()
    if obs is None:
        obs = con.execute(f"SELECT text FROM {steps} WHERE kind = 'observation' AND text IS NOT NULL AND length(text) < 400 "
                          "AND NOT contains(text, '\\') ORDER BY text LIMIT 1").fetchone()
    big = f"read_parquet('{count_dir}/runs.parquet')"
    tasks = [r[0] for r in con.execute(
        f"SELECT task_id FROM {big} WHERE task_id IS NOT NULL GROUP BY task_id HAVING count(*) >= {TASK_MIN_RUNS} "
        f"AND task_id IN (SELECT task_id FROM {runs} WHERE task_id IS NOT NULL) ORDER BY task_id").fetchall()]
    if not tasks:
        raise ValueError("no task with at least %d runs in %s and a run in %s" % (TASK_MIN_RUNS, count_dir, prep_dir))
    return {"run": run[0], "runs": sample, "src": "nebius_sweagent", "obs": obs[0] if obs else "",
            "task": random.Random(SEED).choice(tasks)}


def norm_value(v: Any) -> Any:
    if v is None:
        return None
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, decimal.Decimal):
        v = float(v) if v != v.to_integral_value() else int(v)
    if isinstance(v, float):
        return round(v, 6)
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    return v


def norm_rows(rows) -> list:
    return [tuple(norm_value(x) for x in r) for r in rows]
