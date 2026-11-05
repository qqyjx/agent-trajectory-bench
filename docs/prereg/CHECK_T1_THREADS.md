# T1: post-readout thread-parity check of P1 and P7 (registered before it runs)

Written on 2026-11-03 (LA), after the registered readout, on the user's decision in the ICDE 2027 session ("补跑登记的线程对等核查").
Reason: pre-submission review finding R02 (review/findings.md on branch paper/icde-12p). In the registered run, DuckDB and
ClickHouse ran with 16 threads, PostgreSQL with its default parallel workers (at most 2 workers per gather plus the leader)
and SQLite single-threaded. So the P1 and P7 ratios mix the storage design with the degree of parallelism.

This check changes no criterion, constant or verdict of PREREG_V1. P1 and P7 stay as read out. The check decides only how
the paper attributes the P1 and P7 speed-ups.

- Units: the 8 P1 units and the 3 P7 units of results/v1/predictions.json, at scale s100.
- Runs: for each unit, the column-store block that was fastest in the registered readout (its engine and layout, the
  `den.cell` of the unit), rerun with threads = 1 and threads = 3. DuckDB: `SET threads=k`; ClickHouse: `max_threads=k` in
  the profile and the query settings. Everything else is as registered: the same host (3090, NUMA node 0), the same 16 pinned
  cores, memory budget, data files, query text, parameters, one cold run, the registered warm-up and timed runs, median
  of the timed runs, digest check against the reference, and the interference rule (a block is invalid when other
  processes use more than 4 cores of the node or more than 20 MB/s of disk; an invalid block is rerun once and then flagged).
- Statistic: for each unit and k, r_k = (registered row-store time of the unit, `num.ms`) / (column time at k threads).
- Reading, fixed now:
  - If at k = 3 at least the registered number of units meets 5 times (P1: 6 of 8; P7: 2 of 3), the paper attributes the
    P1 (P7) speed-up to the column engines at matched parallelism (at most 3 threads, as PostgreSQL).
  - Otherwise the paper attributes it to the engines as configured (16 threads), and says that at matched parallelism the
    test is met by n of N units.
  - k = 1 is reported in the same table as the single-thread comparison with SQLite.
- Time rule: no block starts after 2026-11-07 12:00 PST. Units not run by then are reported as not run.
- The run script is committed and pushed before the first run; the readout script reads only the new records and
  predictions.json.
