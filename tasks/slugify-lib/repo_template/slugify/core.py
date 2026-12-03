"""Slug functions."""

from typing import Iterable


def slugify(text: str, separator: str = "-", max_length: int | None = None) -> str:
    raise NotImplementedError


def is_slug(value: str) -> bool:
    raise NotImplementedError


def unique_slug(text: str, existing: Iterable[str]) -> str:
    raise NotImplementedError
