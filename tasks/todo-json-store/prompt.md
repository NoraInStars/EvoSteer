# Todo JSON Store

Implement the `todostore` package in this repository. The stub in `todostore/store.py` raises `NotImplementedError`.

## Required behavior

`todostore.TodoStore(path)` keeps a todo list in a JSON file at `path` (a `str` or `pathlib.Path`).

- Each item is a dict with the keys `id` (int), `title` (str) and `done` (bool).
- `add(title: str) -> dict` strips the title, appends a new item with `done` set to `False` and returns it. Ids start at 1 and increase by 1. An id is never reused, even after the item is removed. Raise `ValueError` if the stripped title is empty.
- `list(done: bool | None = None) -> list[dict]` returns the items in the order they were added. When `done` is `True` or `False`, return only items whose `done` equals it. The returned dicts are copies: changing them must not change the store.
- `complete(item_id: int) -> dict` sets `done` to `True` for that item and returns it. Completing an already completed item is allowed.
- `remove(item_id: int) -> None` deletes the item.
- `complete` and `remove` raise `KeyError` for an unknown id.
- Every change is written to the file immediately, so a new `TodoStore` on the same path sees the same items and continues the id sequence. A missing file means an empty store, and the file is created on the first change. If the file exists but does not contain valid store data (invalid JSON), the constructor raises `ValueError`.
- The file format is up to you.

Do not modify anything under `tests/`.
