#!/bin/sh
# Install the engines of the registered run in one place. Pinned versions:
#   Python 3.10.21 (python-build-standalone, installed by uv); DuckDB 1.5.6, PostgreSQL 16.2 (pgserver 0.1.4),
#   zstandard 0.25.0, SQLite 3.53.1 (bundled with that Python build; see README, section SQLite version).
#   ClickHouse 26.8.32.14 (LTS), official tarball, checked by sha256 and sha512 (engines/clickhouse.sha256 and .sha512).
# usage: ENGINES_DIR=work/engines VENV=work/venv sh engines/install.sh
# Writes ENGINES_DIR/env.sh. Source it to set CLICKHOUSE_BIN.
set -eu
cd "$(dirname "$0")/.."
ENGINES_DIR=${ENGINES_DIR:-work/engines}
VENV=${VENV:-work/venv}
CH_VER=26.8.32.14
CH_TGZ=clickhouse-common-static-$CH_VER-amd64.tgz
CH_URL=https://packages.clickhouse.com/tgz/lts/$CH_TGZ

mkdir -p "$ENGINES_DIR"
ENGINES_DIR=$(cd "$ENGINES_DIR" && pwd)

# 1. Python environment from the lock file (DuckDB, pgserver with PostgreSQL 16.2, pyarrow, zstandard, psutil).
if [ "${SKIP_PYTHON:-0}" != 1 ]; then
  command -v uv >/dev/null || { echo "install uv first (https://docs.astral.sh/uv/)" >&2; exit 1; }
  uv venv --python 3.10.21 "$VENV"
  uv pip install --python "$VENV/bin/python" -r requirements.lock
  "$VENV/bin/python" - <<'PY'
import sqlite3, sys
print("python", sys.version.split()[0], "sqlite", sqlite3.sqlite_version)
PY
fi

# 2. ClickHouse: download, check both checksums, unpack.
if [ ! -x "$ENGINES_DIR/clickhouse-common-static-$CH_VER/usr/bin/clickhouse" ]; then
  [ -f "$ENGINES_DIR/$CH_TGZ" ] || curl -fL --retry 5 -o "$ENGINES_DIR/$CH_TGZ" "$CH_URL"
  (cd "$ENGINES_DIR" && sha256sum -c "$OLDPWD/engines/clickhouse.sha256" && sha512sum -c "$OLDPWD/engines/clickhouse.sha512")
  tar -xzf "$ENGINES_DIR/$CH_TGZ" -C "$ENGINES_DIR"
fi
cat > "$ENGINES_DIR/env.sh" <<EOF
export CLICKHOUSE_BIN=$ENGINES_DIR/clickhouse-common-static-$CH_VER/usr/bin/clickhouse
EOF
"$ENGINES_DIR/clickhouse-common-static-$CH_VER/usr/bin/clickhouse" --version
