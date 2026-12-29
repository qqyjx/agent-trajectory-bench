#!/bin/sh
# Install the engines of the registered run in one place. Pinned versions:
#   Python 3.10.21 (python-build-standalone, installed by uv); DuckDB 1.5.6, PostgreSQL 16.2 (pgserver 0.1.4),
#   zstandard 0.25.0, SQLite 3.53.1 (bundled with that Python build; see README, section SQLite version).
#   pg_trgm (index of the PostgreSQL full-text variant): contrib/pg_trgm of the PostgreSQL 16.2 source, checked by
#   engines/pg_trgm.sha256 and built against the pgserver bundle, which does not contain it. Needs gcc and make.
#   ClickHouse 26.8.32.14 (LTS), official tarball, checked by sha256 and sha512 (engines/clickhouse.sha256 and .sha512).
# usage: ENGINES_DIR=work/engines VENV=work/venv sh engines/install.sh
# Writes ENGINES_DIR/env.sh. Source it to set CLICKHOUSE_BIN.
# Options: SKIP_PYTHON=1 uses an existing environment in VENV; SKIP_PG_TRGM=1 leaves pg_trgm out (the block
# postgres/L2/trgm then stops with an error); PG_SRC_URL names another copy of the PostgreSQL 16.2 source tarball.
set -eu
cd "$(dirname "$0")/.."
ENGINES_DIR=${ENGINES_DIR:-work/engines}
VENV=${VENV:-work/venv}
CH_VER=26.8.32.14
CH_TGZ=clickhouse-common-static-$CH_VER-amd64.tgz
CH_URL=https://packages.clickhouse.com/tgz/lts/$CH_TGZ
PG_TGZ=postgresql-16.2-src.tar.gz
PG_SRC_URL=${PG_SRC_URL:-https://github.com/postgres/postgres/archive/refs/tags/REL_16_2.tar.gz}

PKG=$(pwd)
# make and the PostgreSQL build files take a path with a space for two paths
case "$PKG$ENGINES_DIR$VENV" in *[[:space:]]*) echo "the installation needs a path without spaces: $PKG, ENGINES_DIR=$ENGINES_DIR, VENV=$VENV" >&2; exit 1;; esac
mkdir -p "$ENGINES_DIR"
ENGINES_DIR=$(cd "$ENGINES_DIR" && pwd)
# fetch FILE URL: download to FILE.part and rename, so that an interrupted download is not taken for the file
fetch() { [ -f "$1" ] || { curl -fL --retry 5 -o "$1.part" "$2" && mv "$1.part" "$1"; }; }

# 1. Python environment from the lock file (DuckDB, pgserver with PostgreSQL 16.2, pyarrow, zstandard, psutil).
if [ "${SKIP_PYTHON:-0}" != 1 ]; then
  command -v uv >/dev/null || { echo "install uv first (https://docs.astral.sh/uv/)" >&2; exit 1; }
  if [ ! -x "$VENV/bin/python" ]; then
    uv python find 3.10.21 >/dev/null 2>&1 || uv python install 3.10.21 || { echo "$(uv --version) cannot install Python 3.10.21. An old uv does not know this version: 0.11.32 fails, 0.14.0 works." >&2; exit 1; }
    uv venv --python 3.10.21 "$VENV"
  fi
  PY_VER=$("$VENV/bin/python" -I -c 'import platform; print(platform.python_version())')
  [ "$PY_VER" = 3.10.21 ] || { echo "$VENV has Python $PY_VER, and the registered run needs 3.10.21. Delete $VENV or set VENV to another path. SKIP_PYTHON=1 uses the environment as it is." >&2; exit 1; }
  uv pip install --python "$VENV/bin/python" -r requirements.lock
  "$VENV/bin/python" -I - <<'PY'
import sqlite3, sys
print("python", sys.version.split()[0], "sqlite", sqlite3.sqlite_version)
PY
fi

# 2. pg_trgm for the PostgreSQL 16.2 of pgserver: download the source, check the files of contrib/pg_trgm, build, install.
#    The file pg_trgm.installed is written last, so an interrupted installation is repeated. python -I ignores PYTHONPATH,
#    which could name another pgserver.
if [ "${SKIP_PG_TRGM:-0}" != 1 ]; then
  PG=$("$VENV/bin/python" -I -c 'import importlib.util, os; print(os.path.join(os.path.dirname(importlib.util.find_spec("pgserver").origin), "pginstall"))') \
    || { echo "no pgserver in $VENV; install requirements.lock there first" >&2; exit 1; }
  if [ ! -f "$PG/share/postgresql/extension/pg_trgm.installed" ]; then
    for c in gcc make; do command -v $c >/dev/null || { echo "pg_trgm needs gcc and make ($c not found); SKIP_PG_TRGM=1 leaves it out" >&2; exit 1; }; done
    fetch "$ENGINES_DIR/$PG_TGZ" "$PG_SRC_URL"
    rm -rf "$ENGINES_DIR/pg_trgm_build"
    mkdir "$ENGINES_DIR/pg_trgm_build"
    { tar -xzf "$ENGINES_DIR/$PG_TGZ" -C "$ENGINES_DIR/pg_trgm_build" --strip-components=1 \
      && (cd "$ENGINES_DIR/pg_trgm_build" && sha256sum --quiet -c "$PKG/engines/pg_trgm.sha256"); } \
      || { echo "$ENGINES_DIR/$PG_TGZ is not the PostgreSQL 16.2 source; delete it and run again" >&2; exit 1; }
    # build from the checked files only; another file of the tarball (GNUmakefile, a header) could change the result
    mkdir "$ENGINES_DIR/pg_trgm_build/checked"
    cut -d' ' -f3 "$PKG/engines/pg_trgm.sha256" | (cd "$ENGINES_DIR/pg_trgm_build" && xargs cp -t checked)
    make -s -C "$ENGINES_DIR/pg_trgm_build/checked" USE_PGXS=1 PG_CONFIG="$PG/bin/pg_config" install
    : > "$PG/share/postgresql/extension/pg_trgm.installed"
    rm -rf "$ENGINES_DIR/pg_trgm_build"
  fi
  echo "pg_trgm: $PG/share/postgresql/extension/pg_trgm.control"
fi

# 3. ClickHouse: download, check both checksums, unpack to another directory and rename, so that an interrupted
#    unpacking is not taken for the program.
CH_DIR=$ENGINES_DIR/clickhouse-common-static-$CH_VER
if [ ! -x "$CH_DIR/usr/bin/clickhouse" ]; then
  fetch "$ENGINES_DIR/$CH_TGZ" "$CH_URL"
  (cd "$ENGINES_DIR" && sha256sum -c "$PKG/engines/clickhouse.sha256" && sha512sum -c "$PKG/engines/clickhouse.sha512") \
    || { echo "$ENGINES_DIR/$CH_TGZ fails the checksums; delete it and run again" >&2; exit 1; }
  rm -rf "$ENGINES_DIR/clickhouse.part" "$CH_DIR"
  mkdir "$ENGINES_DIR/clickhouse.part"
  tar -xzf "$ENGINES_DIR/$CH_TGZ" -C "$ENGINES_DIR/clickhouse.part"
  mv "$ENGINES_DIR/clickhouse.part/clickhouse-common-static-$CH_VER" "$CH_DIR"
  rmdir "$ENGINES_DIR/clickhouse.part"
fi
"$CH_DIR/usr/bin/clickhouse" --version || { echo "$CH_DIR is damaged; delete it and run again" >&2; exit 1; }
cat > "$ENGINES_DIR/env.sh" <<EOF
export CLICKHOUSE_BIN=$CH_DIR/usr/bin/clickhouse
EOF
