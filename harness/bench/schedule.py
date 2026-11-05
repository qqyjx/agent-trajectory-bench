"""Block plan, resume state and the order in which blocks run (PREREG v1 section 3).

Block key = (engine, layout, variant, scale, round); variant is None except for ablation blocks.
Plan file (JSON): {"schema": 1, "blocks": [{"engine", "layout", "scale", "variant" (optional)}, ...]}; the
order of the list is the order of the run (A0 fixes the file by path and sha256).

Records of a block carry its attempt number. Per attempt the output holds a "start" record (phase "start",
with `ts`), a "before" record (phase "before", engine open, with the block measurements) and an "after"
record (phase "after", `status`): "done", "failed: ..." or "error: ...", or "skipped: ..." when the block did
not start. A "start" without an "after" record is an unfinished attempt.

Resume (`scan_output`, `quarantine_unfinished`):
 - a block with an attempt that has status "done" is complete and is skipped;
 - an unfinished block is rerun whole: its partial records move to `<out>.discarded.jsonl`, so the output
   never holds two records for one (block, attempt, query, run index);
 - an unfinished block that was killed by the host guard (a kill event after its start) gets a "failed"
   after record, keeps its records, and is retried once at the end of the run (attempt + 1).
Order (`pending`): blocks in plan order; then the retries of killed blocks; then, in a second pass after
the first pass is over, the reruns of blocks that the interference rule marks invalid (once).
"""
from __future__ import annotations

import collections
import json
import os

Key = collections.namedtuple("Key", "engine layout variant scale round")

ENGINES = ("duckdb", "parquet", "clickhouse", "postgres", "sqlite", "jsonl_zstd")


def key_of(rec: dict) -> Key:
    return Key(rec["engine"], rec["layout"], rec.get("variant"), rec["scale"], rec.get("round", 1))


def load_plan(path: str) -> list:
    d = json.load(open(path))
    if d.get("schema") != 1 or not isinstance(d.get("blocks"), list) or not d["blocks"]:
        raise ValueError("plan file %s: need {'schema': 1, 'blocks': [...]}" % path)
    keys = []
    for b in d["blocks"]:
        k = Key(b["engine"], b["layout"], b.get("variant"), b["scale"], 1)
        if k.engine not in ENGINES or k.layout not in ("L1", "L2", "L3") or (k.engine == "jsonl_zstd" and k.layout != "L1"):
            raise ValueError("plan file %s: bad block %s" % (path, b))
        if k in keys:
            raise ValueError("plan file %s: duplicate block %s" % (path, b))
        keys.append(k)
    return keys


def build_plan(scales, order, rounds: int = 1) -> list:
    """Development plan: for round, for scale, for the (engine, layout[, variant]) tuples in `order`."""
    return [Key(o[0], o[1], o[2] if len(o) > 2 else None, sc, r) for r in range(1, rounds + 1) for sc in scales for o in order]


class Attempt:
    def __init__(self, n, ts):
        self.n, self.ts, self.status, self.after = n, ts, None, None

    @property
    def done(self):
        return self.status == "done"

    @property
    def finished(self):
        return self.status is not None and not self.status.startswith("skipped")


def read_records(path: str) -> list:
    """All records of a JSONL output. A line that is not valid JSON raises ValueError with its number
    (`repair_torn_tail` handles the one case that is not corruption: a cut last line)."""
    if not os.path.exists(path):
        return []
    out = []
    with open(path) as f:
        for i, line in enumerate(f, 1):
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except ValueError as e:
                    raise ValueError("%s line %d is not valid JSON: %s" % (path, i, e))
    return out


def repair_torn_tail(path: str) -> bool:
    """After a crash or power loss the last line of the output can be cut. Move it to <path>.torn (as a record
    with the text) and continue; return True. A bad line that is not the last one is corruption: SystemExit."""
    if not os.path.exists(path):
        return False
    data = open(path, "rb").read()
    lines = data.split(b"\n")
    full = [i for i, ln in enumerate(lines) if ln.strip()]
    bad = []
    for i in full:
        try:
            json.loads(lines[i])
        except ValueError:
            bad.append(i)
    if not bad:
        if data and not data.endswith(b"\n"):  # complete last record without its newline
            with open(path, "ab") as f:
                f.write(b"\n")
        return False
    if bad != [full[-1]]:
        raise SystemExit("%s: line(s) %s are not valid JSON and %s not the last line only; refusing to resume a corrupt output" % (
            path, [i + 1 for i in bad], "are" if len(bad) > 1 else "is"))
    import time
    with open(path + ".torn", "a") as f:
        f.write(json.dumps({"record": "torn_line", "source": path, "ts": time.time(), "line": full[-1] + 1,
                            "text": lines[full[-1]].decode("utf-8", "replace")}, sort_keys=True) + "\n")
    keep = b"\n".join(lines[:full[-1]]).rstrip(b"\n")
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(keep + (b"\n" if keep else b""))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    return True


def scan_output(records: list) -> dict:
    """{Key: [Attempt, ...]} from the block records, in file order."""
    st = {}
    for r in records:
        if r.get("record") != "block" or r.get("phase") not in ("start", "before", "after"):
            continue
        k, n = key_of(r), r.get("attempt", 1)
        atts = st.setdefault(k, [])
        a = next((x for x in atts if x.n == n and x.status is None), None)
        if r["phase"] == "start":
            if a is None:
                atts.append(Attempt(n, r.get("ts", 0.0)))
        elif r["phase"] == "after":
            if a is None:  # an after record without a start record: a finished attempt
                a = Attempt(n, r.get("ts", 0.0))
                atts.append(a)
            a.status, a.after = r["status"], r
    return st


def unfinished(state: dict) -> list:
    return [(k, a) for k, atts in state.items() for a in atts if a.status is None]


def quarantine_unfinished(path: str, state: dict, kill_events: list) -> list:
    """Make the output consistent before a resume. Returns [(key, attempt_number, "killed"|"discarded")].

    The last unfinished attempt is "killed" when a kill event is later than its start: its after record is
    written with status "failed: ..." and its records stay. All other unfinished attempts are "discarded":
    their records move to <path>.discarded.jsonl (kept for provenance, not read by the readout)."""
    unf = unfinished(state)
    if not unf:
        return []
    records = read_records(path)
    last = max(unf, key=lambda ka: ka[1].ts)
    kill_ts = max([e["ts"] for e in kill_events if e.get("event") == "kill"] or [0.0])
    actions, drop = [], set()
    for k, a in unf:
        if (k, a) == last and kill_ts > a.ts:
            actions.append((k, a.n, "killed"))
        else:
            actions.append((k, a.n, "discarded"))
            drop.add((k, a.n))
    keep, gone = [], []
    for r in records:
        if r.get("record") in ("block", "query", "pause", "hostguard_event") and "engine" in r and (key_of(r), r.get("attempt", 1)) in drop:
            gone.append(r)
        else:
            keep.append(r)
    if gone:
        with open(path + ".discarded.jsonl", "a") as f:
            for r in gone:
                f.write(json.dumps(r, sort_keys=True) + "\n")
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            for r in keep:
                f.write(json.dumps(r, sort_keys=True) + "\n")
        os.replace(tmp, path)
    ts0 = {(k, a.n): a.ts for k, a in unf}
    with open(path, "a") as f:
        for k, n, what in actions:
            if what == "killed":
                ident = {"engine": k.engine, "layout": k.layout, "variant": k.variant, "scale": k.scale, "round": k.round, "attempt": n}
                for ev in kill_events:
                    if ev.get("ts", 0) >= ts0[(k, n)]:
                        f.write(json.dumps({"record": "hostguard_event", **ident, **ev}, sort_keys=True) + "\n")
                f.write(json.dumps({"record": "block", "phase": "after", **ident, "ts": max([e["ts"] for e in kill_events] or [0.0]),
                                    "status": "failed: killed by the host guard (memory ceiling)"}, sort_keys=True) + "\n")
    return actions


def pending(plan: list, state: dict, retry_killed: bool = True) -> list:
    """First pass: [(key, attempt)] in plan order, then the retries of killed blocks."""
    first, retry = [], []
    for k in plan:
        atts = [a for a in state.get(k, []) if a.finished]
        if any(a.done for a in atts):
            continue
        n = len(atts) + 1
        if atts:  # an earlier attempt failed (killed): once more, at the end
            if retry_killed and n <= 2:
                retry.append((k, n))
        else:
            first.append((k, 1))
    return first + retry


def invalid_blocks(plan: list, state: dict, is_invalid) -> list:
    """Second pass: [(key, 2)] for blocks whose only completed attempt is invalid. `is_invalid(after_record)`."""
    out = []
    for k in plan:
        done = [a for a in state.get(k, []) if a.done]
        if len(done) == 1 and is_invalid(done[0].after):
            out.append((k, max(a.n for a in state[k] if a.finished) + 1))
    return out
