"""Write the query parameters to a JSON file (the parameter list of amendment A0).

usage: python -m harness.queries.params DRAW_PREP OUT.json [--count-prep COUNT_PREP]
A0: DRAW_PREP = work/s001/prep (all parameters are drawn from the 1% point), COUNT_PREP = work/s100/prep
(task counts for the Q17 candidates). Every random draw uses seed 0 (`defs.SEED`). The timing harness reads
the file with --params, so the three scale points and the k-fold replicas share one set of parameters.
"""
import argparse
import json

from .defs import derive_params


def main(draw_prep: str, out: str, count_prep: str = None) -> dict:
    P = derive_params(draw_prep, count_prep)
    with open(out, "w") as f:
        json.dump(P, f, indent=1, sort_keys=True, ensure_ascii=False)
        f.write("\n")
    return P


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("draw_prep")
    ap.add_argument("out")
    ap.add_argument("--count-prep", default=None)
    a = ap.parse_args()
    main(a.draw_prep, a.out, a.count_prep)
