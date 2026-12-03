import subprocess
import sys

from fizzbuzz.cli import main
from fizzbuzz.core import fizzbuzz, fizzbuzz_range


def test_plain_number():
    assert fizzbuzz(1) == "1"
    assert fizzbuzz(7) == "7"


def test_fizz():
    assert fizzbuzz(3) == "Fizz"
    assert fizzbuzz(9) == "Fizz"


def test_buzz():
    assert fizzbuzz(5) == "Buzz"
    assert fizzbuzz(20) == "Buzz"


def test_fizzbuzz():
    assert fizzbuzz(15) == "FizzBuzz"
    assert fizzbuzz(90) == "FizzBuzz"


def test_range_inclusive():
    assert fizzbuzz_range(1, 5) == ["1", "2", "Fizz", "4", "Buzz"]


def test_range_empty_when_start_after_stop():
    assert fizzbuzz_range(5, 1) == []


def test_cli_single_arg(capsys):
    assert main(["5"]) == 0
    assert capsys.readouterr().out.splitlines() == ["1", "2", "Fizz", "4", "Buzz"]


def test_cli_two_args(capsys):
    assert main(["13", "15"]) == 0
    assert capsys.readouterr().out.splitlines() == ["13", "14", "FizzBuzz"]


def test_cli_invalid_args_return_2(capsys):
    for argv in ([], ["abc"], ["1", "2", "3"], ["1", "x"]):
        assert main(argv) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.strip() != ""


def test_module_entry_point():
    p = subprocess.run(
        [sys.executable, "-m", "fizzbuzz", "3"], capture_output=True, text=True, timeout=30
    )
    assert p.returncode == 0
    assert p.stdout.splitlines() == ["1", "2", "Fizz"]
