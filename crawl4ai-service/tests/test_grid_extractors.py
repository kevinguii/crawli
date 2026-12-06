"""Grid extractors: HTML of a search-results page in, list of listings out.

The HTML below is hand-built to match the card anatomy documented in each
extractor's docstring (verified against live pages in 2026). It is the
smallest markup that exercises each rule — not a full saved page — so when a
test fails you can read the whole input at a glance.
"""
from search_page_extractors import extract_ebay_grid, extract_grailed_grid, extract_search_grid

# ── Grailed ─────────────────────────────────────────────────────────────────


def grailed_card(listing_path, title, price, size="xl", img="https://media.grailed.com/a.jpg"):
    # Class names carry hash suffixes in production (CSS Modules), which is
    # why the extractor matches on prefixes like `UserItem_root`.
    return f"""
    <div class="UserItem_root__x9f2a">
      <a href="{listing_path}"><img class="CoverPhoto_photo__k2" src="{img}"></a>
      <p class="UserItem_designer__a1">Nike</p>
      <p class="UserItem_size__b2">{size}</p>
      <span class="UserItem_title__c3">{title}</span>
      <span class="Money_root__d4" data-testid="Current">{price}</span>
    </div>"""


def test_grailed_extracts_all_fields():
    html = grailed_card("/listings/12345-nike-af1?g_aidx=abc&g_aqid=xyz", "Air Force 1 &amp; Box", "$120")

    [row] = extract_grailed_grid(html)

    assert row == {
        # Algolia tracking params stripped → stable URL for dedupe/caching.
        "url": "https://www.grailed.com/listings/12345-nike-af1",
        "title": "Air Force 1 & Box",
        "price": 120.0,
        "currency": "USD",
        "isSold": False,
        "condition": None,
        "imageUrl": "https://media.grailed.com/a.jpg",
        "size": "xl",
    }


def test_grailed_respects_limit():
    html = "".join(grailed_card(f"/listings/{i}-x", f"item {i}", "$10") for i in range(10))
    assert len(extract_grailed_grid(html, limit=3)) == 3


def test_grailed_skips_cards_without_a_listing_link():
    html = '<div class="UserItem_root__x"><span class="UserItem_title__y">ad tile</span></div>'
    html += grailed_card("/listings/1-real", "real item", "$5")
    rows = extract_grailed_grid(html)
    assert [r["title"] for r in rows] == ["real item"]


def test_grailed_unrendered_page_returns_empty():
    # The page is client-side rendered; if crawl4ai grabbed it too early
    # there are no cards. Must return [], not crash.
    assert extract_grailed_grid("<html><body><div id='root'></div></body></html>") == []
    assert extract_grailed_grid("") == []


# ── eBay ────────────────────────────────────────────────────────────────────


def ebay_card(item_id, title, price, subtitle=None, img="https://i.ebayimg.com/images/a.jpg", tracking="itmmeta=AAA"):
    sub = f'<div class="s-card__subtitle">{subtitle}</div>' if subtitle else ""
    return f"""
    <div class="su-card-container">
      <a class="s-card__link" href="https://www.ebay.com/itm/{item_id}?{tracking}">
        <img class="s-card__image" src="{img}">
      </a>
      <div class="s-card__title">
        <span class="su-styled-text">{title}</span>
        <span class="clipped">Opens in a new window or tab</span>
      </div>
      {sub}
      <span class="s-card__price">{price}</span>
    </div>"""


def test_ebay_extracts_fields_and_excludes_hidden_a11y_text():
    html = ebay_card("987654321", "Carhartt Detroit Jacket", "$80.00", subtitle="Pre-Owned ·Size XL ·Carhartt")

    [row] = extract_ebay_grid(html)

    assert row["url"] == "https://www.ebay.com/itm/987654321"  # tracking payload dropped
    # The .clipped span must not be glued onto the title — that once broke
    # relevance filtering downstream.
    assert row["title"] == "Carhartt Detroit Jacket"
    assert (row["price"], row["currency"]) == (80.0, "USD")
    assert (row["condition"], row["size"]) == ("Pre-Owned", "XL")


def test_ebay_skips_shop_on_ebay_promo_tiles():
    html = (
        ebay_card("123456", "Shop on eBay", "$20.00", img="https://ir.ebaystatic.com/promo.png")
        + ebay_card("111", "Real listing", "$50.00")
    )
    rows = extract_ebay_grid(html)
    assert [r["title"] for r in rows] == ["Real listing"]


def test_ebay_dedupes_same_item_with_different_tracking_params():
    html = ebay_card("555", "Same thing", "$10.00", tracking="itmmeta=AAA") + ebay_card(
        "555", "Same thing", "$10.00", tracking="itmmeta=BBB"
    )
    assert len(extract_ebay_grid(html)) == 1


def test_ebay_card_without_subtitle_has_no_condition_or_size():
    [row] = extract_ebay_grid(ebay_card("222", "Plain card", "$15.00"))
    assert row["condition"] is None
    assert row["size"] is None


# ── Dispatch ────────────────────────────────────────────────────────────────


def test_dispatch_routes_to_platform_extractor():
    html = ebay_card("333", "Via dispatch", "$9.99")
    assert extract_search_grid("ebay", html) == extract_ebay_grid(html)
