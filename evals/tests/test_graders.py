import pytest

from graders import grade_field, norm_size, text_similarity


@pytest.mark.parametrize("got, ok", [
    (189, True),
    (189.0, True),
    (189.004, True),     # float noise below a cent
    (189.01, False),     # one cent off is wrong
    (204, False),        # the fee-inclusive decoy
    ("189", False),      # a string is not a price
])
def test_price_is_exact_never_fuzzy(got, ok):
    assert grade_field("price", 189, got)[0] is ok


def test_null_expected_accepts_only_null_or_empty():
    assert grade_field("price", None, None)[0]
    assert grade_field("title", None, "")[0]
    assert not grade_field("price", None, 5.95)[0]
    assert not grade_field("title", None, "Just a moment...")[0]


def test_currency_and_sold_are_exact():
    assert grade_field("currency", "USD", "usd")[0]
    assert not grade_field("currency", "USD", "EUR")[0]
    assert grade_field("isSold", True, True)[0]
    assert not grade_field("isSold", False, None)[0]  # missing is not False


@pytest.mark.parametrize("got, ok", [
    ("M", True),
    ("US M", True),
    ("Men's US M / EU 48-50 / 2", True),
    ("Size M", True),
    ("L", False),
    ("42", False),       # size copied from the title, not the size field
])
def test_size_normalized_against_allowed_spellings(got, ok):
    assert grade_field("size", ["M", "US M", "US M / EU 48-50 / 2"], got)[0] is ok


def test_norm_size():
    assert norm_size("Women's US 6.5") == norm_size("6.5")
    assert norm_size("ONE SIZE") == norm_size("one")  # "size" is noise; "one" remains


def test_title_fuzzy_accepts_rephrasing_but_not_another_item():
    expected = "Rick Owens DRKSHDW Cotton Fleece Zip Front Zip Sweatshirt"
    assert text_similarity(expected, "Rick Owens Rick Owens DRKSHDW Cotton Fleece Zip Front Zip Sweatshirt") >= 0.8
    assert text_similarity(expected, "rick owens drkshdw cotton fleece zip-front zip sweatshirt") >= 0.8
    assert text_similarity(expected, "Rick Owens Geobasket Sneakers") < 0.8


def test_title_any_of_and_accents():
    options = ["Jordan 1 haute rétro originale Chicago Lost and Found", "Jordan 1 Retro High OG Chicago Lost and Found"]
    assert grade_field("title", options, "Jordan 1 haute retro originale Chicago Lost and Found")[0]
    assert grade_field("title", options, "Air Jordan 1 Retro High OG Chicago Lost and Found")[0]
