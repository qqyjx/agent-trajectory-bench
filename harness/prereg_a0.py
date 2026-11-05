"""Amendment A0: schema, loader and the checks of a registered run (PREREG v1, header and section 3).

`docs/prereg/A0.json` is written by amendment A0, before the first registered block, and committed:
{
  "schema": 1,
  "prereg_commit": 40 hex digits, the commit whose docs/prereg/PREREG_V1.md is registered; PREREG_MERGED must equal it,
  "code_id":       64 hex digits, the code identifier (`harness.codeid`),
  "params_sha256": 64 hex digits, sha256 of the query-parameter file,
  "cores":         the 16 logical cores of the timing run, a list of integers or a spec such as "3-8,10-19",
  "k":             {"duckdb": 4, "parquet": 4, "clickhouse": 4, "postgres": 4, "sqlite": 4, "jsonl_zstd": 4},
  "plan":          {"path": "docs/prereg/plan_v1.json", "sha256": 64 hex digits},   (path relative to the repository)
                   the plan must name only the registered scale points (s001, s010, s100 and the copy x<k> with the k of
                   the engine), only the variants of section 4, and cover every cell the PREREG requires (`plan_problems`)
  "x2_postgres":   optional boolean, default true. false: pg_trgm could not be installed on the timing host's
                   PostgreSQL 16.2 before A0; the driver drops the postgres/L2/trgm block from the plan and records
                   the exclusion (env record "excluded"); X2 and P5 then exclude PostgreSQL.
}
The registered run refuses unless everything below holds (`check_registered_run`):
 - PREREG_MERGED equals A0's prereg_commit, which contains docs/prereg/PREREG_V1.md and is an ancestor of HEAD;
 - A0.json is committed and unmodified; its code_id equals the code identifier of the tree and the content of
   docs/prereg/REGISTERED_CODE_ID; the params file and the plan file have the registered sha256;
 - --cores names exactly the registered 16 distinct logical cores, all on NUMA node 0 (read from sysfs now);
 - the thread count is 16 and ENGINE_THREADS is unset or 16;
 - one round, 1 warm-up run, 5 timed runs, timeout 600 s, load limit 16, all queries;
 - the host guard environment carries the limits of PREREG section 3 (/data free >= 200 GB, directory <= 400 GB,
   host available memory >= 16 GB, resident memory <= 48 GB) and the process runs under `harness.hostguard`;
 - the interference thresholds are the registered ones (foreign disk I/O 20 MB/s, foreign CPU 4 cores).
The values written by the PREREG text itself (engine versions, limits, protocol numbers) are constants here.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import subprocess

NODE0_CPULIST = "/sys/devices/system/node/node0/cpulist"
A0_RELPATH = os.path.join("docs", "prereg", "A0.json")
PREREG_RELPATH = "docs/prereg/PREREG_V1.md"
ENGINES = ("duckdb", "parquet", "clickhouse", "postgres", "sqlite", "jsonl_zstd")

REGISTERED = {
    "threads": 16,
    "n_cores": 16,
    "rounds": 1,
    "warm": 1,
    "timed": 5,
    "timeout_s": 600.0,
    "load_limit": 16.0,
    "hostguard": {"HOSTGUARD_MIN_FREE_GB": 200.0, "HOSTGUARD_MAX_DIR_GB": 400.0, "HOSTGUARD_MIN_AVAIL_GB": 16.0,
                  "HOSTGUARD_MAX_RSS_GB": 48.0},
    "max_foreign_io_mbps": 20.0,
    "max_foreign_cpu_cores": 4.0,
    "python": "3.10.21",
    "engine_versions": {"duckdb": "duckdb 1.5.6", "parquet": "duckdb 1.5.6", "sqlite": "sqlite 3.53.1",
                        "postgres": "postgresql 16.2", "clickhouse": "clickhouse 26.8.32.14"},
}

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_HEX40 = re.compile(r"^[0-9a-f]{40}$")

POINT_SCALES = ("s001", "s010", "s100")
BASE_BLOCKS = [(e, l) for e in ("duckdb", "parquet", "clickhouse", "postgres", "sqlite") for l in ("L1", "L2", "L3")] + [("jsonl_zstd", "L1")]
ABLATION_SCALE = "s100"  # the point of the predictions (P5); ablation blocks run there only (PREREG section 4)


def copy_scale(k: int) -> str:
    """Name of the k-fold copy (`harness.scale.gen --replica k` writes OUT/x<k>)."""
    return "x%d" % k


def allowed_scales(engine: str, a0: dict) -> set:
    return set(POINT_SCALES) | {copy_scale(a0["k"][engine])}


def required_cells(a0: dict) -> set:
    """{(engine, layout, variant, scale)} the registered run must cover: every base block on s001, s010, s100 and
    the copy x<k>; every ablation block on s100 (PostgreSQL X2 only when A0 has x2_postgres true)."""
    from harness.engines.variants import ABLATIONS
    out = {(e, l, None, sc) for e, l in BASE_BLOCKS for sc in allowed_scales(e, a0)}
    for e, l, v in ABLATIONS:
        if v == "trgm" and not a0.get("x2_postgres", True):
            continue
        out.add((e, l, v, ABLATION_SCALE))
    return out


def plan_problems(plan: list, a0: dict) -> list:
    """Problems of a plan (list of schedule.Key) against A0: unknown variants, scales outside the registered set
    (with the k of the engine), and missing cells."""
    from harness.engines.variants import ABLATIONS
    out = []
    known = {(e, l, v) for e, l, v in ABLATIONS} | {(e, l, None) for e, l in BASE_BLOCKS}
    have = set()
    for k in plan:
        if (k.engine, k.layout, k.variant) not in known:
            out.append("block %s/%s variant %s is not a registered block (section 4)" % (k.engine, k.layout, k.variant))
            continue
        ok = allowed_scales(k.engine, a0) if k.variant is None else {ABLATION_SCALE}  # section 4: X1-X4 on the 100% point only
        if k.scale not in ok:
            out.append("block %s/%s scale %s is not registered for %s (A0 k=%d: scales %s)" % (
                k.engine, k.layout, k.scale, k.engine, a0["k"][k.engine], sorted(ok)))
        if k.round != 1:
            out.append("block %s/%s/%s has round %s, a registered run has one round" % (k.engine, k.layout, k.scale, k.round))
        have.add((k.engine, k.layout, k.variant, k.scale))
    missing = sorted(required_cells(a0) - have, key=str)
    if missing:
        out.append("%d required cells are not in the plan, first: %s" % (len(missing), missing[:4]))
    return out


class A0Error(SystemExit):
    pass


def parse_core_list(spec) -> list:
    """'3-8,10-19' or [3, 4, ...] -> sorted list; raises ValueError on duplicates, reversed ranges and non-integers."""
    if isinstance(spec, (list, tuple)):
        out = [int(x) for x in spec]
    else:
        out = []
        for part in str(spec).split(","):
            part = part.strip()
            if not part:
                continue
            if "-" in part:
                a, b = part.split("-")
                if int(a) > int(b):
                    raise ValueError("reversed range %r" % part)
                out += list(range(int(a), int(b) + 1))
            else:
                out.append(int(part))
    if len(out) != len(set(out)):
        raise ValueError("duplicate cores in %r" % (spec,))
    return sorted(out)


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 22), b""):
            h.update(b)
    return h.hexdigest()


def schema_problems(d) -> list:
    out = []
    if not isinstance(d, dict):
        return ["A0.json is not an object"]
    unknown = set(d) - {"schema", "prereg_commit", "code_id", "params_sha256", "cores", "k", "plan", "x2_postgres"}
    if unknown:
        out.append("unknown fields %s (A0 may write only code id, k, cores, params file, plan file)" % sorted(unknown))
    if d.get("schema") != 1:
        out.append("schema must be 1")
    if not (isinstance(d.get("prereg_commit"), str) and _HEX40.match(d["prereg_commit"])):
        out.append("prereg_commit must be 40 hex digits")
    for f in ("code_id", "params_sha256"):
        if not (isinstance(d.get(f), str) and _HEX64.match(d[f])):
            out.append("%s must be 64 hex digits" % f)
    try:
        cores = parse_core_list(d.get("cores"))
        if len(cores) != REGISTERED["n_cores"]:
            out.append("cores must name %d distinct logical cores, got %d" % (REGISTERED["n_cores"], len(cores)))
    except (ValueError, TypeError) as e:
        out.append("cores: %s" % e)
    k = d.get("k")
    if not isinstance(k, dict) or set(k) != set(ENGINES) or not all(isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 4 for v in k.values()):
        out.append("k must give an integer 1..4 for each of %s" % list(ENGINES))
    if "x2_postgres" in d and not isinstance(d["x2_postgres"], bool):
        out.append("x2_postgres must be true or false")
    plan = d.get("plan")
    if not isinstance(plan, dict) or not isinstance(plan.get("path"), str) or not (isinstance(plan.get("sha256"), str) and _HEX64.match(plan["sha256"])):
        out.append("plan must be {'path': ..., 'sha256': 64 hex digits}")
    return out


def load(path: str) -> dict:
    """Read and validate A0.json; raises A0Error (a SystemExit) listing every problem."""
    try:
        d = json.load(open(path))
    except (OSError, ValueError) as e:
        raise A0Error("registered timing needs a readable %s: %s" % (path, e))
    problems = schema_problems(d)
    if problems:
        raise A0Error("%s is invalid:\n  " % path + "\n  ".join(problems))
    d = dict(d)
    d["cores"] = parse_core_list(d["cores"])
    d.setdefault("x2_postgres", True)
    return d


def apply_exclusions(plan: list, a0) -> tuple:
    """(plan without the excluded blocks, [{block, reason}]). A0 with x2_postgres false drops postgres/*/trgm."""
    if a0 is None or a0.get("x2_postgres", True):
        return list(plan), []
    reason = "A0 x2_postgres=false: pg_trgm is not available on the timing host's PostgreSQL; X2 and P5 exclude PostgreSQL"
    gone = [k for k in plan if k.engine == "postgres" and k.variant == "trgm"]
    return [k for k in plan if k not in gone], [{"block": k._asdict(), "reason": reason} for k in gone]


def _git(repo, *args):
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True)


def check_prereg_commit(repo: str, commit: str) -> str:
    """The full hash of `commit`, which must contain docs/prereg/PREREG_V1.md and be an ancestor of HEAD."""
    r = _git(repo, "rev-parse", "--verify", "--quiet", commit + "^{commit}")
    if r.returncode:
        raise A0Error("PREREG_MERGED=%r is not a commit of this repository" % commit)
    full = r.stdout.strip()
    if _git(repo, "cat-file", "-e", "%s:%s" % (full, PREREG_RELPATH)).returncode:
        raise A0Error("PREREG_MERGED %s does not contain %s" % (full[:12], PREREG_RELPATH))
    if _git(repo, "merge-base", "--is-ancestor", full, "HEAD").returncode:
        raise A0Error("PREREG_MERGED %s is not an ancestor of HEAD" % full[:12])
    if _git(repo, "merge-base", "--is-ancestor", full, "origin/main").returncode:
        raise A0Error("PREREG_MERGED %s is not reachable from origin/main (not merged)" % full[:12])
    # the registration text may only grow by appended amendments after the merge
    at_commit = _git(repo, "show", "%s:%s" % (full, PREREG_RELPATH)).stdout
    at_head = _git(repo, "show", "HEAD:%s" % PREREG_RELPATH).stdout
    if not at_head.startswith(at_commit):
        raise A0Error("%s at HEAD is not the registered text of %s plus appended amendments" % (PREREG_RELPATH, full[:12]))
    return full


def check_cores(spec: str, a0_cores: list, cpulist_path: str = None, n: int = REGISTERED["n_cores"]) -> list:
    """Exactly `n` distinct logical cores, all in the node-0 cpulist read now, equal to A0's list."""
    cpulist_path = cpulist_path or NODE0_CPULIST  # read at call time
    try:
        mine = parse_core_list(spec)
    except (ValueError, TypeError) as e:
        raise A0Error("--cores %r: %s" % (spec, e))
    if len(mine) != n:
        raise A0Error("--cores must name exactly %d distinct logical cores, got %d" % (n, len(mine)))
    try:
        node0 = set(parse_core_list(open(cpulist_path).read().strip()))
    except (OSError, ValueError) as e:
        raise A0Error("cannot read the NUMA node 0 cpulist %s: %s" % (cpulist_path, e))
    off = sorted(set(mine) - node0)
    if off:
        raise A0Error("cores %s are not on NUMA node 0 (%s)" % (off, open(cpulist_path).read().strip()))
    if mine != sorted(a0_cores):
        raise A0Error("--cores %s differ from the cores in A0.json %s" % (mine, sorted(a0_cores)))
    return mine


def _wrapped(env) -> bool:
    """True if this process runs under harness.hostguard (the wrapper's pid is an ancestor)."""
    import psutil
    pid = env.get("HOSTGUARD_WRAPPER_PID")
    if not pid or not pid.isdigit() or not env.get("HOSTGUARD_PAUSE_FILE") or not env.get("HOSTGUARD_EVENTS"):
        return False
    try:
        p = psutil.Process(os.getpid())
        while p is not None:
            if p.pid == int(pid):
                return True
            p = p.parent()
    except psutil.Error:
        pass
    return False


def check_registered_run(repo: str, *, prereg_commit: str, params_path: str, plan_path: str, cores_spec: str, rounds: int,
                         warm: int, timed: int, timeout: float, load_limit: float, queries_all: bool,
                         max_foreign_io_mbps, max_foreign_cpu_cores, env=None, a0_path: str = None,
                         cpulist_path: str = None, threads: int = None) -> dict:
    """Refuse (A0Error) unless every registered value matches. Returns A0 with the resolved `prereg_commit`."""
    env = os.environ if env is None else env
    problems = []

    def need(cond, msg):
        if not cond:
            problems.append(msg)

    a0_path = a0_path or os.path.join(repo, A0_RELPATH)
    full = check_prereg_commit(repo, prereg_commit)
    a0 = load(a0_path)
    need(full == a0["prereg_commit"], "PREREG_MERGED %s is not the prereg_commit of A0.json (%s)" % (full[:12], a0["prereg_commit"][:12]))
    rel = os.path.relpath(a0_path, repo)
    need(_git(repo, "ls-files", "--error-unmatch", rel).returncode == 0, "%s is not committed" % rel)
    need(not _git(repo, "status", "--porcelain", "--", rel).stdout.strip(), "%s has uncommitted changes" % rel)
    from harness import codeid
    try:
        got = codeid.check_registered(repo)
        need(got == a0["code_id"], "code identifier %s differs from A0.json code_id %s" % (got, a0["code_id"]))
    except SystemExit as e:
        problems.append(str(e.code))
    need(bool(params_path) and os.path.exists(params_path) and sha256_file(params_path) == a0["params_sha256"],
         "the params file does not have the sha256 in A0.json")
    plan_abs = os.path.join(repo, a0["plan"]["path"])
    need(bool(plan_path) and os.path.abspath(plan_path) == os.path.abspath(plan_abs),
         "--plan must be the plan file of A0.json (%s)" % a0["plan"]["path"])
    need(os.path.exists(plan_abs) and sha256_file(plan_abs) == a0["plan"]["sha256"], "the plan file does not have the sha256 in A0.json")
    if os.path.exists(plan_abs):
        from harness.bench import schedule
        try:
            problems += plan_problems(schedule.load_plan(plan_abs), a0)
        except (ValueError, KeyError) as e:
            problems.append("plan file: %s" % e)
    try:
        check_cores(cores_spec, a0["cores"], cpulist_path)
    except A0Error as e:
        problems.append(str(e.code))
    R = REGISTERED
    th = threads if threads is not None else len(os.sched_getaffinity(0))
    need(th == R["threads"], "thread count %s is not %d" % (th, R["threads"]))
    need(env.get("ENGINE_THREADS") in (None, "", str(R["threads"])), "ENGINE_THREADS must be unset or %d" % R["threads"])
    need(rounds == R["rounds"], "--rounds must be %d" % R["rounds"])
    need(warm == R["warm"] and timed == R["timed"], "--warm/--timed must be %d/%d" % (R["warm"], R["timed"]))
    need(float(timeout) == R["timeout_s"], "--timeout must be %g" % R["timeout_s"])
    need(float(load_limit) == R["load_limit"], "--load-limit must be %g" % R["load_limit"])
    need(queries_all, "--queries must not restrict the query set")
    need(max_foreign_io_mbps in (None, R["max_foreign_io_mbps"]) and max_foreign_cpu_cores in (None, R["max_foreign_cpu_cores"]),
         "interference thresholds must be %g MB/s and %g cores" % (R["max_foreign_io_mbps"], R["max_foreign_cpu_cores"]))
    need(bool(env.get("HOSTGUARD_ROOT")), "HOSTGUARD_ROOT is not set (scripts/icde5_3090_env.sh)")
    for k, v in R["hostguard"].items():
        try:
            need(float(env.get(k, "nan")) == v, "%s must be %g (is %s)" % (k, v, env.get(k)))
        except ValueError:
            problems.append("%s is not a number" % k)
    need(bool(env.get("HOSTGUARD_FS")), "HOSTGUARD_FS is not set")
    need(_wrapped(env), "the run is not under python -m harness.hostguard (memory ceiling and pause requests need the wrapper)")
    need(platform.python_version() == R["python"], "Python %s is not the registered %s" % (platform.python_version(), R["python"]))
    if problems:
        raise A0Error("registered run refused:\n  " + "\n  ".join(problems))
    a0["prereg_commit"] = full
    a0["plan_file"] = plan_abs
    return a0


def check_engine_version(engine: str, version: str) -> None:
    """Refuse a block whose engine version differs from the registered one (JSONL is recorded, not pinned)."""
    want = REGISTERED["engine_versions"].get(engine)
    if want is not None and version != want:
        raise A0Error("engine %s reports %r, registered %r" % (engine, version, want))
