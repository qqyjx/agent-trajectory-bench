#!/bin/sh
# Source: swegym_openhands
# URL: https://huggingface.co/datasets/SWE-Gym/OpenHands-Sampled-Trajectories
# Kind: HuggingFace dataset
# License recorded in the development notes: UNVERIFIED (dataset card has no license field; the SWE-Gym repository is MIT)
# Manifest: docs/infra/source_manifests/SWE-Gym__OpenHands-Sampled-Trajectories.sha256 (5 files, 301101058 bytes, manifest sha256 f8baaeb778924b837671e5d08aa72e9949afbf91c265fbdb3e6d7c113e685aff)
# Every file is checked against its sha256 in the manifest; a file with a wrong hash is not kept.
# usage: RAW=work/raw sh download/fetch_swegym_openhands.sh      (add HF_HOST=https://hf-mirror.com to use a mirror)
set -eu
cd "$(dirname "$0")/.."
RAW=${RAW:-work/raw}
python3 scripts/fetch_sources.py "$RAW" docs/infra/source_manifests --only SWE-Gym__OpenHands-Sampled-Trajectories ${HF_HOST:+--hf-host "$HF_HOST"}
python3 -m harness.ingest.verify_manifest "$RAW" docs/infra/source_manifests
