#!/bin/sh
# Source: nebius_sweagent
# URL: https://huggingface.co/datasets/nebius/SWE-agent-trajectories
# Kind: HuggingFace dataset
# License recorded in the development notes: CC-BY-4.0
# Manifest: docs/infra/source_manifests/nebius__SWE-agent-trajectories.sha256 (14 files, 1114375946 bytes, manifest sha256 a4de18466081e5cf7c97dc13838fe49dae526aa57da57f97d9636a129b68de71)
# Every file is checked against its sha256 in the manifest; a file with a wrong hash is not kept.
# usage: RAW=work/raw sh download/fetch_nebius_sweagent.sh      (add HF_HOST=https://hf-mirror.com to use a mirror)
set -eu
cd "$(dirname "$0")/.."
RAW=${RAW:-work/raw}
python3 scripts/fetch_sources.py "$RAW" docs/infra/source_manifests --only nebius__SWE-agent-trajectories ${HF_HOST:+--hf-host "$HF_HOST"}
python3 -m harness.ingest.verify_manifest "$RAW" docs/infra/source_manifests
