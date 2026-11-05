"""A0 data preparation, the parts that harness.engines.prep cannot do inside the DuckDB memory limit.

x4        : blobs.parquet = s100 blobs (replicas repeat the text; checked), nested.parquet = the statement of prepare()
            run as a range sort: P id ranges, each sorted on its own, then read back in range order (no change of content).
s100 snappy: nested.parquet re-encoded from s100/prep/nested.parquet (already sorted by run_id), same row groups of 1000.
s100 none : all five files re-encoded from s100/prep, row groups as in prepare().
Each output is compared with its source by row count and an order-independent hash of the rows.
usage: a0_prep_fix.py x4 | s100-snappy | s100-none
"""
import glob, json, os, shutil, sys
import duckdb
from harness.engines import settings

ICDE = os.environ["ICDE"]
FILES = ("runs", "steps_l2", "steps_l3", "blobs", "nested")
RG = {"runs": 100000, "steps_l2": 100000, "steps_l3": 100000, "blobs": 100000, "nested": 1000}


def connect(tmp):
    con = duckdb.connect()
    con.execute("SET threads=%s; SET memory_limit='%s'" % (settings.threads(), settings.duckdb_memory_limit()))
    os.makedirs(tmp, exist_ok=True)
    con.execute("SET temp_directory='%s'" % tmp)
    return con


def fingerprint(con, path):
    r = con.execute(f"SELECT count(*), bit_xor(hash(t)) FROM (SELECT * FROM read_parquet('{path}')) t").fetchone()
    return [int(r[0]), str(r[1])]


def compare(con, a, b):
    fa, fb = fingerprint(con, a), fingerprint(con, b)
    ok = fa == fb
    print(json.dumps({"file": os.path.basename(a), "source": os.path.basename(os.path.dirname(b)), "rows": fa[0], "same_as_source": ok}), flush=True)
    assert ok, (a, b, fa, fb)


def reencode(con, src, dst, codec, name):
    con.execute(f"COPY (SELECT * FROM read_parquet('{src}')) TO '{dst}' (FORMAT PARQUET, COMPRESSION {codec}, ROW_GROUP_SIZE {RG[name]})")
    compare(con, dst, src)


def x4():
    out, ref = ICDE + "/work/x4/prep", ICDE + "/work/s100/prep"
    con = connect(out + "/duckdb_tmp")
    n_hash = con.execute(f"SELECT count(DISTINCT text_hash) FROM read_parquet('{out}/steps_l3.parquet') WHERE text_hash IS NOT NULL").fetchone()[0]
    n_blob = con.execute(f"SELECT count(*) FROM read_parquet('{ref}/blobs.parquet')").fetchone()[0]
    outside = con.execute(f"SELECT count(*) FROM (SELECT DISTINCT text_hash FROM read_parquet('{out}/steps_l3.parquet') WHERE text_hash IS NOT NULL) a "
                          f"ANTI JOIN read_parquet('{ref}/blobs.parquet') b USING (text_hash)").fetchone()[0]
    print(json.dumps({"x4_distinct_text_hash": n_hash, "s100_blobs_rows": n_blob, "x4_hash_not_in_s100_blobs": outside}), flush=True)
    assert n_hash == n_blob and outside == 0
    shutil.copyfile(ref + "/blobs.parquet", out + "/blobs.parquet")
    files = sorted(glob.glob(ICDE + "/scale/x4/unified/*/part-*.parquet"))
    lst = "[" + ",".join("'%s'" % f for f in files) + "]"
    con.execute(f"CREATE VIEW nested AS SELECT * FROM read_parquet({lst})")
    ids = [r[0] for r in con.execute(f"SELECT run_id FROM read_parquet('{out}/runs.parquet') ORDER BY run_id").fetchall()]
    P = 16
    cuts = [ids[len(ids) * i // P] for i in range(1, P)]
    parts = []
    for i in range(P):
        lo = "" if i == 0 else f"run_id >= '{cuts[i-1]}'"
        hi = "" if i == P - 1 else f"run_id < '{cuts[i]}'"
        where = " AND ".join(x for x in (lo, hi) if x) or "true"
        p = f"{out}/nested_part{i:02d}.parquet"
        con.execute(f"COPY (SELECT * FROM nested WHERE {where} ORDER BY run_id) TO '{p}' (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 1000)")
        parts.append(p)
        print("range", i, os.path.getsize(p), flush=True)
    lst = "[" + ",".join("'%s'" % p for p in parts) + "]"
    con.execute(f"COPY (SELECT * FROM read_parquet({lst})) TO '{out}/nested.parquet' (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 1000)")
    for p in parts:
        os.remove(p)
    # compare with the unsorted source and check the order
    fa = fingerprint(con, out + "/nested.parquet")
    fb = [int(x) if i == 0 else str(x) for i, x in enumerate(con.execute("SELECT count(*), bit_xor(hash(t)) FROM (SELECT * FROM nested) t").fetchone())]
    ordered = con.execute(f"SELECT bool_and(run_id >= prev) FROM (SELECT run_id, lag(run_id) OVER () AS prev FROM read_parquet('{out}/nested.parquet')) WHERE prev IS NOT NULL").fetchone()[0]
    same_ids = con.execute(f"SELECT count(*) FROM (SELECT run_id, row_number() OVER () AS i FROM read_parquet('{out}/nested.parquet')) a "
                           f"JOIN (SELECT run_id, row_number() OVER (ORDER BY run_id) AS i FROM read_parquet('{out}/runs.parquet')) b USING (i) WHERE a.run_id = b.run_id").fetchone()[0]
    print(json.dumps({"nested_rows": fa[0], "source_rows": fb[0], "same_as_source": fa == fb, "sorted_by_run_id": ordered, "rows_matching_runs_order": same_ids}), flush=True)
    assert fa == fb and ordered and same_ids == fa[0]
    info = {}
    for f in FILES:
        p = f"{out}/{f}.parquet"
        info[f] = {"bytes": os.path.getsize(p), "rows": con.execute(f"select count(*) from read_parquet('{p}')").fetchone()[0]}
    print(json.dumps(info, sort_keys=True), flush=True)


def s100(codec_name, names):
    codec = {"snappy": "SNAPPY", "none": "UNCOMPRESSED"}[codec_name]
    ref = ICDE + "/work/s100/prep"
    out = ICDE + "/work/s100/prep_" + codec_name
    os.makedirs(out, exist_ok=True)
    con = connect(out + "/duckdb_tmp")
    for n in names:
        if os.path.exists(f"{out}/{n}.parquet"):
            os.remove(f"{out}/{n}.parquet")
        reencode(con, f"{ref}/{n}.parquet", f"{out}/{n}.parquet", codec, n)
    if codec_name == "snappy":  # the other four came from harness.engines.prep: compare them with the zstd files too
        for n in FILES:
            if n not in names:
                compare(con, f"{out}/{n}.parquet", f"{ref}/{n}.parquet")
    shutil.rmtree(out + "/duckdb_tmp", ignore_errors=True)
    print(json.dumps({n: {"bytes": os.path.getsize(f"{out}/{n}.parquet")} for n in FILES}, sort_keys=True), flush=True)


if __name__ == "__main__":
    what = sys.argv[1]
    if what == "x4":
        x4()
    elif what == "s100-snappy":
        s100("snappy", ["nested"])
    elif what == "s100-none":
        s100("none", list(FILES))
    else:
        sys.exit(__doc__)
