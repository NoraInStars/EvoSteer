from slugify import is_slug, slugify, unique_slug


def test_basic():
    assert slugify("Hello, World!") == "hello-world"


def test_collapses_runs_and_trims():
    assert slugify("  --Hello   __ World--  ") == "hello-world"


def test_accents_are_stripped():
    assert slugify("Café Crème Brûlée") == "cafe-creme-brulee"


def test_non_ascii_dropped():
    assert slugify("日本 Tokyo") == "tokyo"


def test_digits_kept():
    assert slugify("Top 10 tips, 2024") == "top-10-tips-2024"


def test_custom_separator():
    assert slugify("Hello World again", separator="_") == "hello_world_again"


def test_empty_result():
    assert slugify("!!! ???") == ""
    assert slugify("") == ""


def test_max_length_cuts_and_trims_separator():
    assert slugify("hello world", max_length=5) == "hello"
    assert slugify("hello world", max_length=6) == "hello"
    assert slugify("hello world", max_length=8) == "hello-wo"


def test_is_slug_true():
    assert is_slug("hello")
    assert is_slug("hello-world-2")


def test_is_slug_false():
    for bad in ["", "Hello", "-a", "a-", "a--b", "a b", "a_b", "café"]:
        assert not is_slug(bad), bad


def test_unique_slug_free():
    assert unique_slug("Hello World", ["other"]) == "hello-world"


def test_unique_slug_collisions_and_empty():
    taken = {"hello-world", "hello-world-2"}
    assert unique_slug("Hello World", taken) == "hello-world-3"
    assert unique_slug("???", []) == "untitled"
    assert unique_slug("???", iter(["untitled"])) == "untitled-2"
