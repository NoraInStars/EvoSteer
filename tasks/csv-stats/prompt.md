# CSV Stats

Implement the `csvstats` package in this repository. The stubs in `csvstats/` raise `NotImplementedError`.

## Required behavior

`csvstats/core.py`

- `read_column(path: str, column: str) -> list[float]` reads the CSV file at `path` (UTF-8, first row is the header) and returns the values of `column` as floats, in row order. Cells that are empty or only whitespace are skipped. Raise `KeyError` if the column is not in the header. Raise `ValueError` if a non-empty cell is not a number.
- `summarize(values: list[float]) -> dict` returns a dict with the keys `count` (int), `min`, `max`, `mean` and `median` (floats). The median of an even number of values is the mean of the two middle values. Raise `ValueError` if `values` is empty.

`csvstats/cli.py`

- `main(argv: list[str] | None = None) -> int` is the command-line entry point. It takes `argv` without the program name (when `None`, use `sys.argv[1:]`).
- Usage: `csvstats FILE COLUMN`.
- Print one line per statistic to standard output, in the order `count`, `min`, `max`, `mean`, `median`, formatted as `name: value`. Format `count` as an integer and the others with `format(value, "g")`. Return `0`.
- If the number of arguments is not exactly two, the file cannot be read, the column is missing, a cell is not numeric, or the column has no values, print a message to standard error, print nothing to standard output, and return `2`. Do not raise.

`python -m csvstats FILE COLUMN` must behave the same as `main([FILE, COLUMN])`.

Do not modify anything under `tests/`.
