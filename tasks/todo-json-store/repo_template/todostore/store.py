"""JSON-backed todo store."""


class TodoStore:
    def __init__(self, path):
        raise NotImplementedError

    def add(self, title: str) -> dict:
        raise NotImplementedError

    def list(self, done: bool | None = None) -> list[dict]:
        raise NotImplementedError

    def complete(self, item_id: int) -> dict:
        raise NotImplementedError

    def remove(self, item_id: int) -> None:
        raise NotImplementedError
