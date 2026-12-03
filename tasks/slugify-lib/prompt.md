# Slugify Library

Implement the `slugify` package in this repository. The stubs in `slugify/` raise `NotImplementedError`.

## Required behavior

`slugify/core.py`

- `slugify(text: str, separator: str = "-", max_length: int | None = None) -> str` turns text into a URL slug:
  1. Normalize with Unicode NFKD and drop characters that do not encode to ASCII (so `"Café"` becomes `"Cafe"`).
  2. Lowercase the text.
  3. Replace every run of characters that are not ASCII letters or digits with a single `separator`.
  4. Remove leading and trailing separators.
  5. If `max_length` is not `None`, cut the result to at most `max_length` characters, then remove any trailing separator left by the cut.
  
  Return `""` when nothing remains.
- `is_slug(value: str) -> bool` returns `True` only for non-empty strings made of lowercase ASCII letters and digits in groups joined by single hyphens (for example `"hello-world-2"`). Leading, trailing or doubled hyphens, uppercase letters and other characters give `False`.
- `unique_slug(text: str, existing: Iterable[str]) -> str` returns `slugify(text)` if it is not in `existing`. Otherwise it returns the first of `slug-2`, `slug-3`, ... that is not in `existing`. When `slugify(text)` is empty, use `untitled` as the base slug.

Do not modify anything under `tests/`.
