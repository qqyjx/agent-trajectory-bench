# What differs from the registered files

The authors replaced these strings before publication. No number, timing, digest, count or query result changed.

- Accounts of the shared host, in the `user` field of `busiest_other_processes`: neutral labels `u1`, `u2`, ...
- Process names of the shared host, in the `comm` field of `busiest_other_processes`: neutral labels `p1`, `p2`, ...
- The run directory and the account of the authors in paths and records: `/data/run` and `user`.
- Names of a second host and of other projects of the authors, and one note on who wrote the plan. The name of one other project, which ran on the second NUMA node of the timing host, stays in `docs/prereg/PREREG_V1.md` and in three code comments.

The registered files keep their original sha256 below. The authors hold the originals and give them to the Reproducibility Committee on request.
`scripts/regenerate_from_results.sh` rebuilds `agg.json`, `predictions.json`, the T1 readout and every macro from the published copies, byte for byte.

| File | sha256 of the original | sha256 of the published copy |
|---|---|---|
| `docs/prereg/PREREG_V1.md` | `6c10c3bd092beef155e88a08379ba9ad595afe1804d83aa91e431adcab5c7ba2` | `e19274fe92d423bdf1eaeaf77ddacd7641803c5c867379566c887f2738fd4c65` |
| `harness/hostguard.py` | `01740be52ce4bd641a739d31835d40f2f4eb44b6ee7cb1a40afb25c350c10d30` | `eceeb53e93819119869edcda5e3c764075b5a47809b225349a41c83543dfdad4` |
| `results/3090/_provenance.json` | `52007fafbc652fe13bb367858e603791d398907f6f857f655784c2aeb5857688` | `376cf457de7da7d3dddb7cdbabf15fa2868e514610dcdef77b69f9d28b784af3` |
| `results/3090/manifest_s001.json` | `51e733e06abd79918b747b7f2484cccf95df7cad38cc5bad1e2e8fb6b66b7ac4` | `9c9dd95685d6d583e12993d301e56334a4e2cfb4dd882d1f73f58479b65f1d61` |
| `results/3090/manifest_s010.json` | `963f31cbede2dfbf8835a2ccf511da9b4ec51d580a21cdf1143dcc0cbbece8f5` | `ca4b34d07c4f93418656d59a928a8d3884f9c95c61ca0f3dcc55615a0c36f2a2` |
| `results/3090/manifest_s100.json` | `c40fb622ca38aa96546e0591216fe0bdada73f90962c79dbe389016a9bd30266` | `8cad61b8c99e07eb61c93554b0cc6ef5845422e2cc33d4b7d3881dbba96db2ce` |
| `results/3090/manifest_x4.json` | `2c318ce78f6f6addaa7799997d62ee74b48d92328732bfb67cdcc4039dd8f7bb` | `ddcd5eaf9e261f744865e1b639cc9553f8552fd6eed5a07bdde2e4bb37630d40` |
| `results/readout_20261029/RECORD.md` | `e8ba2f16cc65a6a088222281df58db3aef7dba2d358b1cd80ac653b19c9199c2` | `ffb117e43bc29b8edad2f4cef77486ea4fbbb0dfabc56212b2baba47ca305c14` |
| `results/t1/timing_t1_k1.jsonl` | `9ee53d0e7a71141d7ef559ba17ff3795dd9f1fd2c719b651d1fc21679d038e05` | `0139a43f7de18fbd6472cf358e09657865055be2a2f18dc6491e351cba09749b` |
| `results/t1/timing_t1_k3.jsonl` | `8d243d97c449db9bff40d68938e9b9e869ef18d3190a445d4361213595d1e6ee` | `e48f27fc9bbad41009a6d4250f55c2d845bac53f2c04fc0359ee424e1a5b98d2` |
| `results/v1/timing_registered.jsonl` | `48a99c065db87829c9f6acdf8bd5d435c032af0dc9d0b25cc1dead9ea19ddc26` | `c1f9f861aac3c32e7afec15d87f96ffa91ecf9511a8f132890b97d2617083ba9` |
| `tests/test_t1.py` | `3872ea78cb89e4cff626b53960b4a2b623989292189944c539b7e30c000a4b3c` | `1bd548a5d26c418a9cc848e3c3afdef44f5f7b23a277a45833a22bbab4288045` |
| `results/t1/t1_readout.json` (only its two input sha256 values, which follow from the row above) | `0a5126d2c1df4a14bd6314985d674183ca08db89235cbcc50a88e7ee21cf5f53` | `56dae28b2c8580dc4993381207e71c4ee6d06075d25d8a0b9ea22294cbdd907b` |

`paper/macros.tex` differs from the paper repository only in the four comment lines that give the sha256 of its inputs. Every macro value is the same.

The tag `registered-harness` keeps the registered code byte for byte. Its `harness/hostguard.py` therefore still names the second host in one comment, and `harness/engines/ch_e.py` and `harness/ingest/sources.py` still have default paths in the home directory of an account on the timing host.
