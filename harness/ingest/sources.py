"""Source converters: each `iter_*` yields unified run dicts (see common.make_run).

`keys=None` converts everything; `keys` (a set of run_id) restricts to those runs. The
restriction reads only the needed records where the format allows it (row groups of
Parquet files are read in full, and rows that are not selected are dropped).
"""
from __future__ import annotations

import glob
import json
import os
from typing import Iterable, Iterator, Optional

import pyarrow.parquet as pq

from .common import (StepBuilder, command_of_ai_text, dumps, make_run, openai_messages_to_steps,
                     text_of)

DATA_ROOT = os.environ.get("TRAJ_DATA_ROOT", "/home/qq/data6/raw")

SOURCES = {
    # name: (agent_type, framework)
    "nebius_sweagent": ("coding", "SWE-agent"),
    "swegym_openhands": ("coding", "OpenHands"),
    "tau_agentsuite": ("tool_dialogue", "tau-bench"),
    "tau_sierra": ("tool_dialogue", "tau-bench"),
    "webarena_infinity": ("web", "browser-use"),
    "gelato_osworld": ("computer_use", "OSWorld"),
    "sql_react": ("sql", "react-sql-v1"),
    "rebench_openhands": ("coding", "OpenHands"),
    "sweagent_s3": ("coding", "SWE-agent"),
}


def _want(keys: Optional[set], rid: str) -> bool:
    return keys is None or rid in keys


def list_keys(source: str, root: str = DATA_ROOT) -> list[str]:
    """All run ids of a source (cheap listing: no step conversion)."""
    if source == "nebius_sweagent":
        out = []
        for fi, f in enumerate(sorted(glob.glob(f"{root}/nebius__SWE-agent-trajectories/data/*.parquet"))):
            n = pq.ParquetFile(f).metadata.num_rows
            out += ["%s:%02d-%05d" % (source, fi, i) for i in range(n)]
        return out
    if source == "swegym_openhands":
        out = []
        for fi, f in enumerate(sorted(glob.glob(f"{root}/SWE-Gym__OpenHands-Sampled-Trajectories/data/*.parquet"))):
            n = pq.ParquetFile(f).metadata.num_rows
            out += ["%s:%02d-%05d" % (source, fi, i) for i in range(n)]
        return out
    if source == "tau_agentsuite":
        out = []
        for f in sorted(glob.glob(f"{root}/AgentSuite__tau-bench-trajectories/*.jsonl")):
            name = os.path.basename(f)[:-6]
            with open(f, "rb") as fh:
                out += ["%s:%s:%03d" % (source, name, i) for i, _ in enumerate(fh)]
        return out
    if source == "tau_sierra":
        out = []
        for f in sorted(glob.glob(f"{root}/sierra__tau-bench/historical_trajectories/*.json")):
            name = os.path.basename(f)[:-5]
            out += ["%s:%s:%03d" % (source, name, i) for i in range(len(json.load(open(f))))]
        return out
    if source == "webarena_infinity":
        base = f"{root}/git/webarena-infinity-trajectories/data"
        return ["%s:%s" % (source, os.path.relpath(os.path.dirname(f), base))
                for f in sorted(glob.glob(f"{base}/*/*/*/history.json"))]
    if source == "gelato_osworld":
        base = f"{root}/git/gelato-osworld-agent-trajectories"
        return ["%s:%s" % (source, os.path.relpath(os.path.dirname(f), base))
                for f in sorted(glob.glob(f"{base}/*/*/*/*/traj.jsonl"))]
    if source == "rebench_openhands":
        out = []
        pf = pq.ParquetFile(f"{root}/nebius__SWE-rebench-openhands-trajectories/trajectories.parquet")
        return ["%s:%05d" % (source, i) for i in range(pf.metadata.num_rows)]
    if source == "sweagent_s3":
        base = f"{root}/swebench_s3/verified"
        return ["%s:%s" % (source, os.path.relpath(f, base)[:-5]) for f in sorted(glob.glob(f"{base}/*/trajs/*.traj"))]
    if source == "sql_react":
        base = f"{root}/sql_traces"
        return ["%s:%s" % (source, os.path.relpath(os.path.dirname(f), base))
                for f in sorted(glob.glob(f"{base}/*/*/trace.jsonl")) + sorted(glob.glob(f"{base}/*/*/*/trace.jsonl"))]
    raise KeyError(source)


def iter_nebius(keys: Optional[set] = None, root: str = DATA_ROOT) -> Iterator[dict]:
    src = "nebius_sweagent"
    for fi, f in enumerate(sorted(glob.glob(f"{root}/nebius__SWE-agent-trajectories/data/*.parquet"))):
        pf = pq.ParquetFile(f)
        row = 0
        for g in range(pf.num_row_groups):
            n = pf.metadata.row_group(g).num_rows
            ids = ["%s:%02d-%05d" % (src, fi, row + i) for i in range(n)]
            if keys is not None and not any(i in keys for i in ids):
                row += n
                continue
            for i, r in enumerate(pf.read_row_group(g).to_pylist()):
                rid = ids[i]
                if not _want(keys, rid):
                    continue
                sb = StepBuilder()
                first_user = True
                for m in r["trajectory"]:
                    role = m["role"]
                    if role == "system":
                        sb.add("system", "message", m.get("system_prompt") or m.get("text"))
                    elif role == "user":
                        sb.add("user", "message" if first_user else "observation", m.get("text"))
                        first_user = False
                    else:  # "ai"
                        t = m.get("text") or ""
                        sb.add("assistant", "message", t)
                        word, rest = command_of_ai_text(t)
                        if word:
                            sb.add("assistant", "tool_call", None, word, rest)
                yield make_run(run_id=rid, source=src, agent_type="coding", framework="SWE-agent",
                               model=r["model_name"], task_id=r["instance_id"], resolved=r["target"],
                               reward=None, status=r["exit_status"],
                               meta={"has_patch": bool(r.get("generated_patch"))}, steps=sb.steps)
            row += n


def iter_openhands(keys: Optional[set] = None, root: str = DATA_ROOT) -> Iterator[dict]:
    src = "swegym_openhands"
    for fi, f in enumerate(sorted(glob.glob(f"{root}/SWE-Gym__OpenHands-Sampled-Trajectories/data/*.parquet"))):
        pf = pq.ParquetFile(f)
        row = 0
        for g in range(pf.num_row_groups):
            n = pf.metadata.row_group(g).num_rows
            ids = ["%s:%02d-%05d" % (src, fi, row + i) for i in range(n)]
            if keys is not None and not any(i in keys for i in ids):
                row += n
                continue
            for i, r in enumerate(pf.read_row_group(g).to_pylist()):
                rid = ids[i]
                if not _want(keys, rid):
                    continue
                rn = r.get("run_id") or ""
                yield make_run(run_id=rid, source=src, agent_type="coding", framework="OpenHands",
                               model=rn.split("_maxiter")[0] or None, task_id=r["instance_id"],
                               resolved=r.get("resolved"), reward=None, status=None,
                               meta={"native_run_id": rn}, steps=openai_messages_to_steps(r["messages"]))
            row += n


def iter_rebench_openhands(keys: Optional[set] = None, root: str = DATA_ROOT) -> Iterator[dict]:
    src = "rebench_openhands"
    pf = pq.ParquetFile(f"{root}/nebius__SWE-rebench-openhands-trajectories/trajectories.parquet")
    row = 0
    for batch in pf.iter_batches(batch_size=100):  # small batches: the rows are large
        n = batch.num_rows
        ids = ["%s:%05d" % (src, row + i) for i in range(n)]
        if keys is not None and not any(i in keys for i in ids):
            row += n
            continue
        for i, r in enumerate(batch.to_pylist()):
            rid = ids[i]
            if not _want(keys, rid):
                continue
            yield make_run(run_id=rid, source=src, agent_type="coding", framework="OpenHands",
                           model="Qwen3-Coder-480B-A35B-Instruct", task_id=r["instance_id"],
                           resolved=(str(r.get("resolved")) in ("1", "1.0", "True")), reward=None,
                           status=r.get("exit_status"), meta={"repo": r.get("repo"), "trajectory_id": r.get("trajectory_id")},
                           steps=openai_messages_to_steps(r["trajectory"]))
        row += n


def iter_sweagent_s3(keys: Optional[set] = None, root: str = DATA_ROOT) -> Iterator[dict]:
    src = "sweagent_s3"
    base = f"{root}/swebench_s3/verified"
    resolved_cache: dict = {}
    for f in sorted(glob.glob(f"{base}/*/trajs/*.traj")):
        rel = os.path.relpath(f, base)[:-5]
        rid = "%s:%s" % (src, rel)
        if not _want(keys, rid):
            continue
        sub, _, inst = rel.split("/trajs/")[0], None, os.path.basename(rel)
        if sub not in resolved_cache:
            rp = f"{root}/swebench_s3/results/{sub}/results.json"
            resolved_cache[sub] = set(json.load(open(rp)).get("resolved", [])) if os.path.exists(rp) else None
        d = json.load(open(f, encoding="utf-8"))
        hist = d.get("history") or []
        sb = StepBuilder()
        for m in hist[:2]:
            if m.get("role") in ("system", "user"):
                sb.add(m["role"], "message", text_of(m.get("content")))
        for t in d.get("trajectory") or []:
            if t.get("thought"):
                sb.add("assistant", "message", t["thought"])
            act = (t.get("action") or "").strip()
            if act:
                word, _, rest = act.partition(" ")
                word = word.split("\n", 1)[0]
                sb.add("assistant", "tool_call", None, word, act[len(word):].strip() or None)
            if t.get("observation") is not None:
                sb.add("user", "observation", str(t["observation"]))
        info = d.get("info") or {}
        res = resolved_cache[sub]
        yield make_run(run_id=rid, source=src, agent_type="coding", framework="SWE-agent",
                       model=sub.split("_", 2)[-1], task_id=inst, resolved=None if res is None else inst in res,
                       reward=None, status=info.get("exit_status"), meta={"submission": sub}, steps=sb.steps)


def iter_tau_agentsuite(keys: Optional[set] = None, root: str = DATA_ROOT) -> Iterator[dict]:
    src = "tau_agentsuite"
    for f in sorted(glob.glob(f"{root}/AgentSuite__tau-bench-trajectories/*.jsonl")):
        name = os.path.basename(f)[:-6]
        with open(f, encoding="utf-8") as fh:
            for i, line in enumerate(fh):
                rid = "%s:%s:%03d" % (src, name, i)
                if not _want(keys, rid):
                    continue
                r = json.loads(line)
                ev = r.get("eval_result") or {}
                meta = r.get("meta") or {}
                yield make_run(run_id=rid, source=src, agent_type="tool_dialogue", framework="tau-bench",
                               model=r.get("model_path"), task_id="%s:%s" % (r.get("task_name"), meta.get("id")),
                               resolved=ev.get("score") == 1.0 if "score" in ev else meta.get("is_correct"),
                               reward=ev.get("score"), status=meta.get("finish_reason"),
                               meta={"user_model": r.get("user_model_path"), "task_name": r.get("task_name")},
                               steps=openai_messages_to_steps(r["messages"]))


def iter_tau_sierra(keys: Optional[set] = None, root: str = DATA_ROOT) -> Iterator[dict]:
    src = "tau_sierra"
    for f in sorted(glob.glob(f"{root}/sierra__tau-bench/historical_trajectories/*.json")):
        name = os.path.basename(f)[:-5]
        model, _, env = name.rpartition("-")
        for i, r in enumerate(json.load(open(f, encoding="utf-8"))):
            rid = "%s:%s:%03d" % (src, name, i)
            if not _want(keys, rid):
                continue
            yield make_run(run_id=rid, source=src, agent_type="tool_dialogue", framework="tau-bench",
                           model=model, task_id="%s:%s" % (env, r["task_id"]), resolved=r["reward"] == 1.0,
                           reward=r["reward"], status=None, meta={"trial": r.get("trial"), "env": env},
                           steps=openai_messages_to_steps(r["traj"]))


def iter_webarena(keys: Optional[set] = None, root: str = DATA_ROOT) -> Iterator[dict]:
    src = "webarena_infinity"
    base = f"{root}/git/webarena-infinity-trajectories/data"
    for f in sorted(glob.glob(f"{base}/*/*/*/history.json")):
        rel = os.path.relpath(os.path.dirname(f), base)
        rid = "%s:%s" % (src, rel)
        if not _want(keys, rid):
            continue
        model, env, task = rel.split("/")
        hist = json.load(open(f, encoding="utf-8")).get("history", [])
        res_path = os.path.join(os.path.dirname(f), "result.json")
        res = json.load(open(res_path, encoding="utf-8")) if os.path.exists(res_path) else {}
        sb = StepBuilder()
        sb.add("user", "message", res.get("instruction"))
        for h in hist:
            mo = h.get("model_output") or {}
            note = {k: mo.get(k) for k in ("evaluation_previous_goal", "memory", "next_goal", "thinking") if mo.get(k)}
            if note:
                sb.add("assistant", "message", dumps(note))
            for a in mo.get("action") or []:
                if isinstance(a, dict) and a:
                    name = next(iter(a))
                    sb.add("assistant", "tool_call", None, name, dumps(a[name]))
            obs = []
            for r in h.get("result") or []:
                if r.get("extracted_content"):
                    obs.append(str(r["extracted_content"]))
                if r.get("error"):
                    obs.append("ERROR: %s" % r["error"])
            if obs:
                sb.add("tool", "observation", "\n".join(obs))
        yield make_run(run_id=rid, source=src, agent_type="web", framework="browser-use", model=model,
                       task_id="%s/%s" % (env, task), resolved=res.get("passed"), reward=None,
                       status="done" if res.get("is_done") else "not_done",
                       meta={"difficulty": res.get("difficulty"), "elapsed": res.get("elapsed")}, steps=sb.steps)


def iter_osworld(keys: Optional[set] = None, root: str = DATA_ROOT) -> Iterator[dict]:
    src = "gelato_osworld"
    base = f"{root}/git/gelato-osworld-agent-trajectories"
    for f in sorted(glob.glob(f"{base}/*/*/*/*/traj.jsonl")):
        rel = os.path.relpath(os.path.dirname(f), base)
        rid = "%s:%s" % (src, rel)
        if not _want(keys, rid):
            continue
        model, run, app, task = rel.split("/")
        steps = json.loads(open(f, encoding="utf-8").readline())
        rp = os.path.join(os.path.dirname(f), "result.txt")
        score = None
        if os.path.exists(rp):
            try:
                score = float(open(rp).read().strip())
            except ValueError:
                score = None
        sb = StepBuilder()
        for s in steps:
            if s.get("reasoning"):
                sb.add("assistant", "message", s["reasoning"])
            args = s.get("arguments")
            sb.add("assistant", "tool_call", s.get("command"), s.get("name"),
                   args if isinstance(args, str) or args is None else dumps(args))
            if s.get("tool_output") is not None:
                sb.add("tool", "observation", str(s["tool_output"]))
        yield make_run(run_id=rid, source=src, agent_type="computer_use", framework="OSWorld", model=model,
                       task_id="%s/%s" % (app, task), resolved=None if score is None else score >= 1.0,
                       reward=score, status=None, meta={"run": run, "app": app}, steps=sb.steps)


def iter_sql(keys: Optional[set] = None, root: str = DATA_ROOT) -> Iterator[dict]:
    src = "sql_react"
    base = f"{root}/sql_traces"
    for f in sorted(glob.glob(f"{base}/*/*/trace.jsonl")) + sorted(glob.glob(f"{base}/*/*/*/trace.jsonl")):
        rel = os.path.relpath(os.path.dirname(f), base)
        rid = "%s:%s" % (src, rel)
        if not _want(keys, rid):
            continue
        sb = StepBuilder()
        task = rel.split("/")[1]
        status = None
        for line in open(f, encoding="utf-8"):
            e = json.loads(line)
            if e["type"] == "start":
                for m in e["messages"]:
                    sb.add(m["role"], "message", m["content"])
            elif e["type"] == "llm":
                sb.add("assistant", "message", e["content"])
            elif e["type"] == "tool":
                if e.get("tool") and e["tool"] != "final_answer":
                    sb.add("assistant", "tool_call", None, e["tool"], e.get("input"))
                if e.get("tool") != "final_answer":
                    sb.add("tool", "observation", e.get("obs"))
            elif e["type"] == "end":
                status = e.get("status")
        yield make_run(run_id=rid, source=src, agent_type="sql", framework="react-sql-v1", model="qwen2.5-coder-32b-instruct-awq",
                       task_id=task, resolved=None, reward=None, status=status, meta={"group": rel.split("/")[0]},
                       steps=sb.steps)


CONVERTERS = {
    "nebius_sweagent": iter_nebius, "swegym_openhands": iter_openhands, "tau_agentsuite": iter_tau_agentsuite,
    "rebench_openhands": iter_rebench_openhands, "sweagent_s3": iter_sweagent_s3,
    "tau_sierra": iter_tau_sierra, "webarena_infinity": iter_webarena, "gelato_osworld": iter_osworld,
    "sql_react": iter_sql,
}


def iter_source(source: str, keys: Optional[set] = None, root: str = DATA_ROOT) -> Iterator[dict]:
    return CONVERTERS[source](keys, root)
