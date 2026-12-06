"""Small parsing helpers: prices, titles from URL slugs, title-casing.

Each test pins a real case documented in the source (or a bug that already
happened once), so a regression shows up here instead of in users' results.
"""
import pytest

from search_page_extractors import (
    _depop_title_from_slug,
    _ebay_parse_price,
    _grailed_parse_price,
    _vestiaire_title_case,
)

# ── Grailed price ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("$20", 20.0),
        ("$1,250", 1250.0),
        ("$49.99", 49.99),
        ("", None),
        ("Sold out", None),
        (None, None),  # missing element → get_text never ran
    ],
)
def test_grailed_parse_price(text, expected):
    assert _grailed_parse_price(text) == expected


# ── eBay price + currency ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("$80.00", (80.0, "USD")),
        ("$1,299.99", (1299.99, "USD")),
        ("£45.00", (45.0, "GBP")),
        ("C $30.00", (30.0, "CAD")),
        ("AU $55.00", (55.0, "AUD")),
        # Multi-variant listings show a range; we take the low end.
        ("$20.00 to $40.00", (20.0, "USD")),
        ("no price here", (None, "USD")),
        (None, (None, "USD")),
    ],
)
def test_ebay_parse_price(text, expected):
    assert _ebay_parse_price(text) == expected


# strict=True: if someone fixes the bug, this "unexpectedly passes" and CI
# fails until the xfail marker is removed — so the known-bug list stays honest.
@pytest.mark.xfail(strict=True, reason="known bug: European comma-decimal '€12,50' parses as 1250.0 (100x)")
def test_ebay_parse_price_comma_decimal():
    assert _ebay_parse_price("€12,50") == (12.5, "EUR")


# ── Depop titles synthesised from the product slug ──────────────────────────


@pytest.mark.parametrize(
    ("href", "expected"),
    [
        # Both examples come straight from the function's docstring.
        ("/products/dpantsu-fear-of-god-essentials-black-2963/", "fear of god essentials black"),
        ("/products/zaydh_156-fear-of-god-essentials-black-a5e3/", "fear of god essentials black"),
        ("https://www.depop.com/products/seller-vintage-nike-tee-ab12", "vintage nike tee"),
        ("/search/?q=nike", None),  # not a product URL
        (None, None),
    ],
)
def test_depop_title_from_slug(href, expected):
    assert _depop_title_from_slug(href) == expected


# ── Vestiaire title-casing (the "Levi'S" bug) ───────────────────────────────


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("LEVI'S", "Levi's"),  # str.title() alone gives "Levi'S"
        ("LEVI’S 501", "Levi’s 501"),  # curly apostrophe too
        ("DOLCE & GABBANA", "Dolce & Gabbana"),
        # Must NOT be "broken" by the fix: title() already gets these right.
        ("O'NEILL", "O'Neill"),
        ("L'OCCITANE", "L'Occitane"),
    ],
)
def test_vestiaire_title_case(raw, expected):
    assert _vestiaire_title_case(raw) == expected
