"""Benchmark task loading: prompt, repo template, hidden tests, and a content hash."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

import yaml

SPLITS = ("train", "heldout")
DEFAULT_SPLIT = "train"
DEFAULT_TIMEOUT_S = 600
DEFAULT_TEST_TIMEOUT_S = 120


class TaskError(ValueError):
    """A task directory is malformed. The message names the task id and the problem."""


@dataclass(frozen=True)
class Task:
    id: str
    root: Path
    prompt: str
    repo_template: Path
    tests_dir: Path
    split: str
    timeout_s: int
    test_timeout_s: int
    expected_tests: int | None
    content_hash: str


def _feed_tree(h: "hashlib._Hash", path: Path) -> None:
    """Feed sorted relative POSIX paths and file bytes into h, with length framing."""
    files = sorted(
        ((p.relative_to(path).as_posix(), p) for p in path.rglob("*") if p.is_file()),
        key=lambda item: item[0],
    )
    h.update(len(files).to_bytes(8, "big"))
    for rel, p in files:
        rel_b = rel.encode("utf-8")
        data = p.read_bytes()
        h.update(len(rel_b).to_bytes(8, "big"))
        h.update(rel_b)
        h.update(len(data).to_bytes(8, "big"))
        h.update(data)


def tree_hash(path: Path) -> str:
    """SHA-256 over sorted relative POSIX paths and file bytes.

    Independent of directory listing order and modification times.
    """
    h = hashlib.sha256()
    _feed_tree(h, Path(path))
    return h.hexdigest()


def _frame(h: "hashlib._Hash", label: bytes, data: bytes) -> None:
    h.update(len(label).to_bytes(8, "big"))
    h.update(label)
    h.update(len(data).to_bytes(8, "big"))
    h.update(data)


def _int_field(tid: str, data: dict, field: str, default: int | None) -> int | None:
    if field not in data or data[field] is None:
        return default
    v = data[field]
    if isinstance(v, bool) or not isinstance(v, int) or v < 1:
        raise TaskError(f"task {tid!r}: field {field!r} must be an integer >= 1, got {v!r}")
    return v


def load_task(root: Path) -> Task:
    root = Path(root)
    tid = root.name
    prompt_path = root / "prompt.md"
    template = root / "repo_template"
    tests_dir = root / "tests"
    if not prompt_path.is_file():
        raise TaskError(f"task {tid!r}: missing {prompt_path}")
    if not template.is_dir():
        raise TaskError(f"task {tid!r}: missing {template}")
    if not tests_dir.is_dir():
        raise TaskError(f"task {tid!r}: missing {tests_dir}")
    if (template / "tests").exists() or (template / "tests").is_symlink():
        raise TaskError(
            f"task {tid!r}: repo_template/tests collides with hidden tests; remove it"
        )

    yaml_path = root / "task.yaml"
    yaml_bytes: bytes | None = None
    data: dict = {}
    if yaml_path.is_file():
        yaml_bytes = yaml_path.read_bytes()
        try:
            loaded = yaml.safe_load(yaml_bytes.decode("utf-8"))
        except (yaml.YAMLError, UnicodeDecodeError) as e:
            raise TaskError(f"task {tid!r}: task.yaml is not valid YAML: {e}") from e
        if loaded is None:
            loaded = {}
        if not isinstance(loaded, dict):
            raise TaskError(f"task {tid!r}: task.yaml must be a mapping")
        data = loaded

    split = data.get("split", DEFAULT_SPLIT)
    if split is None:
        split = DEFAULT_SPLIT
    if not isinstance(split, str) or split not in SPLITS:
        raise TaskError(
            f"task {tid!r}: field 'split' must be one of {list(SPLITS)}, got {split!r}"
        )
    timeout_s = _int_field(tid, data, "timeout_s", DEFAULT_TIMEOUT_S)
    test_timeout_s = _int_field(tid, data, "test_timeout_s", DEFAULT_TEST_TIMEOUT_S)
    expected_tests = _int_field(tid, data, "expected_tests", None)

    prompt_bytes = prompt_path.read_bytes()
    try:
        prompt = prompt_bytes.decode("utf-8")
    except UnicodeDecodeError as e:
        raise TaskError(f"task {tid!r}: prompt.md is not valid UTF-8: {e}") from e

    h = hashlib.sha256()
    _frame(h, b"prompt.md", prompt_bytes)
    _frame(h, b"repo_template", bytes.fromhex(tree_hash(template)))
    _frame(h, b"tests", bytes.fromhex(tree_hash(tests_dir)))
    _frame(h, b"task.yaml", b"\x00" if yaml_bytes is None else b"\x01" + yaml_bytes)

    return Task(
        id=tid,
        root=root,
        prompt=prompt,
        repo_template=template,
        tests_dir=tests_dir,
        split=split,
        timeout_s=timeout_s,  # type: ignore[arg-type]
        test_timeout_s=test_timeout_s,  # type: ignore[arg-type]
        expected_tests=expected_tests,
        content_hash=h.hexdigest(),
    )


def load_tasks(tasks_dir: Path, split: str | None = None) -> list[Task]:
    tasks_dir = Path(tasks_dir)
    dirs = sorted((d for d in tasks_dir.iterdir() if d.is_dir()), key=lambda d: d.name)
    tasks = [load_task(d) for d in dirs]
    if split is not None:
        tasks = [t for t in tasks if t.split == split]
    return tasks
