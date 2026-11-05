#!/bin/sh
# Source: tau_sierra
# URL: https://raw.githubusercontent.com/sierra-research/tau-bench/main/historical_trajectories/
# Kind: GitHub raw
# License recorded in the development notes: MIT
# Manifest: docs/infra/source_manifests/sierra__tau-bench.sha256 (5 files, 52362081 bytes, manifest sha256 7cd51fb2505d0b934b044a9bf7067df56ae2a6bf902392c82a1f45eff5526739)
# Every file is checked against its sha256 in the manifest; a file with a wrong hash is not kept.
# usage: RAW=work/raw sh download/fetch_tau_sierra.sh      (add HF_HOST=https://hf-mirror.com to use a mirror)
set -eu
cd "$(dirname "$0")/.."
RAW=${RAW:-work/raw}
python3 scripts/fetch_sources.py "$RAW" docs/infra/source_manifests --only sierra__tau-bench ${HF_HOST:+--hf-host "$HF_HOST"}
python3 -m harness.ingest.verify_manifest "$RAW" docs/infra/source_manifests
