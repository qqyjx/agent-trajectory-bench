#!/bin/sh
# Source: rebench_openhands
# URL: https://huggingface.co/datasets/nebius/SWE-rebench-openhands-trajectories
# Kind: HuggingFace dataset
# License recorded in the development notes: CC-BY-4.0
# Manifest: docs/infra/source_manifests/nebius__SWE-rebench-openhands-trajectories.sha256 (6 files, 2079557168 bytes, manifest sha256 9c2d8cceb603ab1fa46c8de9387259969e2b2c6ed2e1ce5775e2363584037f99)
# Every file is checked against its sha256 in the manifest; a file with a wrong hash is not kept.
# usage: RAW=work/raw sh download/fetch_rebench_openhands.sh      (add HF_HOST=https://hf-mirror.com to use a mirror)
set -eu
cd "$(dirname "$0")/.."
RAW=${RAW:-work/raw}
python3 scripts/fetch_sources.py "$RAW" docs/infra/source_manifests --only nebius__SWE-rebench-openhands-trajectories ${HF_HOST:+--hf-host "$HF_HOST"}
python3 -m harness.ingest.verify_manifest "$RAW" docs/infra/source_manifests
