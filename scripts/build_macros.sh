#!/bin/sh
# Regenerate paper/macros.tex from the registered artefacts. Run from the repository root.
# Add --verify to check that the file on disk equals the regenerated text.
exec python3 scripts/gen_macros.py results/v1/agg.json results/v1/predictions.json --out paper/macros.tex \
  --timing results/v1/timing_registered.jsonl --sources docs/infra/source_stats.json \
  --manifests results/3090/manifest_s001.json results/3090/manifest_s010.json results/3090/manifest_s100.json results/3090/manifest_x4.json \
  --sizes results/3090/sizes_s100.jsonl \
  --t1 results/t1/t1_readout.json --prereg docs/prereg/PREREG_V1.md "$@"
