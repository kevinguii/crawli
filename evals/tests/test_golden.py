"""Lint the golden and held-out sets: structure, and that labels and tags are true of the input.

A label the model can't see in its input, or a tag the page doesn't have,
makes the eval measure the dataset instead of the model.
"""
import re

import pytest

import listing_extraction as le
from extractors import get_crawler_options
from golden import EVALS_DIR, HOLDOUT_PATH, load_cases
from graders import grade_field

CASES = load_cases()
HOLDOUT = load_cases(HOLDOUT_PATH)
ALL = CASES + HOLDOUT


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


def test_holdout_shape():
    assert 10 <= len(HOLDOUT) <= 30
    assert not any(c.must_pass for c in HOLDOUT), "the held-out set is never gated"
    assert not {c.id for c in HOLDOUT} & {c.id for c in CASES}
    assert not {c.source_url for c in HOLDOUT} & {c.source_url for c in CASES}, "same page in both sets"
    for c in HOLDOUT:
        assert (EVALS_DIR / c.fixture).exists() and c.fixture.startswith("fixtures/holdout/"), c.id


@pytest.mark.parametrize("case", [c for c in ALL if c.expected.price is not None], ids=lambda c: c.id)
def test_expected_price_is_in_model_input(case):
    # long_page cases included: the window now starts at the listing's title,
    # so the price must be inside it (before that fix it fell past the cut).
    page = model_input(case)
    assert price_pattern(case.expected.price).search(page.text), \
        f"label {case.expected.price} not visible in what the model reads"


@pytest.mark.parametrize("case", [c for c in ALL if c.expected.price is not None], ids=lambda c: c.id)
def test_expected_price_passes_check_price(case):
    # check_price must never drop a correct price: that would cost accuracy
    # on every page where the model was right.
    listing, verdict = le.check_price({"price": case.expected.price}, model_input(case))
    assert verdict == "grounded" and listing["price"] == case.expected.price


FIELD_PLATFORMS = {"grailed", "depop", "poshmark", "mercari"}
# Pages where a field is truly absent, or (posh_sold_coach_roll) laid out differently.
NO_FIELD = {
    ("posh_sold_coach_roll", "size"), ("posh_sold_coach_roll", "condition"),
}


@pytest.mark.parametrize("case", [c for c in ALL if c.platform in FIELD_PLATFORMS], ids=lambda c: c.id)
def test_page_fields_match_labels(case):
    # check_fields overrides the model, so a misread field would break right
    # answers. Every labeled size/condition must be found and must match.
    fields = model_input(case).page_fields
    for name in ("size", "condition"):
        expected = case.graded_fields.get(name)
        if expected is None or (case.id, name) in NO_FIELD:
            continue
        ok, detail = grade_field(name, expected, fields.get(name))
        assert ok, f"{name}: {detail}"


@pytest.mark.parametrize("case", ALL, ids=lambda c: c.id)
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


@pytest.mark.parametrize("case", ALL, ids=lambda c: c.id)
def test_no_seller_usernames_in_product_links(case):
    # Checked on the raw fixture, not through capture.minimize: asking the
    # redactor whether it missed anything is how this leak got through once.
    if case.platform == "depop":
        slugs = re.findall(r"(?:/products/|%2Fproducts%2F)([A-Za-z0-9_.-]+)", case.html())
        assert slugs and all(re.fullmatch(r"seller_redacted-[A-Za-z0-9_.]+", s) for s in slugs)
