#!/bin/bash
# Regenerate every number, table macro and figure of the paper from results/ (including check T1). No measurement is made.
# usage: bash scripts/regenerate_from_results.sh        (from any directory)
# Needs: the packages of requirements-figures.lock, and pdflatex with TikZ and Times fonts (figures). The readout and
# the macros need the standard library only (the readout imports harness.bench, which imports psutil).
# The numbers, the macros, and the shapes and words of the figures must match. The bytes of the PDFs also depend on the
# versions of the embedded fonts, so a difference there alone is only reported. STRICT_FIGURES=1 makes it an error.
# The script overwrites the PDFs in paper/figures; `git checkout -- 'paper/figures/*.pdf'` brings the shipped files back.
set -euo pipefail
cd "$(dirname "$0")/.."
export PYTHONDONTWRITEBYTECODE=1
BUILD=$(mktemp -d)
trap 'rm -rf "$BUILD"' EXIT
step() { printf '\n== %s\n' "$*"; }
# same FILE_A FILE_B MESSAGE: stop with exit code 1 unless the two files are byte-identical
same() { if cmp "$1" "$2"; then echo "$3"; else echo "FAIL: $1 differs from $2" >&2; exit 1; fi; }

step "1. results/ against results/SHA256SUMS"
(cd results && sha256sum -c SHA256SUMS | tail -3)

step "2. readout: timing JSONL -> agg.json, predictions.json (compared byte for byte with results/v1)"
python3 -m harness.bench.readout results/v1/timing_registered.jsonl \
  --reference results/readout_20261029/reference_merged.json --json "$BUILD/agg.json"
python3 scripts/predictions.py "$BUILD/agg.json" --policy results/readout_20261029/POLICY.json \
  --sizes results/3090/sizes_s100.jsonl --sizes-check results/v1/timing_registered.jsonl --out "$BUILD/predictions.json"
same "$BUILD/agg.json" results/v1/agg.json "agg.json identical"
same "$BUILD/predictions.json" results/v1/predictions.json "predictions.json identical"

step "3. check T1: readout of the two T1 timing files against results/t1 (byte for byte)"
python3 scripts/t1_readout.py --predictions results/v1/predictions.json --k3 results/t1/timing_t1_k3.jsonl \
  --k1 results/t1/timing_t1_k1.jsonl --reference results/readout_20261029/reference_merged.json \
  --out results/t1/t1_readout.json --macros results/t1/t1_macros.tex --verify
(cd results/t1 && sha256sum -c SHA256SUMS_copy.txt)

step "4. macros: regenerated text against paper/macros.tex"
sh scripts/build_macros.sh --out "$BUILD/macros.tex"
same "$BUILD/macros.tex" paper/macros.tex "paper/macros.tex is byte-identical to the regenerated macros ($(wc -c < "$BUILD/macros.tex") bytes)"

step "5. figures F1, F4 to F7"
python3 paper/figures/gen_figures.py > /dev/null
python3 paper/figures/verify_figures.py --rebuild --selftest | tail -14

step "6. generated files against expected/"
(cd paper && grep '\.tex$' ../expected/SHA256SUMS | sha256sum -c -)
python3 scripts/figure_content.py --check
if (cd paper && grep '\.pdf$' ../expected/SHA256SUMS | sha256sum -c - 2>/dev/null); then
  echo "all generated files match"
elif [ "${STRICT_FIGURES:-0}" = 1 ]; then
  echo "FAIL: the bytes of a figure differ" >&2; exit 1
else
  echo "NOTE: the numbers and macros match, and so do the shapes and words of every figure. The bytes of the figures marked"
  echo "      FAILED differ. The authors have seen this for fig_overview.pdf with TeX Live 2023 (paper/figures/README.md)."
  echo "      This script does not look for the cause of another difference."
fi
