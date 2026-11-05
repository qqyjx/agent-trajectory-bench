# Readout policy (ruling before the registered data were read)

Ruling by the main session (ICDE 2027 session), 10-29 evening (LA), before the registered timing JSONL was read.
The executor had not read the content of `results/timing_registered.jsonl` when this file was committed.
The file `POLICY.json` is the input `--policy` of `scripts/predictions.py`. PREREG v1 does not state these rules.

| Key | Value | Rule and basis |
|---|---|---|
| `flagged` | `include` | Cells of blocks marked `interference_flagged` stay in the main numbers (PREREG section 3: the rerun result is kept and marked). The result with `exclude` is reported next to it, with the number of flagged blocks and their cells. |
| `timeout` | `directional` | A timed-out cell is the lower bound 600 000 ms (PREREG section 3: 600 s limit). It is used by direction, see below. `error` and `wrong_result` cells never have a value (PREREG section 2: a wrong-result cell does not enter a comparison). |
| `undetermined` | `fail` | A unit without a decided result counts as not satisfied; the denominator stays as registered. The result with `drop` is reported next to it. |
| `p6_unit` | `pooled` | P6 counts the 16 (engine, query) pairs together, as P3 counts (engine, query) pairs. The result per engine is reported next to it. |

## Timeout, by direction

- "Slower by at least k times" (P1, P7, P3 first side, P5): a timed-out cell on the slow side gives a lower bound. The unit is true when the bound already reaches k. Otherwise it is undetermined, never false. A timed-out cell on the fast side makes the unit undetermined.
- "Within 2 times" or "at most 12" (P2, P3 second side, P6): a timeout on either side makes the unit undetermined.
- "Fastest combination": timed-out cells do not compete, unless every combination of the unit timed out.

## Literal readings confirmed

- P2: "all combinations" means every engine and layout of the base blocks. This reproduces the ratios 1.42 and 2.10 of PREREG section 0.
- P3 holds when both sides hold. Each side has 19 queries; the two engines of a side give 38 pairs.
- P5 holds when all six (engine, query) pairs are at least 10 times faster with the index.
- P4 is descriptive. The sizes come from `results/3090/sizes_s100.jsonl` (before registration). The `size_bytes` of the registered timing JSONL cross-check them; differences are listed.
- The share of lost cells (timeout, error, wrong result) is given for three denominators: all cells, base cells, cells at s010 and s100.

## Output of all policies

`predictions.json` holds the verdict under all 16 combinations of `flagged`, `timeout` (`directional` or `exclude`), `undetermined` and `p6_unit` (`sensitivity`). The report names every prediction whose verdict depends on the combination.
