# Changelog

## 0.2.0

- Command line: `--help` and `--version` (argparse).
- A path that does not exist now exits with code 2 and a one-line message on stderr. Before, it was
  scanned as an empty directory and reported "0 hits" with exit code 0.
- Notebooks (`.ipynb`) are parsed as JSON. Only code cells are scanned, and a hit is reported as
  `path:cell N:line`. Before, the raw JSON text was scanned line by line. A notebook that is not valid
  JSON is still scanned as plain text.
- The ten rule patterns are unchanged, so the baseline in EVAL.md (written for 0.1.0) still applies.

## 0.1.0

- First version: ten line patterns for seven checklist sections.
