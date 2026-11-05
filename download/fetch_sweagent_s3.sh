#!/bin/sh
# Source: sweagent_s3
# URL: https://swe-bench-submissions.s3.amazonaws.com/ and https://raw.githubusercontent.com/SWE-bench/experiments/main/evaluation/verified/
# Kind: public S3 bucket and GitHub raw
# License recorded in the development notes: UNVERIFIED (the SWE-bench/experiments repository has no license file)
# Manifest: docs/infra/source_manifests/swebench_s3.sha256 (1912 files, 471569304 bytes, manifest sha256 ce7ec0a34521805ba50d4c2114c3c055d499187cb1a34ef2cf3f1ee9f27c5613)
# Every file is checked against its sha256 in the manifest; a file with a wrong hash is not kept.
# usage: RAW=work/raw sh download/fetch_sweagent_s3.sh      (add HF_HOST=https://hf-mirror.com to use a mirror)
set -eu
cd "$(dirname "$0")/.."
RAW=${RAW:-work/raw}
python3 scripts/fetch_sources.py "$RAW" docs/infra/source_manifests --only swebench_s3 ${HF_HOST:+--hf-host "$HF_HOST"}
python3 -m harness.ingest.verify_manifest "$RAW" docs/infra/source_manifests
