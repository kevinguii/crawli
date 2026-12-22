"""Lint the golden set: structure, and that labels and tags are true of the input.

A label the model can't see in its input, or a tag the page doesn't have,
makes the eval measure the dataset instead of the model.
"""
import re

import pytest

import listing_extraction as le
from extractors import get_crawler_options
from golden import EVALS_DIR, load_cases

CASES = load_cases()


def model_input(case) -> le.CleanedPage:
    return le.clean(case.html(), case.platform)


def price_pattern(price: float) -> re.Pattern:
    """Matches 1280 as '1,280' / '1280' / '1 280' / '1280.00', with no digit on either side."""
    whole, cents = f"{price:.2f}".split(".")
    groups = re.sub(r"\B(?=(\d{3})+$)", "[,.\u202f\u00a0 ]?", whole)
    tail = rf"[.,]{cents}" if cents != "00" else r"(?:[.,]00)?"
    return re.compile(rf"(?<![\d.,]){groups}{tail}(?![\d])")


def test_set_shape():
    assert 25 <= len(CASES) <= 40
    assert sum(c.must_pass for c in CASES) == 5
    for c in CASES:
        assert (EVALS_DIR / c.fixture).exists(), c.id


@pytest.mark.parametrize("case", [c for c in CASES if c.expected.price is not None], ids=lambda c: c.id)
def test_expected_price_is_in_model_input(case):
    page = model_input(case)
    in_input = bool(price_pattern(case.expected.price).search(page.text))
    if "long_page" in case.tags:
        assert not in_input, "long_page case: price should sit past the truncation point"
    else:
        assert in_input, f"label {case.expected.price} not visible in what the model reads"


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.id)
def test_tags_are_true_of_the_input(case):
    page = model_input(case)
    html = case.html()
    assert ("long_page" in case.tags) == page.truncated
    if "no_target_selector" in case.tags:
        assert not get_crawler_options(case.platform).get("target_elements") and page.scope == "body"
    if "malformed_html" in case.tags:
        assert "</html>" not in html
    if "blocked_page" in case.tags:
        assert case.expected.title is None and case.expected.price is None
    if "sold" in case.tags:
        assert case.expected.isSold is True
    if "missing_field" in case.tags:
        assert None in case.graded_fields.values()
    if case.source == "mutated":
        assert "__" in case.id, "mutated cases are named <base>__<mutation>"


def test_price_pattern():
    assert price_pattern(1280).search("$1,280")
    assert price_pattern(189).search("189 $US")
    assert price_pattern(409.68).search("$409.68")
    assert not price_pattern(65).search("$650")
    assert not price_pattern(65).search("$16.65")
