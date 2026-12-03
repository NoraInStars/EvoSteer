import os
from pathlib import Path

import pytest
from hypothesis import given, strategies as st

from evosteer.tasks import TaskError, load_task, load_tasks, tree_hash


def make_task(root: Path, yaml_text: str | None = None) -> Path:
    (root / "repo_template").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "prompt.md").write_text("do it", encoding="utf-8")
    (root / "repo_template" / "a.py").write_text("x = 1\n")
    (root / "tests" / "test_a.py").write_text("def test_a(): pass\n")
    if yaml_text is not None:
        (root / "task.yaml").write_text(yaml_text)
    return root


def test_defaults(tmp_path):
    t = load_task(make_task(tmp_path / "t1"))
    assert (t.id, t.split, t.timeout_s, t.test_timeout_s, t.expected_tests) == (
        "t1", "train", 600, 120, None)
    assert t.prompt == "do it"


def test_yaml_values(tmp_path):
    t = load_task(make_task(tmp_path / "t1", "split: heldout\ntimeout_s: 5\ntest_timeout_s: 6\nexpected_tests: 3\n"))
    assert (t.split, t.timeout_s, t.test_timeout_s, t.expected_tests) == ("heldout", 5, 6, 3)


@pytest.mark.parametrize("bad,field", [
    ("split: dev", "split"), ("timeout_s: 0", "timeout_s"), ("timeout_s: 1.5", "timeout_s"),
    ("test_timeout_s: x", "test_timeout_s"), ("expected_tests: 0", "expected_tests"),
    ("expected_tests: true", "expected_tests"), ("a: [", "YAML"),
])
def test_invalid_yaml_fields(tmp_path, bad, field):
    with pytest.raises(TaskError) as e:
        load_task(make_task(tmp_path / "t1", bad))
    assert "t1" in str(e.value) and field in str(e.value)


@pytest.mark.parametrize("missing", ["prompt.md", "repo_template", "tests"])
def test_missing_paths(tmp_path, missing):
    root = make_task(tmp_path / "t1")
    target = root / missing
    if target.is_dir():
        import shutil
        shutil.rmtree(target)
    else:
        target.unlink()
    with pytest.raises(TaskError, match=missing):
        load_task(root)


def test_template_tests_collision(tmp_path):
    root = make_task(tmp_path / "t1")
    (root / "repo_template" / "tests").mkdir()
    with pytest.raises(TaskError, match="collides with hidden tests"):
        load_task(root)


def test_hash_changes(tmp_path):
    root = make_task(tmp_path / "t1")
    h0 = load_task(root).content_hash
    assert load_task(root).content_hash == h0
    os.utime(root / "prompt.md", (1, 1))
    assert load_task(root).content_hash == h0
    (root / "task.yaml").write_text("split: train\n")
    h1 = load_task(root).content_hash
    assert h1 != h0
    (root / "repo_template" / "a.py").rename(root / "repo_template" / "b.py")
    h2 = load_task(root).content_hash
    assert h2 not in (h0, h1)
    (root / "tests" / "test_a.py").write_text("changed")
    h3 = load_task(root).content_hash
    assert h3 not in (h0, h1, h2)
    (root / "tests" / "new.py").write_text("")
    assert load_task(root).content_hash != h3


def test_load_tasks_order_and_split(tmp_path):
    make_task(tmp_path / "b", "split: heldout")
    make_task(tmp_path / "a")
    make_task(tmp_path / "c")
    assert [t.id for t in load_tasks(tmp_path)] == ["a", "b", "c"]
    assert [t.id for t in load_tasks(tmp_path, "train")] == ["a", "c"]
    assert [t.id for t in load_tasks(tmp_path, "heldout")] == ["b"]


@given(st.dictionaries(st.from_regex(r"[a-z]{1,4}(/[a-z]{1,4})?", fullmatch=True),
                       st.binary(max_size=16), max_size=5))
def test_tree_hash_order_independent(files):
    import tempfile
    with tempfile.TemporaryDirectory() as d1, tempfile.TemporaryDirectory() as d2:
        def write(base, items):
            for rel, data in items:
                p = Path(base) / rel
                if p.parent.is_file() or p.is_dir():
                    return False
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)
            return True
        items = list(files.items())
        try:
            ok1 = write(d1, items)
            ok2 = write(d2, list(reversed(items)))
        except (FileExistsError, NotADirectoryError, IsADirectoryError, PermissionError):
            return
        if ok1 and ok2:
            assert tree_hash(Path(d1)) == tree_hash(Path(d2))


def test_hash_changes_on_add_remove_and_prompt_edit(tmp_path):
    root = make_task(tmp_path / "t1")
    h0 = load_task(root).content_hash
    (root / "repo_template" / "extra.py").write_text("y = 2\n")
    h1 = load_task(root).content_hash
    assert h1 != h0
    (root / "repo_template" / "extra.py").unlink()
    assert load_task(root).content_hash == h0
    (root / "prompt.md").write_text("do it differently", encoding="utf-8")
    assert load_task(root).content_hash != h0


def test_template_tests_file_collision(tmp_path):
    root = make_task(tmp_path / "t1")
    (root / "repo_template" / "tests").write_text("not a dir")
    with pytest.raises(TaskError, match="collides with hidden tests"):
        load_task(root)


def test_load_tasks_invalid_dir_names_task(tmp_path):
    make_task(tmp_path / "good")
    (tmp_path / "bad").mkdir()
    with pytest.raises(TaskError, match="bad"):
        load_tasks(tmp_path)
