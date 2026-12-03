import subprocess
import sys

import pytest

from csvstats.cli import main
from csvstats.core import read_column, summarize


@pytest.fixture
def csv_file(tmp_path):
    p = tmp_path / "data.csv"
    p.write_text("name,price,qty\na,1.5,2\nb,,3\nc, 2.5 ,4\nd,4,5\n", encoding="utf-8")
    return str(p)


def test_read_column_skips_blank_cells(csv_file):
    assert read_column(csv_file, "price") == [1.5, 2.5, 4.0]


def test_read_column_returns_floats(csv_file):
    values = read_column(csv_file, "qty")
    assert values == [2.0, 3.0, 4.0, 5.0]
    assert all(isinstance(v, float) for v in values)


def test_read_column_missing_column(csv_file):
    with pytest.raises(KeyError):
        read_column(csv_file, "nope")


def test_read_column_non_numeric(csv_file):
    with pytest.raises(ValueError):
        read_column(csv_file, "name")


def test_summarize_odd():
    s = summarize([3.0, 1.0, 2.0])
    assert s == {"count": 3, "min": 1.0, "max": 3.0, "mean": 2.0, "median": 2.0}
    assert isinstance(s["count"], int)


def test_summarize_even_median():
    s = summarize([4.0, 1.0, 3.0, 2.0])
    assert s["median"] == 2.5
    assert s["mean"] == 2.5


def test_summarize_empty():
    with pytest.raises(ValueError):
        summarize([])


def test_cli_output(csv_file, capsys):
    assert main([csv_file, "price"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines == [
        "count: 3",
        "min: 1.5",
        "max: 4",
        "mean: 2.66667",
        "median: 2.5",
    ]


def test_cli_wrong_arg_count(csv_file, capsys):
    for argv in ([], [csv_file], [csv_file, "price", "extra"]):
        assert main(argv) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.strip() != ""


def test_cli_bad_inputs(csv_file, tmp_path, capsys):
    assert main([str(tmp_path / "missing.csv"), "price"]) == 2
    assert main([csv_file, "nope"]) == 2
    assert main([csv_file, "name"]) == 2
    empty = tmp_path / "empty.csv"
    empty.write_text("x\n\n", encoding="utf-8")
    assert main([str(empty), "x"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.strip() != ""


def test_module_entry_point(csv_file):
    p = subprocess.run(
        [sys.executable, "-m", "csvstats", csv_file, "qty"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert p.returncode == 0
    assert p.stdout.splitlines()[0] == "count: 4"
