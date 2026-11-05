`dev_runs.json` is the development split of the study: 2,020 run ids chosen with seed 900.
The registration (`docs/prereg/PREREG_V1.md`, section 0) states that the authors saw timings on these runs before the
registration. The scale points exclude them. The file is kept because three steps need it:
`harness.scale.gen` (exclusion), `harness.smoke` (the smoke subset) and `harness.codeid` (part of the code identifier).
It holds run ids only, no trajectory text.
