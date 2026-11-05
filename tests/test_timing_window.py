"""F7: only the query call and the fetch of its rows are inside the timed window."""
import io
import json
import time

from harness.bench import timing
from tests.test_hostguard import StubEngine


def test_normalization_and_digest_are_outside_the_timed_window(monkeypatch):
    real_norm, real_digest = timing.norm_rows, timing.digest

    def slow_norm(rows):
        time.sleep(0.3)
        return real_norm(rows)

    def slow_digest(rows):
        time.sleep(0.3)
        return real_digest(rows)

    monkeypatch.setattr(timing, "norm_rows", slow_norm)
    monkeypatch.setattr(timing, "digest", slow_digest)
    eng = StubEngine(lambda n: time.sleep(0.05))
    out = io.StringIO()
    qdef = ("QX", "A", "t", lambda d, P: "select 1", None)
    timing.run_block(eng, None, "L2", "dev", "", "", {}, [qdef], out, {"engine": "stub", "layout": "L2", "scale": "dev"},
                     n_warm=0, n_timed=0)
    rec = [json.loads(l) for l in out.getvalue().splitlines() if '"query"' in l][0]
    assert 40 < rec["wall_ms"] < 200, rec  # 50 ms of query, none of the 600 ms of post-processing
    assert rec["rows"] == 1 and rec["digest"] == real_digest([(1,)])


def test_python_baseline_is_timed_without_normalization(monkeypatch):
    """The JSONL baseline runs its query function inside the window and nothing else."""
    monkeypatch.setattr(timing, "norm_rows", lambda rows: (time.sleep(0.3), list(rows))[1])

    class PyEngine:
        supports_sql = False

        def pids(self):
            return [1]

        def docs_with_deadline(self, timeout):
            return iter([])

    out = io.StringIO()
    qdef = ("QX", "A", "t", None, lambda docs, P: [(1,)])
    timing.run_block(PyEngine(), None, "L1", "dev", "", "", {}, [qdef], out, {"engine": "py", "layout": "L1", "scale": "dev"},
                     n_warm=0, n_timed=0)
    rec = json.loads(out.getvalue().splitlines()[0])
    assert rec["wall_ms"] < 100, rec
