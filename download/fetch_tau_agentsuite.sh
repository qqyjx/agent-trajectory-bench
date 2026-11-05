#!/bin/sh
# Source: tau_agentsuite
# URL: https://huggingface.co/datasets/AgentSuite/tau-bench-trajectories
# Kind: HuggingFace dataset
# License recorded in the development notes: UNVERIFIED (dataset card has no license field; tau-bench itself is MIT)
# Manifest: docs/infra/source_manifests/AgentSuite__tau-bench-trajectories.sha256 (32 files, 112193457 bytes, manifest sha256 a57a88d798615a4a45dd4655ad230e44c8b8f65bbe811bd74457adc58b0c0ce7)
# Every file is checked against its sha256 in the manifest; a file with a wrong hash is not kept.
# usage: RAW=work/raw sh download/fetch_tau_agentsuite.sh      (add HF_HOST=https://hf-mirror.com to use a mirror)
set -eu
cd "$(dirname "$0")/.."
RAW=${RAW:-work/raw}
python3 scripts/fetch_sources.py "$RAW" docs/infra/source_manifests --only AgentSuite__tau-bench-trajectories ${HF_HOST:+--hf-host "$HF_HOST"}
python3 -m harness.ingest.verify_manifest "$RAW" docs/infra/source_manifests
