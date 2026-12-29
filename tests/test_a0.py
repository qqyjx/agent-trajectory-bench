"""F3, F4: a registered run reads docs/prereg/A0.json and refuses unless every registered value matches."""
import json
import os
import shutil
import subprocess

import pytest

from harness import codeid, prereg_a0
from harness.prereg_a0 import A0Error
from tests.cores import can_pin

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORES = "0-15"
needs_16_cores = pytest.mark.skipif(not can_pin(set(range(16))), reason="the registered run uses 16 cores; this host does not offer cores 0 to 15")


def git(repo, *a):
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True, capture_output=True)


@pytest.fixture
def reg(tmp_path, monkeypatch):
    """A repository that holds what a registered run reads, with a committed A0.json that matches it."""
    repo = tmp_path / "repo"
    (repo / "docs" / "prereg").mkdir(parents=True)
    (repo / "data" / "splits").mkdir(parents=True)
    (repo / "docs" / "infra").mkdir(parents=True)
    shutil.copytree(os.path.join(REPO, "harness"), repo / "harness", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(os.path.join(REPO, "requirements.lock"), repo / "requirements.lock")
    shutil.copy(os.path.join(REPO, "data", "splits", "dev_runs.json"), repo / "data" / "splits" / "dev_runs.json")
    shutil.copytree(os.path.join(REPO, "docs", "infra", "source_manifests"), repo / "docs" / "infra" / "source_manifests")
    (repo / "docs" / "prereg" / "PREREG_V1.md").write_text("# prereg\n")
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    prereg_commit = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    params = tmp_path / "params.json"
    params.write_text(json.dumps({"run": "r"}))
    plan = repo / "docs" / "prereg" / "plan_v1.json"
    plan.write_text(json.dumps({"schema": 1, "blocks": [{"engine": "duckdb", "layout": "L2", "scale": "s001"}]}))
    (repo / "docs" / "prereg" / "REGISTERED_CODE_ID").write_text("x\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "plan")
    cid = codeid.code_id(str(repo))
    (repo / "docs" / "prereg" / "REGISTERED_CODE_ID").write_text(cid + "\n")
    a0 = {"schema": 1, "prereg_commit": prereg_commit, "code_id": cid, "params_sha256": prereg_a0.sha256_file(str(params)), "cores": CORES,
          "k": {e: 4 for e in prereg_a0.ENGINES}, "plan": {"path": "docs/prereg/plan_v1.json", "sha256": prereg_a0.sha256_file(str(plan))}}
    (repo / "docs" / "prereg" / "A0.json").write_text(json.dumps(a0))
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "A0")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")  # the merged state a registered run checks against
    cpulist = tmp_path / "cpulist"
    cpulist.write_text("0-19,40-59\n")
    monkeypatch.setitem(prereg_a0.REGISTERED, "python", __import__("platform").python_version())
    # the fixture's plan has one block; the real coverage rule is tested with full plans below
    monkeypatch.setattr(prereg_a0, "required_cells", lambda a0: {("duckdb", "L2", None, "s001")})
    env = {"HOSTGUARD_ROOT": "/x", "HOSTGUARD_FS": "/x", "HOSTGUARD_MIN_FREE_GB": "200", "HOSTGUARD_MAX_DIR_GB": "400",
           "HOSTGUARD_MIN_AVAIL_GB": "16", "HOSTGUARD_MAX_RSS_GB": "48", "HOSTGUARD_WRAPPER_PID": str(os.getpid()),
           "HOSTGUARD_PAUSE_FILE": "/x/p", "HOSTGUARD_EVENTS": "/x/e"}
    pinned = os.sched_getaffinity(0)
    try:
        os.sched_setaffinity(0, set(range(16)))
    except OSError:  # the host has none of these cores; the tests that need them carry needs_16_cores
        pass
    yield {"repo": repo, "commit": prereg_commit, "head": subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip(),
           "params": str(params), "plan": str(plan), "env": env, "cpulist": str(cpulist), "a0": a0}
    os.sched_setaffinity(0, pinned)


def call(r, **over):
    kw = dict(prereg_commit=r["commit"], params_path=r["params"], plan_path=r["plan"], cores_spec=CORES, rounds=1, warm=1, timed=5,
              timeout=600, load_limit=16, queries_all=True, max_foreign_io_mbps=None, max_foreign_cpu_cores=None,
              env=r["env"], cpulist_path=r["cpulist"])
    kw.update(over)
    return prereg_a0.check_registered_run(str(r["repo"]), **kw)


@needs_16_cores
def test_a_matching_run_is_accepted(reg):
    a0 = call(reg)
    assert a0["cores"] == list(range(16)) and a0["prereg_commit"] == reg["commit"] and a0["k"]["duckdb"] == 4


@pytest.mark.parametrize("name,over,msg", [
    ("rounds", {"rounds": 2}, "--rounds"),
    ("warm", {"warm": 2}, "--warm"),
    ("timeout", {"timeout": 300}, "--timeout"),
    ("load limit", {"load_limit": 8}, "--load-limit"),
    ("query subset", {"queries_all": False}, "--queries"),
    ("threshold", {"max_foreign_io_mbps": 50.0}, "interference thresholds"),
    ("wrong core list", {"cores_spec": "1-16"}, "differ from the cores in A0.json"),
    ("too few cores", {"cores_spec": "0-14"}, "exactly 16"),
    ("duplicate core", {"cores_spec": "0-15,0"}, "duplicate"),
    ("params", {"params_path": "/nonexistent"}, "params file"),
    ("threads", {"threads": 12}, "thread count"),
])
def test_a_deviation_is_refused(reg, name, over, msg):
    with pytest.raises(A0Error, match=msg):
        call(reg, **over)


def test_cores_must_be_16_distinct_cores_on_node_0_and_equal_to_a0(reg, tmp_path):
    # a copy of the PROCTOR pin list or a typo with a core of node 1
    node0 = tmp_path / "node0"
    node0.write_text("0-9,40-49\n")
    with pytest.raises(A0Error, match="not on NUMA node 0"):
        call(reg, cpulist_path=str(node0))
    for spec in ("3-8,10-19,20", "20-35", "0-15,16"):
        with pytest.raises(A0Error):
            call(reg, cores_spec=spec)
    full = tmp_path / "full"
    full.write_text("0-19,40-59\n")
    assert prereg_a0.check_cores("0-15", list(range(16)), str(full)) == list(range(16))
    with pytest.raises(A0Error, match="not on NUMA node 0"):
        prereg_a0.check_cores("24-39", list(range(24, 40)), str(full))  # node 1 (PROCTOR's cores)


@needs_16_cores
def test_the_node_0_list_is_read_at_run_time(reg, tmp_path):
    p = tmp_path / "cl"
    p.write_text("0-7\n")
    with pytest.raises(A0Error, match="not on NUMA node 0"):
        call(reg, cpulist_path=str(p))
    p.write_text("0-15\n")
    call(reg, cpulist_path=str(p))
    p.write_text("0-19,40-59\n")
    call(reg, cpulist_path=str(p))


def test_prereg_commit_must_contain_the_prereg_and_be_an_ancestor_of_head(reg):
    repo = str(reg["repo"])
    with pytest.raises(A0Error, match="not a commit"):
        call(reg, prereg_commit="1")
    with pytest.raises(A0Error, match="not a commit"):
        call(reg, prereg_commit="deadbeef" * 5)
    # a commit that lacks PREREG_V1.md
    git(repo, "checkout", "-q", "--orphan", "other")
    git(repo, "rm", "-rq", "--cached", ".")
    (reg["repo"] / "x.txt").write_text("x")
    git(repo, "add", "x.txt")
    git(repo, "commit", "-q", "-m", "orphan")
    orphan = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    with pytest.raises(A0Error, match="does not contain"):
        prereg_a0.check_prereg_commit(repo, orphan)
    git(repo, "checkout", "-q", "-f", "master") if subprocess.run(["git", "-C", repo, "rev-parse", "--verify", "-q", "master"]).returncode == 0 \
        else git(repo, "checkout", "-q", "-f", "main")
    # a commit that is not an ancestor of HEAD but contains the prereg: a side branch
    git(repo, "checkout", "-q", "-b", "side", reg["commit"])
    (reg["repo"] / "docs" / "prereg" / "PREREG_V1.md").write_text("# changed\n")
    git(repo, "commit", "-q", "-am", "side")
    side = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    git(repo, "checkout", "-q", "-f", reg["head"])
    with pytest.raises(A0Error, match="not an ancestor"):
        prereg_a0.check_prereg_commit(repo, side)
    assert prereg_a0.check_prereg_commit(repo, reg["commit"]) == reg["commit"]


def test_a0_must_be_committed_and_unmodified(reg):
    p = reg["repo"] / "docs" / "prereg" / "A0.json"
    d = json.loads(p.read_text())
    d["k"]["duckdb"] = 3  # edited after the fact
    p.write_text(json.dumps(d))
    with pytest.raises(A0Error, match="uncommitted changes"):
        call(reg)


def test_code_id_in_a0_must_match_the_tree(reg):
    p = reg["repo"] / "docs" / "prereg" / "A0.json"
    d = json.loads(p.read_text())
    d["code_id"] = "0" * 64
    p.write_text(json.dumps(d))
    git(reg["repo"], "commit", "-q", "-am", "wrong id")
    with pytest.raises(A0Error, match="differs from A0.json code_id"):
        call(reg)


def test_plan_file_must_have_the_registered_hash(reg):
    reg["plan"] = str(reg["repo"] / "docs" / "prereg" / "plan_v1.json")
    other = reg["repo"] / "docs" / "prereg" / "plan_v1.json"
    other.write_text(other.read_text().replace("s001", "s010"))
    git(reg["repo"], "commit", "-q", "-am", "plan edited")
    with pytest.raises(A0Error, match="plan file does not have the sha256"):
        call(reg)


def test_hostguard_limits_and_the_wrapper_are_checked(reg):
    for k, v in (("HOSTGUARD_MIN_FREE_GB", "20"), ("HOSTGUARD_MAX_DIR_GB", "90"), ("HOSTGUARD_MIN_AVAIL_GB", "0"), ("HOSTGUARD_MAX_RSS_GB", "64")):
        with pytest.raises(A0Error, match=k):
            call(reg, env={**reg["env"], k: v})
    with pytest.raises(A0Error, match="HOSTGUARD_ROOT"):
        call(reg, env={k: v for k, v in reg["env"].items() if k != "HOSTGUARD_ROOT"})
    with pytest.raises(A0Error, match="not under python -m harness.hostguard"):
        call(reg, env={k: v for k, v in reg["env"].items() if k != "HOSTGUARD_WRAPPER_PID"})
    other = subprocess.Popen(["sleep", "5"])  # a process that is not our ancestor
    try:
        with pytest.raises(A0Error, match="not under python -m harness.hostguard"):
            call(reg, env={**reg["env"], "HOSTGUARD_WRAPPER_PID": str(other.pid)})
    finally:
        other.kill()


def test_engine_threads_override_is_refused(reg):
    with pytest.raises(A0Error, match="ENGINE_THREADS"):
        call(reg, env={**reg["env"], "ENGINE_THREADS": "4"})


def test_engine_version_is_checked():
    prereg_a0.check_engine_version("duckdb", "duckdb 1.5.6")
    prereg_a0.check_engine_version("jsonl_zstd", "anything")
    with pytest.raises(A0Error, match="registered"):
        prereg_a0.check_engine_version("sqlite", "sqlite 3.37.2")


def test_schema_rejects_extra_and_missing_fields(tmp_path):
    good = {"schema": 1, "prereg_commit": "d" * 40, "code_id": "a" * 64, "params_sha256": "b" * 64, "cores": "0-15",
            "k": {e: 4 for e in prereg_a0.ENGINES}, "plan": {"path": "p", "sha256": "c" * 64}}
    assert prereg_a0.schema_problems(good) == []
    assert prereg_a0.schema_problems({**good, "rounds": 3})  # A0 may not write other values
    for field in ("prereg_commit", "code_id", "params_sha256", "cores", "k", "plan"):
        bad = {k: v for k, v in good.items() if k != field}
        assert prereg_a0.schema_problems(bad), field
    assert prereg_a0.schema_problems({**good, "k": {**good["k"], "duckdb": 5}})
    assert prereg_a0.schema_problems({**good, "cores": "0-14"})
    p = tmp_path / "A0.json"
    p.write_text(json.dumps({**good, "cores": "0-14"}))
    with pytest.raises(A0Error, match="exactly|16"):
        prereg_a0.load(str(p))


@needs_16_cores
def test_timing_main_refuses_before_any_work_in_registered_mode(reg, tmp_path, monkeypatch):
    """The driver calls the check: with a bad flag nothing is written."""
    from harness.bench import timing
    monkeypatch.setenv("PREREG_MERGED", reg["commit"])
    monkeypatch.setattr(timing, "REPO", str(reg["repo"]))
    for k, v in reg["env"].items():
        monkeypatch.setenv(k, v)
    out = tmp_path / "o.jsonl"
    with pytest.raises(A0Error, match="--rounds"):
        timing.main(["--data-root", str(tmp_path), "--scales", "s001", "--out", str(out), "--cores", CORES, "--params", reg["params"],
                     "--plan", reg["plan"], "--rounds", "2", "--a0", str(reg["repo"] / "docs" / "prereg" / "A0.json")])
    assert not out.exists()


def registered_setup(reg, tmp_path, monkeypatch):
    """A registered run on a small prep directory: returns the arguments (without --out) and the data root."""
    import shutil as sh

    monkeypatch.setattr(prereg_a0, "ABLATION_SCALE", "s001")  # the small test data has only s001; the rule itself is tested separately

    from harness.bench import interference, timing
    from harness.queries.defs import derive_params
    from tests.test_timing import data_root as _  # noqa: F401
    root = tmp_path / "dr"
    # a development-sized prep directory stands in for the s001 scale point
    src = tmp_path / "unified"
    import pyarrow as pa
    import pyarrow.parquet as pq

    from harness.engines.prep import prepare
    from harness.ingest.export import SCHEMA, run_to_row
    from tests.test_engines import corpus
    for s in ("nebius_sweagent", "swegym_openhands"):
        d = src / s
        d.mkdir(parents=True)
        pq.write_table(pa.Table.from_pylist([run_to_row(r) for r in corpus() if r["source"] == s], schema=SCHEMA), d / "part-0000.parquet")
    prepare(str(src), str(root / "s001" / "prep"))
    params = tmp_path / "params_real.json"
    params.write_text(json.dumps(derive_params(str(root / "s001" / "prep"))))
    repo = reg["repo"]
    plan = repo / "docs" / "prereg" / "plan_v1.json"
    plan.write_text(json.dumps({"schema": 1, "blocks": [{"engine": "duckdb", "layout": "L2", "scale": "s001"},
                                                       {"engine": "parquet", "layout": "L2", "scale": "s001"},
                                                       {"engine": "postgres", "layout": "L2", "scale": "s001", "variant": "trgm"}]}))
    a0p = repo / "docs" / "prereg" / "A0.json"
    a0 = json.loads(a0p.read_text())
    a0["params_sha256"] = prereg_a0.sha256_file(str(params))
    a0["plan"]["sha256"] = prereg_a0.sha256_file(str(plan))
    a0["x2_postgres"] = False  # pg_trgm could not be installed: the trgm block is dropped
    monkeypatch.setattr(prereg_a0, "required_cells", lambda a0: {("duckdb", "L2", None, "s001"), ("parquet", "L2", None, "s001")})
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "plan")
    a0["code_id"] = codeid.code_id(str(repo))  # harness tree unchanged, the plan is outside it
    (repo / "docs" / "prereg" / "REGISTERED_CODE_ID").write_text(a0["code_id"] + "\n")
    a0p.write_text(json.dumps(a0))
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "A0 final")
    # a pre-registration directory: complete-looking data that the registered run must delete and reload
    stale = root / "s001" / "engines" / "duckdb_L2"
    stale.mkdir(parents=True)
    (stale / "stale.txt").write_text("from before the registration")
    monkeypatch.setenv("PREREG_MERGED", reg["commit"])
    monkeypatch.setattr(timing, "REPO", str(repo))
    for k, v in reg["env"].items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("HOSTGUARD_ROOT", str(tmp_path))
    monkeypatch.setenv("HOSTGUARD_FS", str(tmp_path))
    monkeypatch.setenv("HOSTGUARD_PAUSE_FILE", str(tmp_path / "pause.json"))
    monkeypatch.setenv("HOSTGUARD_EVENTS", str(tmp_path / "events.jsonl"))
    monkeypatch.setattr(timing.hostguard, "violation", lambda *a, **k: "")  # this host has less than the registered 16 GB free
    monkeypatch.setattr(prereg_a0, "NODE0_CPULIST", reg["cpulist"])
    monkeypatch.setitem(prereg_a0.REGISTERED["engine_versions"], "duckdb", "duckdb " + __import__("duckdb").__version__)
    monkeypatch.setitem(prereg_a0.REGISTERED["engine_versions"], "parquet", "duckdb " + __import__("duckdb").__version__)
    for k in ("ENGINE_MEM", "CH_MAX_MEMORY", "PG_SHARED_BUFFERS", "PG_EFFECTIVE_CACHE_SIZE", "PG_WORK_MEM", "SQLITE_CACHE_KIB", "ENGINE_THREADS"):
        monkeypatch.delenv(k, raising=False)
    orig = interference.Monitor._finish  # the shared test host may exceed the registered 4 cores: not what this test is about
    monkeypatch.setattr(interference.Monitor, "_finish", lambda self: {**orig(self), "foreign_cpu_cores": 0.0, "foreign_cpu_cores_node0": 0.0, "foreign_io_mbps": 0.0})
    return {"argv": ["--data-root", str(root), "--cores", CORES, "--params", str(params), "--plan", str(plan), "--a0", str(a0p), "--load-limit", "16"],
            "root": root, "stale": stale, "params": params, "plan": plan}


@needs_16_cores
def test_a_registered_run_end_to_end(reg, tmp_path, monkeypatch):
    """Registered mode: reload of every block (stale directories are deleted), markers, thresholds, plan from A0."""
    from harness.bench import interference, timing
    kw = registered_setup(reg, tmp_path, monkeypatch)
    root, stale, plan, params, a0p = kw["root"], kw["stale"], kw["plan"], kw["params"], None
    orig = interference.Monitor._finish  # the shared test host may exceed the registered 4 cores: not what this test is about
    monkeypatch.setattr(interference.Monitor, "_finish", lambda self: {**orig(self), "foreign_cpu_cores": 0.0, "foreign_cpu_cores_node0": 0.0, "foreign_io_mbps": 0.0})
    out = tmp_path / "reg.jsonl"
    timing.main(kw["argv"] + ["--out", str(out)])
    rows = [json.loads(l) for l in open(out)]
    env = rows[0]
    assert env["prereg_merged"] == reg["commit"] and env["k"]["duckdb"] == 4 and env["rerun_invalid"] is True
    assert (env["max_foreign_io_mbps"], env["max_foreign_cpu_cores"]) == (20.0, 4.0)
    assert env["rounds"] == 1 and len(env["plan"]) == 2  # the postgres trgm block of the plan file is not in the run
    assert [e["block"]["variant"] for e in env["excluded"]] == ["trgm"] and "x2_postgres=false" in env["excluded"][0]["reason"]
    assert not [r for r in rows if r.get("engine") == "postgres"]
    before = {r["engine"]: r for r in rows if r["record"] == "block" and r["phase"] == "before"}
    assert before["duckdb"]["rebuilt_because"] == "registered run: reload" and before["duckdb"]["load_seconds"] > 0
    assert before["duckdb"]["load_marker"]["counts"] == before["duckdb"]["verified_counts"]
    assert "load_seconds" not in before["parquet"]  # views over the Parquet files: no ingest
    assert not (stale / "stale.txt").exists()  # the pre-registration directory is gone
    assert not (root / "s001" / "engines" / "duckdb_L2").exists()  # unloaded after the block (disk budget)
    assert [r["status"] for r in rows if r["record"] == "block" and r["phase"] == "after"] == ["done", "done"]
    assert len([r for r in rows if r["record"] == "query"]) == 2 * 19 * 7


def test_the_json_schema_file_agrees_with_the_loader():
    sch = json.load(open(os.path.join(REPO, "docs", "prereg", "A0.schema.json")))
    assert set(sch["required"]) == {"schema", "prereg_commit", "code_id", "params_sha256", "cores", "k", "plan"} and set(sch["properties"]) == set(sch["required"]) | {"x2_postgres"}
    assert set(sch["properties"]["k"]["required"]) == set(prereg_a0.ENGINES)
    assert sch["additionalProperties"] is False


def test_x2_postgres_flag_in_a0():
    from harness.bench.schedule import Key
    plan = [Key("duckdb", "L2", None, "s001", 1), Key("postgres", "L2", "trgm", "s001", 1), Key("sqlite", "L2", "fts", "s001", 1),
            Key("postgres", "L1", "gin", "s001", 1)]
    kept, gone = prereg_a0.apply_exclusions(plan, {"x2_postgres": False})
    assert [k.variant for k in kept] == [None, "fts", "gin"] and [g["block"]["variant"] for g in gone] == ["trgm"]
    assert prereg_a0.apply_exclusions(plan, {"x2_postgres": True}) == (plan, [])
    assert prereg_a0.apply_exclusions(plan, {}) == (plan, [])  # default: included
    assert prereg_a0.apply_exclusions(plan, None) == (plan, [])  # development run
    good = {"schema": 1, "prereg_commit": "d" * 40, "code_id": "a" * 64, "params_sha256": "b" * 64, "cores": "0-15",
            "k": {e: 4 for e in prereg_a0.ENGINES}, "plan": {"path": "p", "sha256": "c" * 64}}
    assert prereg_a0.schema_problems({**good, "x2_postgres": False}) == []
    assert prereg_a0.schema_problems({**good, "x2_postgres": "no"})
    sch = json.load(open(os.path.join(REPO, "docs", "prereg", "A0.schema.json")))
    assert "x2_postgres" in sch["properties"] and "x2_postgres" not in sch["required"]


def full_plan(a0):
    from harness.bench.schedule import Key
    cells = sorted(prereg_a0.required_cells(a0), key=str)
    return [Key(e, l, v, sc, 1) for e, l, v, sc in cells]


A0_K4 = {"k": {e: 4 for e in prereg_a0.ENGINES}, "x2_postgres": True}


def test_the_real_coverage_rule(monkeypatch):
    """R2-3 with the real required_cells."""
    from harness.bench.schedule import Key
    plan = full_plan(A0_K4)
    assert len(plan) == 16 * 4 + 7  # every base block on s001, s010, s100, x4; every ablation block on s100
    assert prereg_a0.plan_problems(plan, A0_K4) == []
    missing = [k for k in plan if not (k.engine == "sqlite" and k.layout == "L3" and k.scale == "s010")]
    probs = prereg_a0.plan_problems(missing, A0_K4)
    assert len(probs) == 1 and "1 required cells" in probs[0] and "sqlite" in probs[0]
    wrong_k = [k._replace(scale="x3") if (k.engine == "duckdb" and k.scale == "x4") else k for k in plan]  # A0 says k = 4
    probs = prereg_a0.plan_problems(wrong_k, A0_K4)
    assert any("scale x3 is not registered for duckdb (A0 k=4" in p for p in probs) and any("required cells" in p for p in probs)
    k3 = {"k": {**A0_K4["k"], "duckdb": 3}, "x2_postgres": True}  # the same plan is right for k = 3
    assert not [p for p in prereg_a0.plan_problems(wrong_k, k3) if "duckdb" in p and "x3" in p]
    probs = prereg_a0.plan_problems(plan + [Key("sqlite", "L2", "fts5x", "s100", 1), Key("sqlite", "L2", None, "s050", 1)], A0_K4)
    assert any("variant fts5x" in p for p in probs) and any("scale s050" in p for p in probs)
    assert any("not a registered block" in p for p in prereg_a0.plan_problems(plan + [Key("parquet", "L3", "snappy", "s100", 1)], A0_K4))


def test_x2_postgres_false_removes_only_the_postgres_x2_cell():
    a0f = {**A0_K4, "x2_postgres": False}
    assert prereg_a0.required_cells(A0_K4) - prereg_a0.required_cells(a0f) == {("postgres", "L2", "trgm", "s100")}
    plan = [k for k in full_plan(A0_K4) if k.variant != "trgm"]
    assert prereg_a0.plan_problems(plan, a0f) == []
    assert any("required cells" in p for p in prereg_a0.plan_problems(plan, A0_K4))


def test_registered_check_validates_the_plan_file(reg):
    """The plan file named in A0.json is read: a k mismatch stops the run before any block."""
    plan = reg["repo"] / "docs" / "prereg" / "plan_v1.json"
    plan.write_text(json.dumps({"schema": 1, "blocks": [{"engine": "duckdb", "layout": "L2", "scale": "x3"}]}))
    a0p = reg["repo"] / "docs" / "prereg" / "A0.json"
    d = json.loads(a0p.read_text())
    d["plan"]["sha256"] = prereg_a0.sha256_file(str(plan))
    a0p.write_text(json.dumps(d))
    git(reg["repo"], "commit", "-q", "-am", "plan with x3")
    with pytest.raises(A0Error, match="scale x3 is not registered for duckdb"):
        call(reg)


@needs_16_cores
def test_prereg_merged_must_equal_the_prereg_commit_of_a0(reg):
    with pytest.raises(A0Error, match="is not the prereg_commit of A0.json"):
        call(reg, prereg_commit=reg["head"])  # a later commit that also holds PREREG_V1.md
    assert call(reg)["prereg_commit"] == reg["commit"]


@needs_16_cores
def test_a_live_setting_that_differs_refuses_the_registered_run(reg, tmp_path, monkeypatch):
    """R2/R3: eng.settings() read back at block start must equal PREREG. The registered run stops at that block
    (SystemExit, like an engine-version mismatch); the refusal is recorded; nothing is timed or loaded after it."""
    from harness.engines.duck import DuckEngine
    kw = registered_setup(reg, tmp_path, monkeypatch)
    orig_settings = DuckEngine.settings
    monkeypatch.setattr(DuckEngine, "settings", lambda self: {"memory_limit": "5.0 GiB", "threads": 16} if self.name == "duckdb" else orig_settings(self))
    out = tmp_path / "live.jsonl"
    from harness.bench import timing
    with pytest.raises(SystemExit, match="live engine settings differ from PREREG"):
        timing.main(kw["argv"] + ["--out", str(out)])
    rows = [json.loads(l) for l in open(out)]
    refused = [i for i, r in enumerate(rows) if r["record"] == "block" and str(r.get("status", "")).startswith("refused: live engine settings")]
    assert len(refused) == 1 and rows[refused[0]]["engine"] == "duckdb"
    assert not [r for r in rows if r["record"] == "query" and r["engine"] == "duckdb"]
    assert not [r for r in rows[refused[0] + 1:] if r["record"] == "block"]


def test_prereg_commit_must_be_merged_and_the_text_only_appended(reg):
    """R3: PREREG_MERGED must be reachable from origin/main, and the text at HEAD must be the registered text plus
    appended amendments."""
    repo = str(reg["repo"])
    assert prereg_a0.check_prereg_commit(repo, reg["commit"]) == reg["commit"]
    git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    with pytest.raises(A0Error, match="not reachable from origin/main"):
        prereg_a0.check_prereg_commit(repo, reg["commit"])
    git(repo, "update-ref", "refs/remotes/origin/main", reg["head"])
    p = reg["repo"] / "docs" / "prereg" / "PREREG_V1.md"
    p.write_text("# prereg\n\n## amendment\n")  # appended: accepted
    git(repo, "commit", "-q", "-am", "amend")
    assert prereg_a0.check_prereg_commit(repo, reg["commit"]) == reg["commit"]
    p.write_text("# changed prereg\n")  # rewritten: refused
    git(repo, "commit", "-q", "-am", "rewrite")
    with pytest.raises(A0Error, match="not the registered text"):
        prereg_a0.check_prereg_commit(repo, reg["commit"])


def test_ablation_blocks_only_on_the_100_percent_point():
    """R3: section 4 registers X1-X4 on s100 only; an ablation block on another registered scale is a plan problem."""
    from harness.bench import schedule
    from harness.engines.variants import ABLATIONS
    a0 = {"k": {e: 4 for e in prereg_a0.ENGINES}, "x2_postgres": True}
    e, l, v = ABLATIONS[0]
    probs = prereg_a0.plan_problems([schedule.Key(e, l, v, "s010", 1)], a0)
    assert any("scale s010 is not registered" in x for x in probs)
