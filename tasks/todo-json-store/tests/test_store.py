import pytest

from todostore import TodoStore


@pytest.fixture
def path(tmp_path):
    return tmp_path / "todos.json"


def test_add_returns_item(path):
    s = TodoStore(path)
    assert s.add("  buy milk ") == {"id": 1, "title": "buy milk", "done": False}
    assert s.add("walk dog")["id"] == 2


def test_add_empty_title(path):
    s = TodoStore(path)
    for bad in ["", "   "]:
        with pytest.raises(ValueError):
            s.add(bad)
    assert s.list() == []


def test_list_order_and_filter(path):
    s = TodoStore(path)
    s.add("a")
    s.add("b")
    s.add("c")
    s.complete(2)
    assert [i["title"] for i in s.list()] == ["a", "b", "c"]
    assert [i["title"] for i in s.list(done=True)] == ["b"]
    assert [i["title"] for i in s.list(done=False)] == ["a", "c"]


def test_list_returns_copies(path):
    s = TodoStore(path)
    s.add("a")
    s.list()[0]["title"] = "changed"
    s.add("b")
    assert s.list() == [
        {"id": 1, "title": "a", "done": False},
        {"id": 2, "title": "b", "done": False},
    ]


def test_complete(path):
    s = TodoStore(path)
    s.add("a")
    assert s.complete(1) == {"id": 1, "title": "a", "done": True}
    assert s.complete(1)["done"] is True


def test_remove(path):
    s = TodoStore(path)
    s.add("a")
    s.add("b")
    assert s.remove(1) is None
    assert [i["id"] for i in s.list()] == [2]


def test_unknown_id_raises_key_error(path):
    s = TodoStore(path)
    s.add("a")
    with pytest.raises(KeyError):
        s.complete(99)
    with pytest.raises(KeyError):
        s.remove(99)


def test_ids_are_not_reused(path):
    s = TodoStore(path)
    s.add("a")
    s.add("b")
    s.remove(2)
    assert s.add("c")["id"] == 3


def test_persistence_across_instances(path):
    s = TodoStore(path)
    s.add("a")
    s.add("b")
    s.complete(1)
    s2 = TodoStore(path)
    assert s2.list() == [
        {"id": 1, "title": "a", "done": True},
        {"id": 2, "title": "b", "done": False},
    ]


def test_id_sequence_survives_reload_after_remove(path):
    s = TodoStore(path)
    s.add("a")
    s.add("b")
    s.remove(2)
    assert TodoStore(path).add("c")["id"] == 3


def test_missing_file_is_empty_and_invalid_json_rejected(path, tmp_path):
    assert TodoStore(path).list() == []
    assert not path.exists()
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError):
        TodoStore(bad)
