# Environment for a full rerun. Source it from the repository root:  . config/env.sh
# Derived from the environment file of the timing host. The limits are the registered ones (PREREG v1 section 3).
# ICDE is the run directory. It must hold up to 400 GB (raw sources, converted corpus, scale points, engine files).
export ICDE=${ICDE:-$PWD/work}
export PYTHONPATH=$PWD
[ -d "$ICDE/venv/bin" ] && export PATH=$ICDE/venv/bin:$PATH
[ -f "$ICDE/engines/env.sh" ] && . "$ICDE/engines/env.sh"   # sets CLICKHOUSE_BIN (engines/install.sh writes it)
mkdir -p "$ICDE/tmp" "$ICDE/logs"
export TMPDIR=$ICDE/tmp
export TRAJ_DATA_ROOT=$ICDE/raw
export LC_ALL=C LANG=C   # PostgreSQL initdb collation = byte order, the same as Python's string order
export OMP_NUM_THREADS=1
export CH_HTTP_PORT=${CH_HTTP_PORT:-37123} CH_TCP_PORT=${CH_TCP_PORT:-37900}
# Host guard (PREREG section 3): pause when the filesystem has < 200 GB free or < 16 GB memory is available;
# directory ceiling 400 GB; kill a guarded group above 48 GB resident memory.
export HOSTGUARD_ROOT=$ICDE
export HOSTGUARD_FS=${HOSTGUARD_FS:-$ICDE}
export HOSTGUARD_MIN_FREE_GB=200 HOSTGUARD_MAX_DIR_GB=400 HOSTGUARD_MAX_RSS_GB=48 HOSTGUARD_MIN_AVAIL_GB=16
export HOSTGUARD_LOG=$ICDE/logs/hostguard.log
export PYTHONDONTWRITEBYTECODE=1
