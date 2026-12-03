import pytest

from romannum.core import from_roman, to_roman


def test_to_roman_simple():
    assert to_roman(1) == "I"
    assert to_roman(3) == "III"
    assert to_roman(5) == "V"
    assert to_roman(10) == "X"


def test_to_roman_subtractive():
    assert to_roman(4) == "IV"
    assert to_roman(9) == "IX"
    assert to_roman(40) == "XL"
    assert to_roman(90) == "XC"
    assert to_roman(400) == "CD"
    assert to_roman(900) == "CM"


def test_to_roman_large():
    assert to_roman(1994) == "MCMXCIV"
    assert to_roman(2024) == "MMXXIV"
    assert to_roman(3999) == "MMMCMXCIX"


def test_to_roman_out_of_range():
    for n in [0, -1, 4000]:
        with pytest.raises(ValueError):
            to_roman(n)


def test_to_roman_bad_type():
    for n in [1.0, "5", None, True]:
        with pytest.raises(TypeError):
            to_roman(n)


def test_from_roman_valid():
    assert from_roman("I") == 1
    assert from_roman("XIV") == 14
    assert from_roman("MCMXCIV") == 1994
    assert from_roman("MMMCMXCIX") == 3999


def test_roundtrip_all():
    for n in range(1, 4000):
        assert from_roman(to_roman(n)) == n


def test_from_roman_invalid():
    for s in ["", "IIII", "IC", "VX", "ABC", "iv", "MMMM", "IXI"]:
        with pytest.raises(ValueError):
            from_roman(s)


def test_from_roman_rejects_noncanonical_subtractive():
    for s in ["VIV", "XXXX", "LL", "DD", "IL", "XM"]:
        with pytest.raises(ValueError):
            from_roman(s)
