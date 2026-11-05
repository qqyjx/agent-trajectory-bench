#!/bin/sh
# Source: webarena_infinity
# URL: https://huggingface.co/datasets/webarena-x/webarena-infinity-trajectories
# Kind: HuggingFace dataset (git clone, then per-file check)
# License recorded in the development notes: MIT
# Manifest: docs/infra/source_manifests/webarena-infinity-trajectories.sha256 (4393 files, 112248478 bytes, manifest sha256 76e5b3696a21388bce95e21d73c4364e569f1fb0f5341aa7f6a023bf0f4a9e61)
# Every file is checked against its sha256 in the manifest; a file with a wrong hash is not kept.
# usage: RAW=work/raw sh download/fetch_webarena_infinity.sh      (add HF_HOST=https://hf-mirror.com to use a mirror)
set -eu
cd "$(dirname "$0")/.."
RAW=${RAW:-work/raw}
python3 scripts/fetch_sources.py "$RAW" docs/infra/source_manifests --only webarena-infinity-trajectories ${HF_HOST:+--hf-host "$HF_HOST"}
python3 -m harness.ingest.verify_manifest "$RAW" docs/infra/source_manifests
