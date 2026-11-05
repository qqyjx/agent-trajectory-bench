import os
import shutil
import subprocess

import pytest

from harness import codeid

FILES = ["harness/a.py", "requirements.lock", "data/splits/dev_runs.json", "docs/infra/source_manifests/m.sha256"]


@pytest.fixture
def repo(tmp_path):
    for f in FILES:
        p = tmp_path / f
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f)
    for cmd in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x"]):
        subprocess.run(["git", "-C", str(tmp_path), *cmd], check=True)
    return tmp_path


def test_id_changes_with_each_component(repo):
    base = codeid.code_id(str(repo))
    for f in FILES:
        (repo / f).write_text("changed")
        subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", f], check=True)
        assert codeid.code_id(str(repo)) != base, f
        base = codeid.code_id(str(repo))


def test_dirty_tree_has_no_id(repo):
    (repo / "harness/a.py").write_text("edited")
    with pytest.raises(RuntimeError, match="not committed"):
        codeid.code_id(str(repo))


def test_check_registered_matches_and_mismatches(repo):
    with pytest.raises(SystemExit, match="REGISTERED_CODE_ID"):
        codeid.check_registered(str(repo))
    cid = codeid.code_id(str(repo))
    d = repo / "docs" / "prereg"
    d.mkdir(parents=True, exist_ok=True)
    (d / "REGISTERED_CODE_ID").write_text(cid + "\n")  # outside the identified paths
    assert codeid.check_registered(str(repo)) == cid
    (d / "REGISTERED_CODE_ID").write_text("0" * 64 + "\n")
    with pytest.raises(SystemExit, match="differs"):
        codeid.check_registered(str(repo))
