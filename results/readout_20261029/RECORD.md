# Readout of the registered timing run (10-29, LA)

## Inputs

| Item | Value |
|---|---|
| Registered JSONL, source | 3090 `/data/run/ICDE2027-5/results/timing_registered.jsonl` (read-only `scp`, 5,506,928 bytes) |
| Registered JSONL, sha256 (3090 and local) | `48a99c065db87829c9f6acdf8bd5d435c032af0dc9d0b25cc1dead9ea19ddc26` |
| Local copy | `results/v1/timing_registered.jsonl` |
| Reference digests | `reference_s001/s010/s100/x4.json` merged into `reference_merged.json` (76 keys, sha256 `0b69c862399483f584e77ca580ccf99e7a7cd90cd30a4f1ff67bf484dfd57b24`); x4 file from 8461b49 (PR #3) |
| Policy | `POLICY.json`, `POLICY.md`, commit 32e548d, committed 10-29 19:55 PDT, before the JSONL was copied (19:58 to 20:02 PDT) |
| Origin of `main` | 4d4a69e (`git fetch` worked at 19:5x PDT and gave no new commit) |
| Script commits | `harness/bench/readout.py` as in 4d4a69e; `scripts/predictions.py` and `scripts/gen_macros.py` as in 9439503 |

## Commands (all return code 0)

    python3 -m harness.bench.readout results/v1/timing_registered.jsonl --reference docs/records/readout_20261029/reference_merged.json --json results/v1/agg.json
    python3 scripts/predictions.py results/v1/agg.json --policy docs/records/readout_20261029/POLICY.json --sizes results/3090/sizes_s100.jsonl --sizes-check results/v1/timing_registered.jsonl --out results/v1/predictions.json
    python3 scripts/gen_macros.py results/v1/agg.json results/v1/predictions.json --out paper/macros.tex
    python3 scripts/gen_macros.py results/v1/agg.json results/v1/predictions.json --out paper/macros.tex --verify

`readout` ran without `--allow-incomplete`. All checks passed (duplicates, completeness, digests): 1349 cells = 71 blocks x 19 queries; no `wrong_result` cell.
A second run of the three steps gave the same sha256 for all three outputs.

## Outputs (sha256)

| File | sha256 |
|---|---|
| `results/v1/agg.json` | `7c9ea857d77efbd4a892a35c908fa254c83a2a3cdf3139400d906b93ea26a235` |
| `results/v1/predictions.json` | `1e289554fa1936d9410764a692b5828cc3a2aaa207f01a3a6b0fa0fb539e9b4c` |
| `paper/macros.tex` | `e2d19b2dbf92c27d5be5dc640d0ee563ea9a9212ffa6788becd33f015641088e` |

## Lost cells (PREREG section 5, handling rule: more than 1/4 lost)

| Denominator | Cells | Lost | Share | More than 1/4 |
|---|---|---|---|---|
| All cells | 1349 | 19 (14 timeout, 5 error, 0 wrong result) | 1.4% | no |
| Base cells | 1216 | 19 | 1.6% | no |
| Cells at s010 and s100 | 741 | 1 (error: clickhouse L1 s100 Q19) | 0.13% | no |

All 14 timeouts are at x4. The rule "report to the user" does not apply.

## Other facts

- Flagged blocks (`interference_flagged`): 1 of 71, clickhouse L2 skipidx s100 (19 cells).
- P4 cross-check: `size_bytes` of the timing run differ from `sizes_s100.jsonl` for 11 of 16 (engine, layout) pairs.
  - ClickHouse, PostgreSQL, DuckDB L2: relative difference below 0.03%.
  - DuckDB L3: -0.79%.
  - Parquet L1, L2, L3: the timing run reports 0 bytes (the engine owns no file). Use `sizes_s100.jsonl` for Parquet.
  - The L3/L2 changes of the main table come from `sizes_s100.jsonl`.
- `readout.py` gives a row with status `timeout` a median from the timed runs that finished before the timeout (jsonl_zstd L1 x4 Q01: 546,829 ms). `predictions.py` ignores it. No prediction uses x4.
