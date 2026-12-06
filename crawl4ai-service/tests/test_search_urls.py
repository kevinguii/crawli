"""Search-URL builders and the platform dispatch table.

These are pure functions: string in, string out. No network, no browser.
"""
import re
from pathlib import Path

import pytest

from search_page_extractors import (
    SEARCH_PAGE_PLATFORMS,
    ebay_search_url,
    extract_search_grid,
    grailed_search_url,
    search_url_for,
)


def test_grailed_url_encodes_query():
    assert grailed_search_url("nike air force 1") == "https://www.grailed.com/shop?query=nike%20air%20force%201"


def test_ebay_url_strips_whitespace_and_encodes():
    assert ebay_search_url("  carhartt jacket ") == "https://www.ebay.com/sch/i.html?_nkw=carhartt%20jacket"


def test_special_characters_are_encoded():
    # "&" must not leak through raw, or it would start a new query parameter.
    url = ebay_search_url("dolce & gabbana")
    assert "&" not in url.split("?", 1)[1]
    assert "%26" in url


@pytest.mark.parametrize("platform", sorted(SEARCH_PAGE_PLATFORMS))
def test_every_platform_has_an_https_search_url(platform):
    url = search_url_for(platform, "levis 501")
    assert url is not None, f"{platform} is in SEARCH_PAGE_PLATFORMS but has no URL builder"
    assert url.startswith("https://")
    assert "levis" in url


def test_unknown_platform_returns_none_and_empty_grid():
    assert search_url_for("myspace", "anything") is None
    assert extract_search_grid("myspace", "<html></html>") == []


def test_typescript_native_platforms_are_all_supported_by_the_sidecar():
    """NATIVE_PLATFORMS (lib/types.ts) and SEARCH_PAGE_PLATFORMS (this module)
    are hand-maintained duplicates — CLAUDE.md calls this out as a gotcha.
    If the Next.js app routes a platform to the sidecar that the sidecar
    doesn't know, every search on it silently returns nothing.

    The Python set may be larger (realreal is supported here but disabled in
    TS), so the check is "TS is a subset of Python", not equality.
    """
    types_ts = Path(__file__).resolve().parents[2] / "lib" / "types.ts"
    if not types_ts.exists():
        pytest.skip("lib/types.ts not present (sidecar checked out on its own)")

    src = types_ts.read_text()
    m = re.search(r"NATIVE_PLATFORMS\s*=\s*new Set<string>\(\[(.*?)\]\)", src, re.DOTALL)
    assert m, "couldn't find NATIVE_PLATFORMS in lib/types.ts — did its shape change?"
    body = re.sub(r"/\*.*?\*/|//[^\n]*", "", m.group(1), flags=re.DOTALL)  # drop comments
    ts_platforms = set(re.findall(r"'([a-z]+)'", body))

    assert ts_platforms, "parsed an empty NATIVE_PLATFORMS set"
    missing = ts_platforms - SEARCH_PAGE_PLATFORMS
    assert not missing, f"TS routes these to the sidecar but Python doesn't support them: {missing}"
