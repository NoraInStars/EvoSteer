# FizzBuzz CLI

Implement the `fizzbuzz` package in this repository. The stubs in `fizzbuzz/` raise `NotImplementedError`.

## Required behavior

`fizzbuzz/core.py`

- `fizzbuzz(n: int) -> str` returns `"FizzBuzz"` if `n` is divisible by 15, `"Fizz"` if divisible by 3, `"Buzz"` if divisible by 5, otherwise `str(n)`.
- `fizzbuzz_range(start: int, stop: int) -> list[str]` returns `fizzbuzz(i)` for every `i` from `start` to `stop`, both inclusive. It returns an empty list when `start > stop`.

`fizzbuzz/cli.py`

- `main(argv: list[str] | None = None) -> int` is the command-line entry point. It takes `argv` without the program name (when `None`, use `sys.argv[1:]`).
- Usage: `fizzbuzz [START] STOP`. With one number, the range is `1..STOP`. With two numbers, the range is `START..STOP`.
- Print one result per line to standard output and return `0`.
- If the arguments are missing, non-integer, or more than two, print a message to standard error and return `2`. Do not raise.

`python -m fizzbuzz 5` must print the same output as `main(["5"])`.

Do not modify anything under `tests/`.
