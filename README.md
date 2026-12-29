# agent-trajectory-bench

Replication package of an Experiment, Analysis & Benchmark (EAB) paper for ICDE 2027 on the storage and query of agent trajectories.

Status of this repository:

- The results and records differ from the registered files only in the strings listed in `docs/REDACTION.md`.
- The code is under the MIT license (`LICENSE`).
- The 140 ReAct SQL-agent traces of the authors (source `sql_react`) are part of the package, in `data/sql_traces/`.
- The paper itself is not part of the package.

## What the study measures

- The corpus has 9 sources of agent trajectories (8 public, plus the authors' own `sql_react`): 166,500 runs and 19,002,687 steps (`docs/infra/source_stats.json`).
- Each run is converted to one schema (`docs/infra/trajectory_schema.md`) and stored in 3 layouts:
  L1 nested, L2 normalized, L3 normalized with content-addressed message text.
- Six systems store it: DuckDB, ClickHouse, Parquet files read by DuckDB, PostgreSQL, SQLite, and JSONL with zstd read by a Python script.
- 19 queries in 8 classes (`harness/queries/defs.py`) run at 4 scales: 1 %, 10 % and 100 % of the corpus (`s001`, `s010`, `s100`) and 4 copies of the 100 % point (`x4`).
- Ablations (full-text index, compression, PostgreSQL GIN index) run at `s100`.
- The predictions P1 to P3 and P5 to P7 with their criteria and the timing protocol were registered before the timing run (`docs/prereg/PREREG_V1.md`, in Chinese). The same text withdraws P4 (size of L3), because the sizes were known before the registration.
- The readout policy (`results/readout_20261029/POLICY.json`: flagged blocks, timeouts, undetermined units, the unit of P6) was fixed after the timing run and before the timing records were read. It was committed on 2026-10-29 at 19:55 PDT. The last timing record is of 07:37 PDT, and the file was copied from the timing host from 19:58 PDT (`results/readout_20261029/RECORD.md`). The predictions have the same verdicts under all 16 policies.
- The registered run has 71 blocks and 1349 cells (71 blocks x 19 queries). One block ran twice because of interference.

## What the package contains

| Path | Content |
|---|---|
| `harness/` | Converters, scale generator, engine adapters, queries, timing harness, readout. The registered code, except for two default values and one comment; the tag `registered-harness` is byte-identical. See "Code identity". |
| `scripts/` | Fetch, macros (`gen_macros.py`, `macros_extra.py`, `macros_review.py`), predictions, check T1 (`t1_*`), record checks, rerun helpers. |
| `tests/` | The unit tests of the harness (need the lock environment and the ClickHouse binary). |
| `download/` | One download script per source, `SOURCES.tsv` with URLs, licenses and manifest hashes. |
| `docs/infra/source_manifests/` | sha256 and size of every raw file of every source. |
| `engines/` | Engine installation with pinned versions, and the checksums of ClickHouse and of the `pg_trgm` source. |
| `config/env.sh` | Run directory and host-guard limits. |
| `data/sql_traces/` | The 140 traces of the source `sql_react` (1,795,929 bytes), checked against `docs/infra/source_manifests/sql_traces.sha256`. `data/splits/` holds the development split. |
| `run_all.sh` | Driver for the full rerun, nine stages. |
| `hardware/timing_host.md` | Hardware record of the timing host. |
| `docs/prereg/` | Registered protocol, amendment A0, query parameters, block plan, registered code identifier. |
| `results/` | Raw timing records, readout outputs, policy, scale records, and the records of check T1 (`results/t1/`), with `results/SHA256SUMS`. |
| `paper/macros.tex`, `paper/figures/` | Generated number macros (2,768 macros, from the paper repository commit `1372694`) and figure scripts, with the five figure PDFs. The paper sources and the paper PDF are not part of the package. |
| `expected/` | `SHA256SUMS`: sha256 of every generated file. `figure_content.txt`: the drawn shapes and the words of each figure, with positions. |
| `requirements.lock`, `requirements-figures.lock` | Python packages of the timing environment, and of the figures. |

The package contains one of the nine trajectory sources, `sql_react`. It does not contain the other eight. See `DATA_NOTICE.md`.
Timings and smoke records of the development subset are not included, because the registration states that the authors saw them before the registration.
`data/splits/dev_runs.json` (run ids only) is included because three steps need it; see `data/splits/README.md`.

## Regenerate every number and figure from results/

This needs no measurement. It takes less than a minute.

    python3 -m venv work/venv-figures && . work/venv-figures/bin/activate
    pip install -r requirements-figures.lock
    bash scripts/regenerate_from_results.sh

The command does six things:

1. It checks `results/` against `results/SHA256SUMS`.
2. It runs the readout on `results/v1/timing_registered.jsonl` and compares `agg.json` and `predictions.json` byte for byte with `results/v1/`.
3. It runs the readout of check T1 (`docs/prereg/CHECK_T1_THREADS.md`) on the two files `results/t1/timing_t1_k3.jsonl` and `results/t1/timing_t1_k1.jsonl`. It compares `t1_readout.json` and `t1_macros.tex` byte for byte with `results/t1/` and checks the two timing files against the sha256 of the published copies (`results/t1/SHA256SUMS_copy.txt`). `docs/REDACTION.md` gives the registered values.
4. It regenerates the macros in a temporary directory and compares them byte for byte with `paper/macros.tex`.
5. It rebuilds the five figures twice and runs the figure checks, including a self-test whose cases must fail.
6. It compares `paper/macros.tex` with its sha256. It compares the shapes (bars, lines, markers) and the words of each figure with `expected/figure_content.txt`; a position or a line width may differ by at most 0.05 pt. It also compares the bytes of the figures with `expected/SHA256SUMS`.

Needs: Python 3.10 to 3.13, `requirements-figures.lock`, and `pdflatex` with TikZ, fontawesome5 and Times fonts. Tested on Ubuntu 24.04 (TeX Live 2023) with `texlive-latex-extra`, `texlive-fonts-extra`, `texlive-fonts-recommended`, `texlive-pictures` and `cm-super` installed.

What can differ on another machine:

- The numbers, the macros, and the shapes and words of the figures must match. A difference there is an error, and the script exits with 1.
- The bytes of a figure PDF also depend on the versions of the embedded fonts (`paper/figures/README.md`). If only the bytes differ, the script reports it and does not fail. `STRICT_FIGURES=1` makes it an error.
- Use the locked matplotlib. With matplotlib 3.11.2, step 5 stops because two rebuilds of the same figure differ.
- The script overwrites the PDFs in `paper/figures/`. `git checkout -- 'paper/figures/*.pdf'` brings the shipped files back.

## Run order and run time

The driver runs the nine stages in this order: `bash run_all.sh [stage ...]`.
Install the engines first with `sh engines/install.sh`, then `. config/env.sh`.
The run directory is `work/` (variable `ICDE`). It needs up to 400 GB.

| # | Stage | What it does | Time |
|---|---|---|---|
| 1 | `download` | Fetches the raw files of the 8 public sources and checks each file by sha256. For `sql_react` it copies `data/sql_traces/` to `$ICDE/raw/sql_traces` and checks it (no network). About 4.27 GB in 10,841 files. | Not measured as a whole. Anonymous HuggingFace downloads are limited per file (HTTP 429, wait about 100 s). The 1,904 S3 files (471 MB) took about 1 h with 6 threads. These two facts come from the development notes, not from a record in this package. |
| 2 | `convert` | Converts each source to unified Parquet, for the full corpus and for the development subset. Compares counts with `docs/infra/source_stats.json`. | Not recorded. |
| 3 | `scale` | Writes `s001`, `s010`, `s100` and `x4`. Compares each manifest with `results/3090/manifest_*.json`. | Not recorded. |
| 4 | `load` | Writes the prepared Parquet files of the layouts, the query parameters and the Python reference digests. Compares them with the records. The engines load inside each timing block. | Prepared files of `s100`: 826 s (`results/3090/sizes_s100.jsonl`, record `prep`; shared host, 8 cores). Other scales: not recorded. Engine loads inside the timing run: sum of `load_seconds` per scale is 0.04 h (`s001`), 0.16 h (`s010`), 3.37 h (`s100`), 4.93 h (`x4`). |
| 5 | `smoke` | Runs the 16 engine and layout combinations on the development subset and compares each of the 19 query results with the Python reference. | Not recorded. |
| 6 | `timing` | The registered run: 72 block attempts under the host guard. | 72.5 h from the first block start to the last block record. Sum of `block_seconds`: 72.1 h = 0.31 h (`s001`) + 1.50 h (`s010`) + 17.41 h (`s100`) + 52.91 h (`x4`). |
| 7 | `readout` | `agg.json` and `predictions.json` from the timing records. | About 1 s. |
| 8 | `macros` | `paper/macros.tex` from the readout outputs. | Less than 1 s. |
| 9 | `figures` | The five figure PDFs and their checks. Uses the environment `work/venv-figures` of the section above. | About 6 s. |

Sources of the times:

- Stage 6 and the load sums come from `results/v1/timing_registered.jsonl`. Run `python3 scripts/records_summary.py` to print them.
  The span is 2026-10-26 07:05 PDT to 2026-10-29 07:37 PDT.
- Stages 7 to 9 were timed on 2026-11-03 on the machine that built this package. They are not in the registered records.
- "Not recorded" means that no record of the study holds the time. No value is estimated.

## Where each table and figure comes from

Every number in the paper text and tables is a LaTeX macro of `paper/macros.tex` (2,768 macros).
The last field of each macro line is a comment that names the source key, for example `predictions.json:predictions.P1.n_true`.
Macros are generated by `scripts/gen_macros.py`, `scripts/macros_extra.py` and `scripts/macros_review.py`. No number is typed by hand.

Data flow:

    results/v1/timing_registered.jsonl
      -> harness.bench.readout (+ results/readout_20261029/reference_merged.json)  -> results/v1/agg.json
      -> scripts/predictions.py (+ results/readout_20261029/POLICY.json,
                                   results/3090/sizes_s100.jsonl)                  -> results/v1/predictions.json
      -> scripts/t1_readout.py (+ results/t1/timing_t1_k{1,3}.jsonl)             -> results/t1/t1_readout.json
      -> scripts/build_macros.sh (+ docs/infra/source_stats.json, results/3090/manifest_*.json,
                                    results/t1/t1_readout.json, docs/prereg/PREREG_V1.md)
                                                                                    -> paper/macros.tex
      -> paper/figures/gen_figures.py                                               -> five figure PDFs

| Paper item | Label | Macro family or file | Input |
|---|---|---|---|
| Table of sources | `tab:sources` | `src*`, `corpus*` | `docs/infra/source_stats.json` |
| Table of engines | `tab:engines` | `ver*` | `engine_version` fields of the timing JSONL |
| Table of queries | `tab:queries` | none (text) | `harness/queries/defs.py` |
| Table of predictions | `tab:preds` | `verdict*` | `predictions.json` |
| Median times at `s100` | `tab:l2` | `med*`, `win*` | `agg.json` |
| Units of P1 and P7 | `tab:units` | `predPOne*`, `predPSeven*` | `predictions.json` |
| P6 growth from `s010` to `s100` | `tab:p6` | `predPSix*` | `predictions.json` |
| Layout effect, L1 and L3 over L2 | `tab:layout` | `nestRatio*`, `xOneRatio*` | `agg.json` |
| Size and load time | `tab:size` | `sz*`, `ld*` | `results/3090/sizes_s100.jsonl`, timing JSONL |
| Lost cells | `tab:lost` | `lost*`, `cfg*` | `agg.json`, timing JSONL |
| Ablation variants | `tab:variants` | `var*`, `pred*` | `agg.json`, `predictions.json` |
| Answers to RQ1 | `tab:rq1` | `p*`, `pred*`, `nest*` | `agg.json`, `predictions.json` |
| F1 overview | `fig:overview` | `fig_overview.tex` | macros, `harness/ingest/sources.py`, `harness/queries/defs.py`, manifests |
| F4 speed-up of columns over rows | `fig:speedup` | `fig_speedup.pdf` | `predictions.json` P1 and P7 |
| F5 time against scale | `fig:scaling` | `fig_scaling.pdf` | `agg.json`, manifests |
| F6 nested over normalized | `fig:nested` | `fig_nested.pdf` | `agg.json` |
| F7 full-text index | `fig:fts` | `fig_fts.pdf` | `predictions.json` P5 |

The table labels and macro families were read from the paper sources at packaging time.
The element-to-source list of each figure is in `paper/figures/README.md`.

## Notes on single queries

These facts change how some times are read.

- **Text length (Q01, Q05, Q19).** L2 and L3 store the length of each step text in the column `text_len`. The L1 view computes it from the text at query time (`harness/engines/`). Q05 and Q19 therefore need the text in L1 only. P3 still fails without these three queries.
- **Full-text index (Q11, Q12).** The databases run the SQL that `harness/queries/defs.py` writes for their dialect. The three index variants are the exception: `harness/engines/variants.py` rewrites Q11 and Q12 so that the index can be used (SQLite `MATCH`, PostgreSQL `LIKE` and `ILIKE`, ClickHouse `LIKE`). P5 compares the index together with this rewrite against the query without index.
- **Repeats on ClickHouse (Q15).** On L2 at `s100`, the first execution of Q15 took 2,265 ms. The five timed repeats have a median of 18.4 ms, and none of the executions read from disk. ClickHouse 26.8 has the query condition cache on by default, and the harness does not turn it off. That can explain the short repeats, but the timing run holds no record of this cache, so its role is not shown. With the first execution in place of the repeats of this query, all six verdicts stay the same. Every median of this study is a time of repeated executions; the first execution is the record with `kind` `cold`.

## Tests

    . work/venv/bin/activate && . work/engines/env.sh      # both written by engines/install.sh
    TRAJ_DATA_ROOT=$PWD/data TMPDIR=<short path> python3 -m pytest -q tests

What the tests need:

- 16 cores: six cases of `tests/test_a0.py` need the logical cores 0 to 15, and one case of `tests/test_interference.py` needs cores 0, 1, 5 and 6. On a host without them they are skipped.
- A normal user. As root, `pgserver` starts PostgreSQL under another account, so that account must be able to read the environment and `TMPDIR`. A directory below `/root` does not work.
- `TRAJ_DATA_ROOT` names the raw sources. `$PWD/data` holds only `sql_react`, so the cases of the other sources are skipped. After stage `download`, use `$PWD/work/raw`.
- `TMPDIR` must be a short path: the PostgreSQL socket path of `pgserver` has a length limit.

Result of the current version (2026-12-25, environment of `engines/install.sh`, 4 cores, normal user): 229 passed, 20 skipped, 0 failed.
The skipped cases: 12 need sources that were not downloaded, 7 need cores that the host does not have, and 1 needs more memory (ClickHouse lowers its memory limit on a small machine).
With 16 cores emulated (the affinity calls return cores 0 to 15), the six skipped cases of `tests/test_a0.py` pass as well.

Result while this package was built (2026-11-03, Python 3.10.12, packages from `requirements.lock`, ClickHouse 26.8.32.14):

- Harness byte-identical to the registered code: 221 passed, 2 skipped, 608 s. The tests that read real sources ran against a local copy of the raw files.
- After the path change: `tests/test_ingest.py` (18 passed, with `TRAJ_DATA_ROOT` set to that copy), `test_codeid.py`, `test_a0.py` and `test_settings.py` (46 passed, 15 skipped, 14 of them because the sources are not downloaded).
- With the shipped traces, the two `sql_react` cases of `tests/test_ingest.py` pass (run with `TRAJ_DATA_ROOT=$PWD/data`, 2026-11-03). The other source cases stay skipped until those sources are downloaded.
- `tests/test_gen_macros.py`: 10 passed (2026-11-03, in an environment without the engine packages). `tests/test_t1.py` imports `duckdb` through `tests/test_timing.py` and needs the lock environment.

## Hardware of the timing host

The full record is `hardware/timing_host.md`. In short:

- Two sockets with Intel Xeon Gold 5218R, shared with other tenants.
- 16 logical cores `3-8,10-19` on NUMA node 0, memory limit 48 GB for the timing process tree.
- About 125 GB memory in total. Linux 5.10.0-17-amd64, glibc 2.31, Python 3.10.21.
- Rotational disk `sda` (counters of the whole device).
- The record lists what is not recorded (CPU clock, disk model, distribution).

## Engines

`engines/install.sh` installs all engines in one place.

| Engine | Version | Source |
|---|---|---|
| Python | 3.10.21 | python-build-standalone, installed by `uv` |
| DuckDB | 1.5.6 | `requirements.lock` |
| PostgreSQL | 16.2 | `pgserver` 0.1.4 in `requirements.lock` |
| `pg_trgm` | 1.6 | `contrib/pg_trgm` of the PostgreSQL 16.2 source, `https://github.com/postgres/postgres`, tag `REL_16_2` |
| ClickHouse | 26.8.32.14 (LTS) | `https://packages.clickhouse.com/tgz/lts/clickhouse-common-static-26.8.32.14-amd64.tgz` |
| SQLite | 3.53.1 | bundled with the Python build |
| zstandard | 0.25.0 | `requirements.lock` |

ClickHouse tarball checksums, recorded by the study and checked again while this package was built (the file was downloaded and both hashes matched):

    sha256  62f40a36995fd39ff757de8ebc2d95ebb19cd994cc1d4a20255db60859625291
    sha512  e94526ac18336b30c61cb4206b01b5ca34dce539246f7cffb645393c26b2cc1e3a915faaeb1ae97e02719023d0bfa0ece72901ac006d51d2e3aed16ebde82ccc

`engines/install.sh` needs `uv`, `curl`, `gcc` and `make`. After an error it can run again; it keeps the finished steps. It stops if the path of the clone contains a space, or if `work/venv` exists with another Python than 3.10.21. An old `uv` does not know Python 3.10.21: 0.11.32 fails, 0.14.0 works.

`pgserver` does not contain `pg_trgm`, which the block `postgres/L2/trgm` needs (ablation X2 and prediction P5). The script builds it from the PostgreSQL 16.2 source. How it was installed on the timing host is not recorded.

The script was run from a clean clone on 2026-12-25 (Ubuntu 24.04, `uv` 0.14.0, gcc 13.3.0). After a change of the `pg_trgm` step it was run again from a clean copy on 2026-12-29. The ClickHouse download step was not part of these runs: `packages.clickhouse.com` was not reachable, and the same file from the ClickHouse releases on GitHub passed both checksums.

## SQLite version

The registered protocol (`docs/prereg/PREREG_V1.md`, section 2) names SQLite 3.53.1.
Every SQLite query record in the timing run has `engine_version` `sqlite 3.53.1`. The registered text and the run agree.

The number 3.37.2 appears in three other places:

- the first draft of the protocol, replaced by 3.53.1 on 2026-10-24, before the protocol was merged;
- the provenance file of the smoke test on the development machine (Python 3.10.12);
- the development notes from the first day on the timing host.

3.53.1 is the SQLite library that the Python 3.10.21 build from `uv` bundles. The timing host had no 3.37.2.
Another Python build can bundle another SQLite. `engines/install.sh` prints the version, and the registered run refuses a block whose engine version differs.

## Code identity

The harness is byte-identical to the code of the registered run at the tag `registered-harness`:

- `git rev-parse registered-harness:harness` gives `8898f85b244549fc96e30bc014efbdd20401c086`, the `harness_tree` in the `env` record of the timing run.
- `python3 -m harness.codeid` at that tag gives `c2ac30752d19fdc0bb51e2e4d5e66adc3ef4902fd71633c05f3eb0594cd68b85`, the registered code identifier (`docs/prereg/REGISTERED_CODE_ID`). Python must not write bytecode there, because the tag has no `.gitignore` and the identifier refuses a tree with new files:

      git worktree add work/registered registered-harness
      (cd work/registered && PYTHONDONTWRITEBYTECODE=1 python3 -m harness.codeid)

Two later changes touch the harness. The first changes two default values in `harness/engines/ch_e.py` and `harness/ingest/sources.py`. The second replaces a host name in a comment of `harness/hostguard.py`.
The old defaults pointed into a home directory. The environment variables `CLICKHOUSE_BIN` and `TRAJ_DATA_ROOT` override both defaults, and `config/env.sh` sets them, so behavior under the driver is unchanged.
The code identifier at the head differs from the registered one. `docs/CHANGES_FROM_REGISTERED.md` shows the diff.

## Rerun on another host

The registered-run guard (`harness/prereg_a0.py`) binds a timing run to the registration commit, the code identifier and the cores of the host.
These values differ in this repository. Stage `timing` therefore stops with a message until you write a replication amendment:

    python3 scripts/make_replication_a0.py --cores <16 logical cores of NUMA node 0>
    git add docs/prereg && git commit -m "replication amendment"
    git push origin main        # the guard needs the registration commit on origin/main
    DISK=<device> A0=docs/prereg/A0_replication.json bash run_all.sh timing
    TIMING_JSONL=work/results/timing_registered.jsonl bash run_all.sh readout

`DISK` is the block device that holds the run directory, by its name in `/proc/diskstats`, for example `nvme0n1`. The interference check reads its counters; stage `timing` stops without it.
A block with too much interference is timed once more after all other blocks. Read the file out only after stage `timing` has ended.
Stage `readout` writes `agg.json` and `predictions.json` to `work/rerun_outputs/`, without the size table of the withdrawn P4. The stages `macros` and `figures` always use the published records.
To stop a timing run, use `pkill -TERM -f '^python3 -m harness.bench.timing'`. Ctrl+C ends only the host guard, and the timing process continues without it.

The script writes `docs/prereg/A0_replication.json` and `docs/prereg/REGISTERED_CODE_ID` and does not change anything else.
The guard still enforces the rest: Python 3.10.21, 16 threads, one round, 1 warm-up and 5 timed runs, timeout 600 s, the host-guard limits, the block plan and the parameter file.
Records of such a run carry the replication values in their `env` record. They are not the registered records.

Tested while this package was built: the amendment file validates, the registration commit and the code identifier pass the guard, and the plan and the parameter file have the registered hashes.
Not tested: a timing run itself. No timing host was used.

## Other facts for a rerun

- The exact command line of the registered run was not recorded. `run_all.sh` rebuilds it from the guard and from the `env` record.
- `x4` and the compression variants of `s100` need `scripts/a0_prep_fix.py` because one pass exceeds the DuckDB memory limit. `run_all.sh` runs it after `harness.engines.prep`, in the order given by its docstring. That order is not a recorded log.
- Pre-registration size and load measurements (`results/3090/sizes_s100.jsonl`) came from `python -m harness.sizes`. The driver does not repeat them.
- `fetch_sources.py` uses `huggingface.co` by default. Add `HF_HOST=https://hf-mirror.com` to use a mirror. Datasets without a pinned revision follow `main`; a changed upstream file fails the sha256 check and is not kept.
- `results/readout_20261029/RECORD.md` lists the commands with the paths of the paper repository (`docs/records/readout_20261029/`). In this package the same files are in `results/readout_20261029/`.
  It lists the macros hash of the version at readout time. `paper/macros.tex` was extended later; its current hash is in `expected/SHA256SUMS`.
- The raw timing records and the other files in `results/` differ from the registered files only in the strings listed in `docs/REDACTION.md`: accounts, process names of other tenants, the run directory and host names. The registered timing file has the sha256 `48a99c065db87829c9f6acdf8bd5d435c032af0dc9d0b25cc1dead9ea19ddc26`.
- The two T1 timing files (`results/t1/`) have the same replacements (`docs/REDACTION.md`). `results/t1/t1_readout.json` records the sha256 of the published copies.
- `scripts/t1_preflight.py` has the default paths of the authors' coordination file and run directory. `tests/test_t1.py` loads it, so it is copied unchanged. Pass `--coord-file` and `--root` to use other paths.

## Changes after the first release

2026-12-25. No file in `results/`, `data/`, `harness/` or `docs/prereg/` changed, and `paper/macros.tex` and the figures are the same files.

- `engines/install.sh` installs `pg_trgm`. Before, the block `postgres/L2/trgm` stopped with an error on a new host. The script can also run again after an error or an interrupted download or unpacking, and it stops on a path with a space or on an environment with another Python version.
- `requirements-figures.lock` pins the packages of the figures. The stage `figures` of `run_all.sh` uses that environment.
- `scripts/regenerate_from_results.sh` compares the shapes and the words of the figures and stops if one differs. If only the bytes of a PDF differ, it reports that. Before, it failed with another TeX Live release. `STRICT_FIGURES=1` replaces `ALLOW_TOOLCHAIN_DIFF`.
- `paper/figures/gen_figures.py` ignores a `matplotlibrc` of the user. Before, the setting `figure.dpi` moved the legend of `fig_speedup.pdf`.
- Seven tests are skipped on a host without the cores that they pin to. The PostgreSQL index test of `tests/test_ablations.py` is skipped where `pg_trgm` is missing. With `pg_trgm` it failed, because PostgreSQL prefers a scan of the primary key on the small test corpus; the test now turns plain index scans off and checks the condition of the index scan.
- Corrected statements: the readout policy was fixed after the timing run and before the timing records were read, not registered before the run (this file and `paper/figures/README.md`); the number of macros is 2,768; P4 was withdrawn in the registered text; `harness/` differs from the registered code in two default values and one comment; the command that prints the registered code identifier; the identifiers of the head in `docs/CHANGES_FROM_REGISTERED.md`; one project name that `docs/REDACTION.md` did not mention; a sentence of `DATA_NOTICE.md` that called the repository private.
- New: section "Notes on single queries".

## Files left out

- `docs/infra/INFRA_3090.md` (the pre-registration infrastructure record of the timing host) is not shipped. It names the server account, run paths and other jobs on the shared host. No macro reads it. The paper names the rotational disk in prose, with this file as the source in a comment.
- The paper sources, the paper PDF and the review notes of the paper repository are not shipped.

## Missing

Status of the ten items of the reproduction list that the authors kept during development:

| # | Item | Status |
|---|---|---|
| 1 | README with run order | This file. |
| 2 | One driver script | `run_all.sh`. Stages 7 to 9 were run. Stages 1 to 6 were not run: they need days and the full corpus. |
| 3 | Engine installation in one place | `engines/install.sh`. Run from a clean clone on 2026-12-25, except the ClickHouse download (section Engines). |
| 4 | Hardware record | `hardware/timing_host.md`, with a list of what no record holds. |
| 5 | License and data note | `LICENSE` (MIT), `DATA_NOTICE.md`. |
| 6 | Archived release with a DOI | Missing. The repository is public; the archive needs the authors' decision. |
| 7 | Figure scripts F1, F4 to F7 | `paper/figures/`. Rebuilt byte-identical. |
| 8 | Expected-output checksums of the rerun steps | Partial. Scale manifests, reference digests and generated files have checksums. The prepared Parquet files of `s001`, `s010`, `x4` and the compression variants have none. |
| 9 | Recorded run time of convert, scale and smoke | Missing. No record holds them. |
| 10 | SQLite version statement | Done; the registered text and the run agree (section SQLite version). |

Open points:

- The registered-run guard needs a replication amendment on another host (section "Rerun on another host").
