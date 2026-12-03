import pytest

from wordfreq.cli import main
from wordfreq.core import count_words, tokenize, top_n


def test_tokenize_basic():
    assert tokenize("Hello, World! hello") == ["hello", "world", "hello"]


def test_tokenize_apostrophes():
    assert tokenize("Don't stop, 'now'!") == ["don't", "stop", "now"]
    assert tokenize("'' ' a''") == ["a"]


def test_tokenize_digits_and_symbols():
    assert tokenize("a1 b-2 c_3") == ["a1", "b", "2", "c", "3"]


def test_tokenize_empty():
    assert tokenize("") == []
    assert tokenize("  ...  ") == []


def test_count_words():
    assert count_words("a b a C c c") == {"a": 2, "b": 1, "c": 3}


def test_top_n_ordering_and_ties():
    assert top_n("b a c a b d", 3) == [("a", 2), ("b", 2), ("c", 1)]


def test_top_n_edges():
    assert top_n("x y", 10) == [("x", 1), ("y", 1)]
    assert top_n("x y", 0) == []
    with pytest.raises(ValueError):
        top_n("x", -1)


@pytest.fixture
def text_file(tmp_path):
    p = tmp_path / "t.txt"
    p.write_text("the cat the dog the end cat\n", encoding="utf-8")
    return str(p)


def test_cli_output(text_file, capsys):
    assert main([text_file, "2"]) == 0
    assert capsys.readouterr().out == "the: 3\ncat: 2\n"


def test_cli_errors(text_file, tmp_path, capsys):
    for argv in ([], [text_file, "-1"], [text_file, "x"], [text_file, "1", "2"],
                 [str(tmp_path / "missing.txt")]):
        assert main(argv) == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err != ""
