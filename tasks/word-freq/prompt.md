# Word Frequency
Implement the `wordfreq` package in this repository. The stubs in `wordfreq/` raise `NotImplementedError`.
## Required behavior
`wordfreq/core.py`
- `tokenize(text: str) -> list[str]` lower-cases `text` and returns its words in order. A word is a maximal run of ASCII letters, digits and apostrophes (`'`); everything else separates words. Leading and trailing apostrophes are stripped from each word, and tokens that become empty are dropped. For example `"Don't stop, 'now'!"` -> `["don't", "stop", "now"]`.
- `count_words(text: str) -> dict[str, int]` returns how many times each token from `tokenize(text)` occurs.
- `top_n(text: str, n: int) -> list[tuple[str, int]]` returns the `n` most frequent words as `(word, count)` tuples, sorted by count descending and then by word ascending. If there are fewer than `n` distinct words, return all of them. Raise `ValueError` if `n` is negative.
`wordfreq/cli.py`
- `main(argv: list[str] | None = None) -> int` takes `argv` without the program name (when `None`, use `sys.argv[1:]`). Usage: `wordfreq FILE [N]` with `N` defaulting to 10.
- Read FILE as UTF-8 and print one line per entry of `top_n`, formatted `word: count`, then return `0`.
- If the arguments are wrong (no FILE, more than two arguments, `N` not a non-negative integer) or the file cannot be read, print a message to standard error, print nothing to standard output, and return `2`. Do not raise.
`python -m wordfreq FILE [N]` must behave the same as `main`.
Do not modify anything under `tests/`.
