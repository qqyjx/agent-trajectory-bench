| engine | layout | size at 100% (GB) | load (s) | peak RSS during load (GB) | engine + prepared files at 4x (GB) | largest k that fits 400 GB | registered k |
|---|---|---|---|---|---|---|---|
| clickhouse | L1 | 4.8 | 111 | 20.5 | 43.3 | 35 | 4 |
| clickhouse | L2 | 4.9 | 112 | 16.8 | 43.5 | 35 | 4 |
| clickhouse | L3 | 5.4 | 94 | 16.9 | 34.0 | 51 | 4 |
| duckdb | L1 | 26.8 | 107 | 29.3 | 131.1 | 11 | 4 |
| duckdb | L2 | 26.9 | 54 | 20.6 | 131.5 | 11 | 4 |
| duckdb | L3 | 18.9 | 46 | 16.5 | 83.9 | 18 | 4 |
| parquet | L1 | 2.3 | 0 | 0.6 | 23.9 | 67 | 4 |
| parquet | L2 | 2.3 | 0 | 0.6 | 23.9 | 67 | 4 |
| parquet | L3 | 3.1 | 0 | 0.6 | 23.9 | 67 | 4 |
| jsonl_zstd | L1 | 2.3 | 253 | 3.6 | 33.1 | 47 | 4 |
| postgres | L1 | 7.0 | 1332 | 14.0 | 51.8 | 29 | 4 |
| postgres | L2 | 14.4 | 1373 | 19.4 | 81.3 | 18 | 4 |
| postgres | L3 | 12.5 | 1083 | 19.1 | 53.2 | 32 | 4 |
| sqlite | L1 | 23.7 | 266 | 12.7 | 118.9 | 12 | 4 |
| sqlite | L2 | 26.3 | 320 | 11.8 | 129.2 | 11 | 4 |
| sqlite | L3 | 19.9 | 385 | 12.0 | 63.4 | 29 | 4 |
