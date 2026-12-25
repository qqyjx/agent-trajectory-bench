# Figures F1, F4 to F7

This file is copied from the paper repository. The sections on the figure specification and on draft captions
are left out. The paper sources (`sections/*.tex`) are not part of this package: `gen_figures.py` reads the
query class names from `query_class_names.txt` (the caption text of `tab:queries`), and `verify_figures.py`
skips its check that the paper includes each PDF.

Build and check from the repository root:

    python3 paper/figures/gen_figures.py [--manifest]          # all five PDFs; --manifest lists every value drawn
    python3 paper/figures/verify_figures.py --rebuild --selftest

Tools used: Python 3.10.12, matplotlib 3.10.1 (usetex), numpy 2.2.6, pdfTeX 1.40.22 (TeX Live 2022) with tikz,
fontawesome5, fix-cm, Times (ptm) and Courier (pcr); PyMuPDF 1.27.2.2 for the checks. The Python packages are in
`requirements-figures.lock`; `requirements.lock` is the timing environment.

With TeX Live 2023 and the same Python packages, four files are byte-identical. `fig_overview.pdf` has other bytes and the
same shapes and words: it embeds Font Awesome 5.15.4 instead of 5.15.3, and pdfTeX 1.40.25 names the fonts differently.
`expected/figure_content.txt` holds the shapes and words of the shipped files; `scripts/figure_content.py` compares them.

| File | Role |
|---|---|
| `gen_figures.py` | Reads the inputs, asserts every value against a second source, writes the four data figures with matplotlib, writes `fig_overview_data.tex` and builds `fig_overview.pdf` with pdflatex |
| `fig_overview.tex` | TikZ source of F1; reads `../macros.tex` and `fig_overview_data.tex` |
| `fig_overview_data.tex` | Generated: engine colours, glyph counts, square sides of F1 |
| `verify_figures.py` | Page size, fonts, glyph size, overlaps, images, bounds, inclusion in the paper, sha256 over two rebuilds, self-test |
| `fig_overview.pdf` | F1, `fig:overview`, 516 pt x 4.6 cm |
| `fig_speedup.pdf` | F4, `fig:speedup`, 252 pt x 4.6 cm |
| `fig_scaling.pdf` | F5, `fig:scaling`, 252 pt x 4.8 cm |
| `fig_nested.pdf` | F6, `fig:nested`, 252 pt x 4.8 cm |
| `fig_fts.pdf` | F7, `fig:fts`, 252 pt x 4.4 cm |

Each PDF has the width of its placeholder (`\columnwidth` or `\textwidth`), so `\includegraphics[width=...]` does not
scale it. Text is 8 pt (ticks, axis labels, legends, F1 titles) and 7 pt (annotations, F1 body). Fonts are Type 1.

## Style

- Engine colours, the same in all five figures: DuckDB `#12477D`, ClickHouse `#4A9BD5`, Parquet `#A6D1EE` (blue:
  column stores), PostgreSQL `#C0392B`, SQLite `#E8963A` (red and orange: row stores), JSONL `#7E5FA3`.
  `validate_palette.py` of the dataviz skill, all pairs: worst CVD dE 11.6, worst normal-vision dE 16.5. In F5, F6 and
  F7 the engine is also named by position or text. In F4 colour alone names the column engine; the two colours differ
  in lightness, so they stay apart in grayscale.
- Neutral marks: dashed black line = a registered criterion (F4: 5; F6: 2 and 10; F7: one tenth of the time without
  index). Dotted black = slope 1 (F5). Light grey area = the registered window or expectation (F5: `s010` to `s100`;
  F6: the side P3 expected). Hatching = the flagged block (F7 only).
- F1 panels: green = data (sources, schema), slate = storage (layouts, engines), amber = measurement and readout.

## Element to source

F1 (`fig_overview.tex`). Text counts are macros of `paper/macros.tex`; glyph counts come from `fig_overview_data.tex`.

| Element | Source |
|---|---|
| "9 sources"; runs, steps, GB of text | `\corpusSources`, `\corpusRuns`, `\corpusSteps`, `\corpusTextGB` |
| five agent kinds, one dot per source | `harness/ingest/sources.py` `SOURCES` (agent type of each source), checked against `source_stats.json` |
| "public releases, checked by SHA-256" | `sections/benchmark.tex`, Trajectories and sources |
| run and step attributes | `sections/benchmark.tex`, Schema and layouts; `docs/infra/trajectory_schema.md` |
| kind chips and counts | `\corpusMessages`, `\corpusToolCalls`, `\corpusObservations` |
| L1, L2, L3 glyphs, `runs`, `steps`, `blobs` | `sections/benchmark.tex`, Schema and layouts |
| "40.3 % distinct texts" | `\prepBlobSharePct` |
| engine matrix (16 filled cells, JSONL L1 only) | base blocks of `results/v1/agg.json`; `\nBaseCombos`, `\nVariants` |
| engine icons (embedded, server, file, script) | kind column of `tab:engines` |
| class letters and names | caption of `tab:queries`; one dot per query from `harness/queries/defs.py` `QUERIES` |
| scale squares | area proportional to `steps` of `results/3090/manifest_*.json`; x4 drawn as `replicas` = 4 copies of s100 |
| runs per scale | `\scaleXFourRuns`, `\scaleSOneZeroZeroRuns`, `\scaleSZeroOneZeroRuns`, `\scaleSZeroZeroOneRuns` |
| blocks, cells | `\blocksTotal`, `\cellsAllCells` |
| "registered before the run" | predictions and timing protocol, `docs/prereg/PREREG_V1.md`. The readout policy was fixed after the run and before the timing records were read (`results/readout_20261029/RECORD.md`) |
| P1 to P7 chips | `\verdictPOne` ... `\verdictPSeven`; P4 withdrawn (`sections/protocol.tex`) |
| "same verdicts under all 16 policies" | `\sensNPolicies`; `sections/results.tex`, Completeness and correctness |

F4 (`fig_speedup.pdf`): bars = `predictions.P1.units[].ratio` and `predictions.P7.units[].ratio` (row time over
column time, from 1); fill = engine of `den.cell`; `result` false = light tint of that colour (`MISS_TINT`) with an edge
in the full colour; dashed line = 5, behind the bars. Checked: ratio = num.ms / den.ms; num and den are the fastest L2
cells of agg.json; macros `\predPOne...Ratio`; 9 of 11 units true, Q07 and Q17 false.

F5 (`fig_scaling.pdf`): lines = agg.json `median_ms`, L2, base blocks, four scales; x = `steps` of the manifests;
coloured = the eight P6 queries; grey = the other eleven; dotted = slope 1 from the `s010` point of each P6 query to
`s100`; labels at the `x4` point. Checked: s100 over s010 equals `predictions.P6.per_engine` and `\predPSix...Ratio`.

F6 (`fig_nested.pdf`): dots = agg.json `median_ms` L1 over L2 at s100, base blocks, pairs with both cells ok;
diamonds = queries that read only `runs` (`RUN_ONLY` of `scripts/macros_extra.py`); black tick = median; label =
query of the largest ratio; dashed lines 2 and 10; shading = the side that P3 expected. Checked: equal to the P3 units
and to `\nestRatio...`, `\nestMedian...`, `\nestMax...`, `\nestMaxQuery...`, `\nestRunOnlyMax...`. One pair is
skipped: ClickHouse Q19 (L1 cell `error`).

F7 (`fig_fts.pdf`): bars = `predictions.P5.units[].num.ms` (no index) and `den.ms` (index); hatch =
`den.flagged`; number = `ratio`, bold when the unit is true; dashed tick = num.ms / 10. Checked: cells equal agg.json,
variant names, flags, `\predPFive...Ratio`.
