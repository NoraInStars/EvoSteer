"""Reading CSV columns and computing statistics."""


def read_column(path: str, column: str) -> list[float]:
    raise NotImplementedError


def summarize(values: list[float]) -> dict:
    raise NotImplementedError
