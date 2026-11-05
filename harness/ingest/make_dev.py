"""Freeze the development run ids per source (seed 900). The rest of each source is reserved."""
import hashlib
import json
import random
import sys

from .sources import DATA_ROOT, list_keys

K = {"nebius_sweagent": 300, "swegym_openhands": 300, "tau_agentsuite": 300, "tau_sierra": 60,
     "webarena_infinity": 300, "gelato_osworld": 300, "sql_react": 60,
     "rebench_openhands": 300, "sweagent_s3": 100}


def main(out):
    res = {"seed": 900, "rule": "sorted run ids -> random.Random(900).shuffle -> first K = dev; all other runs are reserved "
           "for the registered evaluation and must not be timed before the PREREG merges", "sources": {}}
    for s, k in K.items():
        ids = sorted(list_keys(s, DATA_ROOT))
        order = list(ids)
        random.Random(900).shuffle(order)
        res["sources"][s] = {"n_runs": len(ids), "ids_sha256": hashlib.sha256("\n".join(ids).encode()).hexdigest(),
                             "dev": sorted(order[:k])}
        print(s, len(ids), min(k, len(ids)), flush=True)
    json.dump(res, open(out, "w"), indent=1, sort_keys=True)


if __name__ == "__main__":
    main(sys.argv[1])
