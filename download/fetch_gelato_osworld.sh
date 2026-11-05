#!/bin/sh
# Source: gelato_osworld
# URL: https://huggingface.co/datasets/mlfoundations/gelato-osworld-agent-trajectories
# Kind: HuggingFace dataset (git clone, then per-file check)
# License recorded in the development notes: MIT
# Manifest: docs/infra/source_manifests/gelato-osworld-agent-trajectories.sha256 (4334 files, 25113794 bytes, manifest sha256 cef995e220e7085e3654928e714a066fcbffa10dd504b9630dfb1ba4bdd2bfa4)
# Every file is checked against its sha256 in the manifest; a file with a wrong hash is not kept.
# usage: RAW=work/raw sh download/fetch_gelato_osworld.sh      (add HF_HOST=https://hf-mirror.com to use a mirror)
set -eu
cd "$(dirname "$0")/.."
RAW=${RAW:-work/raw}
python3 scripts/fetch_sources.py "$RAW" docs/infra/source_manifests --only gelato-osworld-agent-trajectories ${HF_HOST:+--hf-host "$HF_HOST"}
python3 -m harness.ingest.verify_manifest "$RAW" docs/infra/source_manifests
