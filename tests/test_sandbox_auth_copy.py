"""Property test for copy_auth_data footprint."""

from __future__ import annotations

import tempfile
from pathlib import Path

from hypothesis import given, settings, strategies as st

from evosteer.runner import AUTH_DATA_RELATIVE_PATH
from evosteer.sandbox import copy_auth_data

AUTH_REL = Path(AUTH_DATA_RELATIVE_PATH)

_segment = st.sampled_from(
    [".kiro", "steering", "AppData", "Local", "kiro-cli", "a", "b", "c", "docs", "x.txt"]
)
_rel_path = st.lists(_segment, min_size=1, max_size=4).map(lambda parts: Path(*parts))
def _conflicts_with_auth(rel: Path) -> bool:
    """True if planting a file at rel would block creating the auth file path
    (a file where a directory is needed, or a directory at the auth file)."""
    if rel == AUTH_REL:
        return False
    return rel.parts == AUTH_REL.parts[: len(rel.parts)] or rel.parts[: len(AUTH_REL.parts)] == AUTH_REL.parts


_tree = st.dictionaries(
    _rel_path.filter(lambda p: not _conflicts_with_auth(p)), st.binary(max_size=16), max_size=8
)


def _plant(root: Path, tree: dict[Path, bytes]) -> None:
    for rel, data in sorted(tree.items(), key=lambda kv: len(kv[0].parts)):
        dest = root / rel
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.is_dir():
                continue
            dest.write_bytes(data)
        except (FileExistsError, NotADirectoryError):
            continue  # path conflicts with a file/dir already planted


def _snapshot(root: Path) -> tuple[dict[str, bytes], set[str]]:
    files: dict[str, bytes] = {}
    dirs: set[str] = set()
    for p in root.rglob("*"):
        rel = p.relative_to(root).as_posix()
        if p.is_dir():
            dirs.add(rel)
        else:
            files[rel] = p.read_bytes()
    return files, dirs


# Feature: kiro-cli-login-auth, Property 5: copying authentication data never touches any other path under the Fake_Home
# **Validates: Requirements 4.4, 4.6, 6.2**
@settings(max_examples=150, deadline=None)
@given(
    real_tree=_tree,
    fake_tree=_tree,
    real_auth=st.one_of(st.none(), st.binary(max_size=32)),
    fake_auth=st.one_of(st.none(), st.binary(max_size=32)),
)
def test_copy_auth_data_footprint(real_tree, fake_tree, real_auth, fake_auth):
    with tempfile.TemporaryDirectory() as tmp:
        real_home = Path(tmp) / "real"
        fake_home = Path(tmp) / "fake"
        real_home.mkdir()
        fake_home.mkdir()
        _plant(real_home, real_tree)
        _plant(fake_home, fake_tree)
        # Auth file planted last so it is authoritative where the tree allows it.
        for root, data in ((real_home, real_auth), (fake_home, fake_auth)):
            if data is not None:
                _plant(root, {AUTH_REL: data})

        before_files, before_dirs = _snapshot(fake_home)
        real_before = _snapshot(real_home)

        copy_auth_data(fake_home, real_home)

        after_files, after_dirs = _snapshot(fake_home)
        auth_key = AUTH_REL.as_posix()

        changed = {
            k
            for k in before_files.keys() | after_files.keys()
            if before_files.get(k) != after_files.get(k)
        }
        assert changed <= {auth_key}
        # Only ancestor directories of the auth file may be new.
        ancestors = {p.as_posix() for p in AUTH_REL.parents if p.as_posix() != "."}
        assert (after_dirs - before_dirs) <= ancestors
        assert before_dirs <= after_dirs
        # Nothing under .kiro changes.
        def kiro(d):
            return {k: v for k, v in d.items() if k == ".kiro" or k.startswith(".kiro/")}
        assert kiro(before_files) == kiro(after_files)
        assert {d for d in before_dirs if d.startswith(".kiro")} == {
            d for d in after_dirs if d.startswith(".kiro")
        }
        # Source home untouched.
        assert _snapshot(real_home) == real_before
        # Copy happened when source exists as a file.
        src = real_home / AUTH_REL
        if src.is_file():
            assert (fake_home / AUTH_REL).read_bytes() == src.read_bytes()
