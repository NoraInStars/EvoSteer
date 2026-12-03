# Roman Numerals
Implement the `romannum` package in this repository. The stubs in `romannum/` raise `NotImplementedError`.
## Required behavior
`romannum/core.py`
- `to_roman(n: int) -> str` converts an integer from 1 to 3999 to its standard (subtractive) Roman numeral, for example `4` -> `"IV"`, `1994` -> `"MCMXCIV"`. Raise `ValueError` if `n` is outside 1..3999. Raise `TypeError` if `n` is not an `int` (a `bool` counts as not an int).
- `from_roman(s: str) -> int` converts a canonical upper-case Roman numeral to an integer. Raise `ValueError` if `s` is empty, contains invalid characters, or is not the canonical form (for example `"IIII"`, `"IC"`, `"VX"` are invalid).
Do not modify anything under `tests/`.
