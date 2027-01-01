"""Tier 1 replay: saved real listing pages through the production Tier 1 path.

Tier 1 runs first in /scrape and /refresh-price, so a wrong price here is
returned as-is and the LLM never sees the page. The pages and labels are the
eval golden set (evals/golden.jsonl). No LLM and no tolerance: same HTML in,
same answer out, so every case must match on a single run.

Limits:
  - Mercari is not replayed: capture.py stripped the __NEXT_DATA__ its
    extractor reads. Vinted, ThredUp, eBay and Vestiaire have only block pages
    saved. Those five use hand-built pages in test_structured_extractors.py.
  - Saved pages can't notice a site changing its layout.
  - Only the golden set is used. The held-out set is never gated (evals/README.md).
"""
import sys
from pathlib import Path

import pytest

import main
from structured_extractors import PLATFORM_EXTRACTORS

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "evals"))
from golden import load_cases  # noqa: E402
from graders import grade_field  # noqa: E402

CASES = load_cases()
BLOCKED = [c for c in CASES if "blocked_page" in c.tags]
REPLAY = [c for c in CASES if c not in BLOCKED and c.platform != "mercari"]

# The mutation removed only the visible price. The JSON-LD still has the right
# one, so Tier 1 answers 5.95 where the label (written for the LLM) says null.
PRICE_ONLY_IN_JSONLD = {"depop_skynyrd_tee__no_price": 5.95}


def tier1(case) -> main.ScrapedListing | None:
    """What /scrape does with a render: structured extract, then coerce."""
    raw = main._try_structured_extract(case.platform, case.html())
    return None if raw is None else main.coerce_listing(case.source_url, raw)


def check(name, expected, got):
    ok, detail = grade_field(name, expected, got)
    assert ok, f"{name}: {detail}"


def test_replay_covers_the_platforms_we_think_it_does():
    # Otherwise a dropped fixture would quietly shrink the suite.
    assert {c.platform for c in REPLAY} == {"depop", "grailed", "poshmark", "stockx"}
    assert len(REPLAY) >= 31


@pytest.mark.parametrize("case", REPLAY, ids=lambda c: c.id)
def test_tier1_matches_labels(case):
    row = tier1(case)
    assert row is not None, "Tier 1 missed: production would fall through to the LLM"

    expected = case.graded_fields
    check("price", PRICE_ONLY_IN_JSONLD.get(case.id, expected["price"]), row.price)
    check("isSold", expected["isSold"], row.isSold)
    check("currency", expected.get("currency", "USD"), row.currency)
    check("title", expected["title"], row.title)
    assert row.imageUrl and row.imageUrl.startswith("https://")
    # Grailed is the only one of the four whose Tier 1 source carries a size.
    if case.platform == "grailed":
        check("size", expected["size"], row.size)


def coarse(condition: str) -> str:
    """Tier 1 only knows New/Used (Schema.org), labels have the site's wording."""
    return "New" if condition.lower().startswith(("new", "brand new")) else "Used"


@pytest.mark.parametrize("case", [
    pytest.param(c, id=c.id, marks=[pytest.mark.xfail(
        strict=True, reason="known bug: Depop's JSON-LD says UsedCondition on a 'Brand new' listing",
    )] if c.id == "depop_dunk_pink" else [])
    for c in REPLAY if c.expected.condition is not None
])
def test_tier1_condition_agrees_with_label(case):
    assert tier1(case).condition == coarse(case.expected.condition)


@pytest.mark.xfail(strict=True, reason="known bug: StockX's '--' (no colorway) placeholder is returned as a color")
def test_stockx_placeholder_color_is_dropped():
    case = next(c for c in REPLAY if c.id == "stockx_de_chicago_low")
    assert tier1(case).color is None


@pytest.mark.parametrize("platform", sorted(PLATFORM_EXTRACTORS))
@pytest.mark.parametrize("case", BLOCKED, ids=lambda c: c.id)
def test_block_page_is_never_a_listing(case, platform):
    # Every block page through every extractor: the same vendors (Cloudflare,
    # Akamai...) guard several of these sites.
    assert main._try_structured_extract(platform, case.html()) is None
