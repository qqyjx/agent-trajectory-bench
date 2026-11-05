# Reproduction notes

This file is named in the header of `paper/macros.tex`, which `scripts/gen_macros.py` writes.
The header text is fixed by the generator, so the file name stays.
See `README.md` for the full package description.

## Tables

The tables of the paper read their numbers from `paper/macros.tex`. To rebuild and check the macros
without any measurement:

    sh scripts/build_macros.sh --verify      # paper/macros.tex equals the regenerated text
    bash scripts/regenerate_from_results.sh  # readout, macros and figures, all checked

The inputs of the macros and their sha256 values are written into the header of `paper/macros.tex`.
