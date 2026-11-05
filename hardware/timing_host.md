# Timing host of the registered run

Every value below comes from a record in this package. The last column names the record.
A value that no record holds is listed under "Not recorded". Nothing was measured again for this file.

| Item | Value | Source |
|---|---|---|
| Host name | `debian` | `env` record of `results/v1/timing_registered.jsonl` |
| CPU | 2 sockets, Intel Xeon Gold 5218R | `results/3090/_provenance.json` (`host`); `docs/prereg/PREREG_V1.md` section 3 |
| Cores used | 16 logical cores `3-8,10-19`, all on NUMA node 0, one thread per physical core | `env` record (`cores`, `affinity`); `docs/prereg/A0.json` |
| NUMA node 0 | logical cores 0-19 and 40-59 | `docs/prereg/PREREG_V1.md` section 3 |
| Memory | 125 GB in total (`_provenance.json`); NUMA node 0 has 65,640,832 kB and node 1 has 66,018,484 kB | `_provenance.json`; first `block` record (`numa_before`), summed by `scripts/records_summary.py` |
| Memory limit of the run | 48 GB for the timing process tree; pause below 16 GB available | `env` record (`hostguard_env`) |
| Kernel | Linux 5.10.0-17-amd64, x86_64, glibc 2.31 | `env` record (`platform`); `_provenance.json` |
| Python | 3.10.21 (python-build-standalone installed by uv) | `env` record (`python`); `_provenance.json` |
| Disk | device `sda`, counters taken from `/dev/sda`; rotational disk (`rotational=1`) | `env` record (`disk_device`); development notes of the paper repository (`INFRA_3090.md`, section 8, item 6), not part of this package |
| Disk limit of the run | 400 GB under the run directory; pause below 200 GB free on `/data` | `env` record (`hostguard_env`) |
| Shared host | other tenants were active; vLLM workers of another project ran on NUMA node 1 | `block` records (`busiest_other_processes`, `foreign_cpu_cores_node0`, `foreign_io_mbps`); `docs/prereg/PREREG_V1.md` section 3 |
| Engine memory settings | DuckDB `memory_limit` 32GB; ClickHouse query limit 34,359,738,368 bytes and load limit 42,949,672,960 bytes; PostgreSQL `shared_buffers` 8GB, `effective_cache_size` 24GB, `work_mem` 256MB; SQLite `cache_size` 8 GiB; 16 threads | `env` record (`engine_settings_configured`) |
| Run time | first block start 2026-10-26 07:05 PDT, last block record 2026-10-29 07:37 PDT | `scripts/records_summary.py` |

## Not recorded

- CPU clock, turbo state, microarchitecture revision and cache sizes.
- Disk model, interface and file system.
- Operating system distribution and release. The kernel and glibc strings are recorded.
- Memory type and speed.
- BIOS and power settings.

## Reproduce this table's derived values

    python3 scripts/records_summary.py results/v1/timing_registered.jsonl
