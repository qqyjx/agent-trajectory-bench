#!/bin/bash
# Driver for the full rerun, in the order of the paper:
#   download, convert, scale, load, smoke, timing, readout, macros, figures
# usage: bash run_all.sh [STAGE ...]      (no argument: all stages; STAGE is one of the nine names above)
# Environment: ICDE (run directory, default ./work), see config/env.sh. Install the engines first (engines/install.sh).
#   Stage timing: A0 (amendment), DISK (block device of the run directory), CORES (default: the cores of the amendment).
#   Stage readout: TIMING_JSONL (the timing file to read, if the run directory holds one besides the published file).
# Every stage that has a record in results/ compares its output with that record and stops on a difference.
# Stages 1 to 6 need a host like the one in hardware/timing_host.md and take days (README, section Run time).
# Stages 7 to 9 need no measurement and take seconds: `bash scripts/regenerate_from_results.sh` runs them from results/.
set -euo pipefail
cd "$(dirname "$0")"
. config/env.sh
PY=python3
STAGES=("$@")
[ ${#STAGES[@]} -gt 0 ] || STAGES=(download convert scale load smoke timing readout macros figures)
SOURCES=${SOURCES:-"nebius_sweagent rebench_openhands tau_agentsuite webarena_infinity gelato_osworld swegym_openhands sweagent_s3 tau_sierra sql_react"}
OUT=${OUT:-$ICDE/rerun_outputs}   # outputs of stages 7 and 8 (the files in results/ are not overwritten)
mkdir -p "$OUT"
say() { printf '\n== %s  %s\n' "$(date '+%F %T %Z')" "$*"; }
# same FILE_A FILE_B MESSAGE: stop with exit code 1 unless the two files are byte-identical
same() { if cmp "$1" "$2"; then echo "$3"; else echo "FAIL: $1 differs from $2" >&2; exit 1; fi; }

stage_download() {
  for f in download/fetch_*.sh; do
    rc=0; RAW=$ICDE/raw sh "$f" || rc=$?
    if [ "$rc" = 2 ]; then echo "WARNING: $f cannot fetch its source (see README, section Missing)"; elif [ "$rc" != 0 ]; then exit "$rc"; fi
  done
}

stage_convert() {
  for s in $SOURCES; do
    $PY -m harness.ingest.export "$s" "$ICDE/unified_full" > "$ICDE/logs/convert_$s.log"
    $PY -m harness.ingest.export "$s" "$ICDE/unified_dev" --dev data/splits/dev_runs.json > "$ICDE/logs/convert_dev_$s.log"
  done
  $PY scripts/check_outputs.py stats "$ICDE/unified_full"
}

stage_scale() {
  $PY -m harness.scale.gen "$ICDE/unified_full" "$ICDE/scale" --replica 4
  for p in s001 s010 s100 x4; do
    $PY scripts/check_outputs.py manifest "$ICDE/scale/$p/manifest.json" "results/3090/manifest_$p.json"
  done
}

stage_load() {
  # Prepared Parquet files of the layouts (L1 nested, L2 normalized, L3 content-addressed). The engines load from
  # these files inside each timing block (`--build`), so the load seconds are in the timing records.
  for p in s001 s010 s100; do
    $PY -m harness.engines.prep "$ICDE/scale/$p/unified" "$ICDE/work/$p/prep"
  done
  # x4 and the s100 compression variants do not fit the DuckDB memory limit in one pass. scripts/a0_prep_fix.py
  # finishes them (see its docstring); it checks every output against its source by row count and row hash.
  $PY -m harness.engines.prep "$ICDE/scale/x4/unified" "$ICDE/work/x4/prep" \
    || echo "prep x4 stopped; scripts/a0_prep_fix.py x4 completes blobs.parquet and nested.parquet"
  ICDE=$ICDE $PY scripts/a0_prep_fix.py x4
  $PY -m harness.engines.prep "$ICDE/scale/s100/unified" "$ICDE/work/s100/prep_snappy" --compression snappy \
    || echo "prep snappy stopped; scripts/a0_prep_fix.py s100-snappy re-encodes nested.parquet"
  ICDE=$ICDE $PY scripts/a0_prep_fix.py s100-snappy
  ICDE=$ICDE $PY scripts/a0_prep_fix.py s100-none
  # Query parameters (amendment A0): drawn from s001, task counts from s100, seed 0.
  $PY -m harness.queries.params "$ICDE/work/s001/prep" "$OUT/params_a0.json" --count-prep "$ICDE/work/s100/prep"
  same "$OUT/params_a0.json" docs/prereg/params_a0.json "params_a0.json identical to the registered file"
  # Python reference digests of the 19 queries at the four scales.
  $PY -m harness.bench.reference --data-root "$ICDE/work" --scales s001,s010,s100,x4 \
    --params docs/prereg/params_a0.json --out "$OUT/reference_merged.json"
  $PY scripts/check_outputs.py reference "$OUT/reference_merged.json" results/readout_20261029/reference_merged.json
}

stage_smoke() {
  # Dev subset only: 16 engine/layout combinations x 19 queries, every result equal to the Python reference.
  $PY -m harness.smoke --unified "$ICDE/unified_dev" --work "$ICDE/work_smoke" --out "$OUT/smoke_dev.json"
  $PY scripts/check_outputs.py smoke "$OUT/smoke_dev.json"
}

stage_timing() {
  # The registered run, with the arguments that the guard (harness/prereg_a0.py) requires. The original command line
  # was not recorded; this one is rebuilt from the guard and from the env record of results/v1/timing_registered.jsonl.
  export PREREG_MERGED=${PREREG_MERGED:-$($PY -c "import json;print(json.load(open('${A0:-docs/prereg/A0.json}'))['prereg_commit'])")}
  if ! git cat-file -e "$PREREG_MERGED^{commit}" 2>/dev/null; then
    echo "The registration commit $PREREG_MERGED is not in this repository (it lives in the paper repository)." >&2
    echo "Run: python3 scripts/make_replication_a0.py --cores <16 cores of NUMA node 0>, commit the two files," >&2
    echo "then: DISK=<device> A0=docs/prereg/A0_replication.json bash run_all.sh timing   (README, section Rerun on another host)." >&2
    exit 3
  fi
  # The interference check reads the counters of this device. With a name that does not exist it would find nothing.
  if ! awk -v d="${DISK:-}" '$3 == d {f = 1} END {exit !f}' /proc/diskstats; then
    echo "Set DISK to the block device that holds $ICDE, by its name in /proc/diskstats (sda in the registered run)." >&2
    exit 3
  fi
  local cores
  cores=${CORES:-$($PY -c "import json;c=json.load(open('${A0:-docs/prereg/A0.json}'))['cores'];print(c if isinstance(c,str) else ','.join(map(str,c)))")}
  local new=$ICDE/results/timing_registered.jsonl
  mkdir -p "$ICDE/results"
  $PY -m harness.hostguard --root "$ICDE" --fs "$HOSTGUARD_FS" --min-free-gb 200 --max-dir-gb 400 --max-rss-gb 48 \
    --min-avail-gb 16 --cores "$cores" -- \
    $PY -m harness.bench.timing --data-root "$ICDE/work" --plan docs/prereg/plan_v1.json --cores "$cores" --disk "$DISK" \
      --params docs/prereg/params_a0.json --a0 "${A0:-docs/prereg/A0.json}" --build --unload --out "$new"
  TIMING_JSONL=${TIMING_JSONL:-$new}   # a readout in the same call reads the new file
}

stage_readout() {
  local published=results/v1/timing_registered.jsonl new=$ICDE/results/timing_registered.jsonl
  if [ -z "${TIMING_JSONL:-}" ] && [ -e "$new" ]; then
    echo "There are two timing files. Set TIMING_JSONL=$new for the new run or TIMING_JSONL=$published for the published one." >&2
    exit 3
  fi
  local T=${TIMING_JSONL:-$published}
  # The size table (P4, withdrawn) compares two records of the authors' host, so a new run leaves it out.
  local sizes=()
  [ "$T" != "$published" ] || sizes=(--sizes results/3090/sizes_s100.jsonl --sizes-check "$T")
  echo "timing file: $T"
  $PY -m harness.bench.readout "$T" --reference results/readout_20261029/reference_merged.json --json "$OUT/agg.json"
  $PY scripts/predictions.py "$OUT/agg.json" --policy results/readout_20261029/POLICY.json "${sizes[@]}" --out "$OUT/predictions.json"
  if [ "$T" = "$published" ]; then
    same "$OUT/agg.json" results/v1/agg.json "agg.json identical to results/v1"
    same "$OUT/predictions.json" results/v1/predictions.json "predictions.json identical to results/v1"
  fi
  # Check T1 (docs/prereg/CHECK_T1_THREADS.md): its readout reads results/t1 and the registered predictions.
  $PY scripts/t1_readout.py --predictions results/v1/predictions.json --k3 results/t1/timing_t1_k3.jsonl \
    --k1 results/t1/timing_t1_k1.jsonl --reference results/readout_20261029/reference_merged.json \
    --out "$OUT/t1_readout.json" --macros "$OUT/t1_macros.tex"
  same "$OUT/t1_readout.json" results/t1/t1_readout.json "t1_readout.json identical to results/t1"
  same "$OUT/t1_macros.tex" results/t1/t1_macros.tex "t1_macros.tex identical to results/t1"
}

stage_macros() { sh scripts/build_macros.sh --verify; }
stage_figures() {
  # matplotlib and PyMuPDF are not in the timing environment (requirements-figures.lock, README section Regenerate)
  local fig=${FIG_PY:-$ICDE/venv-figures/bin/python}
  [ -x "$fig" ] || fig=$PY
  "$fig" paper/figures/gen_figures.py >/dev/null && "$fig" paper/figures/verify_figures.py --rebuild --selftest | tail -14
}

for s in "${STAGES[@]}"; do
  say "stage $s"
  t0=$(date +%s)
  "stage_$s"
  say "stage $s done in $(( $(date +%s) - t0 )) s"
done
