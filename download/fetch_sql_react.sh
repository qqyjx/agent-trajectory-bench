#!/bin/sh
# Source: sql_react. The 140 ReAct SQL-agent traces of the authors' own runs (1.8 MB).
# There is no public host. The traces are part of this repository (data/sql_traces/). No network is used.
# usage: RAW=work/raw sh download/fetch_sql_react.sh
# If $RAW/sql_traces is missing, the script copies data/sql_traces/ there (the converter reads $RAW/sql_traces).
# Then it checks the files against the manifest.
# Manifest: docs/infra/source_manifests/sql_traces.sha256 (140 files, 1795929 bytes, manifest sha256 0b7a2d78e17282b1c1b9b93b67c7d2f73660a4030ad00db8c6534916af20d8b4)
set -eu
cd "$(dirname "$0")/.."
RAW=${RAW:-work/raw}
if [ ! -d "$RAW/sql_traces" ]; then
  mkdir -p "$RAW"
  cp -R data/sql_traces "$RAW/sql_traces"
fi
python3 -m harness.ingest.verify_manifest "$RAW" docs/infra/source_manifests
