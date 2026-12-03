"""Tokenizing and counting."""


def tokenize(text: str) -> list[str]:
    raise NotImplementedError


def count_words(text: str) -> dict[str, int]:
    raise NotImplementedError


def top_n(text: str, n: int) -> list[tuple[str, int]]:
    raise NotImplementedError
