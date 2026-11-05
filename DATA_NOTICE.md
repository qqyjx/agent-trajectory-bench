# Data use

## What this package does not contain

The package does not contain the eight public trajectory sources. It does not contain the converted Parquet files,
the scale points or the engine files. It contains download scripts that fetch each public source from its own host
and check every file by sha256 against `docs/infra/source_manifests/`.

## What this package contains

The source `sql_react` is the authors' own data: 140 ReAct SQL-agent traces (1,795,929 bytes) from the authors' runs.
The files are in `data/sql_traces/`, with the same relative paths as in `docs/infra/source_manifests/sql_traces.sha256`.
`download/fetch_sql_react.sh` copies them to the run directory and checks each file by sha256.
The traces hold the task text, the SQL statements, the model replies and the tool outputs of the runs.
The tasks are the local subset of Spider 2.0-lite (task ids `local001` and up). The task questions, the external-knowledge
documents (the "Background knowledge" texts) and the database rows that appear in the tool outputs come from Spider 2.0-lite,
repository `github.com/xlang-ai/Spider2`. The GitHub API reported the license of that repository as MIT on 2026-11-03.
The run records, the model replies and the SQL statements are the authors' own work, under the MIT license of this package.
The authors did not check whether single databases inside Spider 2.0-lite carry their own licenses.

## Licenses of the sources

Each source keeps its own license. The table lists what the development notes of the study recorded on 2026-10-21.
The notes are not part of this package. A row marked UNVERIFIED was not confirmed.
You must check the license of each source yourself before you use or redistribute its files.

| Source name | Public host | License recorded | Status |
|---|---|---|---|
| `nebius_sweagent` | HuggingFace `nebius/SWE-agent-trajectories` | CC-BY-4.0 | recorded |
| `rebench_openhands` | HuggingFace `nebius/SWE-rebench-openhands-trajectories` | CC-BY-4.0 | recorded |
| `tau_agentsuite` | HuggingFace `AgentSuite/tau-bench-trajectories` | The dataset card has no license field. The tau-bench code is MIT. | UNVERIFIED for this dataset |
| `webarena_infinity` | HuggingFace `webarena-x/webarena-infinity-trajectories` | MIT | recorded |
| `gelato_osworld` | HuggingFace `mlfoundations/gelato-osworld-agent-trajectories` | MIT | recorded |
| `swegym_openhands` | HuggingFace `SWE-Gym/OpenHands-Sampled-Trajectories` | The dataset card has no license field. The SWE-Gym repository is MIT. | UNVERIFIED |
| `sweagent_s3` | Public S3 bucket `swe-bench-submissions` (4 SWE-agent submissions) and GitHub `SWE-bench/experiments` | The `SWE-bench/experiments` repository has no license file. | UNVERIFIED |
| `tau_sierra` | GitHub `sierra-research/tau-bench`, `historical_trajectories/` | MIT | recorded |
| `sql_react` | None. These are the authors' own ReAct SQL-agent traces (140 files, 1.8 MB) on Spider 2.0-lite tasks, shipped in `data/sql_traces/`. | MIT, as the code (authors' own records). The Spider 2.0-lite parts inside the traces: MIT (`xlang-ai/Spider2`, GitHub API, 2026-11-03). | shipped in the package |

`download/SOURCES.tsv` holds the same list with the file count, the byte count and the sha256 of each manifest.
Two more manifests (`sammshen__taubench-sonnet-traces`, `xlangai__AgentTrek`) are kept because the code identifier
covers the whole manifest directory. Their sources were checked but not used in the study.

## Code and registered records

The code is under the MIT license (`LICENSE`). The traces in `data/sql_traces/` are the authors' own data and fall
under the same license (see "What this package contains" for the parts that come from Spider 2.0-lite). No separate data
license is set for them. The timing records, the readout outputs and the
registered protocol come from the authors' own measurements; they fall under the same MIT license.
The repository is private until the authors sign off the paper.

## Development split

`data/splits/dev_runs.json` lists the 2,020 run ids of the development subset (seed 900). The registration states
that the study saw these runs before the registration. The scale points exclude them. The file is needed to rerun the
scale step, the smoke test and the code identifier. It contains run ids and hashes, not trajectory text.
