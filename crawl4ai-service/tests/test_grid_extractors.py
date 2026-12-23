"""Grid extractors: HTML of a search-results page in, list of listings out.

The HTML below is hand-built to match the card anatomy documented in each
extractor's docstring (verified against live pages in 2026). It is the
smallest markup that exercises each rule — not a full saved page — so when a
test fails you can read the whole input at a glance.
"""
from search_page_extractors import (
    extract_ebay_grid,
    extract_grailed_grid,
    extract_search_grid,
    extract_stockx_grid,
    extract_vinted_grid,
)

# ── Grailed ─────────────────────────────────────────────────────────────────


def grailed_card(listing_path, title, price, size="xl", img="https://media.grailed.com/a.jpg"):
    # Current markup (verified 2026-12-05): CSS-Module classes are
    # `<hash>_<role>` with no component name, and the price sits OUTSIDE the
    # anchor. This is the shape that broke the old `UserItem_root` selector.
    return f"""
    <div class="Ok0BZq_root GLxJ8a_feedItem">
      <a href="{listing_path}" class="Ok0BZq_link">
        <div class="Ok0BZq_badge"></div>
        <div class="Ok0BZq_listingCoverPhoto"><img alt="Nike {title}" class="BfKz9a_root" src="{img}?"></div>
        <div class="Ok0BZq_details">
          <div class="Ok0BZq_designerAndSize">
            <p class="Vs3Gha_text lQD-lW_smallTitle Ok0BZq_designer">Nike</p>
            <p class="Vs3Gha_text lQD-lW_smallTitle Ok0BZq_size">{size}</p>
          </div>
          <span class="Vs3Gha_text D8gXWa_footnote Ok0BZq_title">{title}</span>
        </div>
      </a>
      <div class="Ok0BZq_priceAndHeart"><div class="_34waEa_root"><span class="zdA3fW_root" data-testid="Current">{price}</span></div></div>
    </div>"""


def legacy_grailed_card(listing_path, title, price, size="xl", img="https://media.grailed.com/a.jpg"):
    # Pre-2026-12 markup: `<Component>_<role>__<hash>` classes. Kept so a
    # rollback on Grailed's side doesn't silently zero us out either.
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


def test_grailed_legacy_markup_still_extracts():
    html = legacy_grailed_card("/listings/9-old?g_aidx=a", "Old Card", "$1,200", size="m")
    [row] = extract_grailed_grid(html)
    assert (row["url"], row["title"], row["price"], row["size"], row["imageUrl"]) == (
        "https://www.grailed.com/listings/9-old", "Old Card", 1200.0, "m", "https://media.grailed.com/a.jpg",
    )


def test_grailed_role_match_ignores_lookalike_classes():
    # `lQD-lW_smallTitle` sits on the designer/size <p>s; it must not be
    # mistaken for the title.
    [row] = extract_grailed_grid(grailed_card("/listings/1-x", "Real Title", "$5"))
    assert row["title"] == "Real Title"


def test_grailed_title_falls_back_to_image_alt():
    html = grailed_card("/listings/1-x", "", "$5")
    [row] = extract_grailed_grid(html)
    assert row["title"] == "Nike"


def test_grailed_cards_are_not_merged():
    # Two adjacent cards: each must get its OWN price, not the first one's.
    html = '<div class="feed">' + grailed_card("/listings/1-a", "A", "$10") + grailed_card("/listings/2-b", "B", "$20") + "</div>"
    rows = extract_grailed_grid(html)
    assert [(r["title"], r["price"]) for r in rows] == [("A", 10.0), ("B", 20.0)]


def test_grailed_respects_limit():
    html = "".join(grailed_card(f"/listings/{i}-x", f"item {i}", "$10") for i in range(10))
    assert len(extract_grailed_grid(html, limit=3)) == 3


def test_grailed_skips_cards_without_a_listing_link():
    html = '<div class="Ok0BZq_root"><span class="Ok0BZq_title">ad tile</span></div>'
    # A bare /listings/ link with no price (nav, "similar" text link) is not a card.
    html += '<nav><a href="/listings/999-nav-link">see more</a></nav>'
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


# ── StockX ──────────────────────────────────────────────────────────────────


def stockx_tile(slug, title, price, img="https://images.stockx.com/images/x.jpg", testid="ProductTile"):
    # "unifiedProductTile" design (verified 2026-12-05): no inner data-testids.
    return f"""
    <div data-component="brand-tile" data-testid="{testid}">
      <div class="unifiedProductTile__root unifiedProductTile__root--imageRatio_square css-0">
        <a class="unifiedProductTile__hitArea unifiedProductTile__hitArea--imageRatio_square" aria-label="{title}" href="/{slug}"></a>
        <img alt="{title}" class="unifiedProductTile__image" src="{img}">
        <div class="unifiedProductTile__title css-0"><p class="chakra-text unifiedProductTile__titleText">{title}</p></div>
        <div class="unifiedProductTile__meta"><p class="unifiedProductTile__metaText">New &amp; Verified</p></div>
        <div class="unifiedProductTile__price">
          <span class="unifiedProductTile__pricePrimary"><span class="unifiedProductTile__priceAmount">{price}</span></span>
          <span class="unifiedProductTile__priceSecondary">$72 incl.</span>
        </div>
      </div>
    </div>"""


def test_stockx_extracts_current_tile():
    [row] = extract_stockx_grid(stockx_tile("air-jordan-1-low", "Jordan 1 Low", "$1,065"))
    assert row == {
        "url": "https://stockx.com/air-jordan-1-low",
        "title": "Jordan 1 Low",
        # Lowest ask (priceAmount), never the fee-inclusive priceSecondary.
        "price": 1065.0,
        "currency": "USD",
        "isSold": False,
        "condition": None,
        "imageUrl": "https://images.stockx.com/images/x.jpg",
        "size": None,
    }


def test_stockx_skips_sponsored_variant_tiles_and_nulls_placeholder_image():
    html = stockx_tile("ad", "Sponsored", "$1", testid="VariantTile")
    html += stockx_tile("real", "Real", "$5", img="https://stockx-assets.imgix.net/media/Product-Placeholder-Default-2021.jpg")
    [row] = extract_stockx_grid(html)
    assert (row["title"], row["imageUrl"]) == ("Real", None)


def test_stockx_legacy_testid_tile_still_extracts():
    html = """
    <div data-testid="ProductTile">
      <a data-testid="productTile-ProductSwitcherLink" href="/old-slug">
        <img src="https://images.stockx.com/images/o.jpg">
        <p data-testid="product-tile-title">Old Tile</p>
        <p data-testid="product-tile-lowest-ask-amount">$319</p>
      </a>
    </div>"""
    [row] = extract_stockx_grid(html)
    assert (row["url"], row["title"], row["price"]) == ("https://stockx.com/old-slug", "Old Tile", 319.0)


# ── Vinted ──────────────────────────────────────────────────────────────────

VINTED_META = "Kids Carhart Coat, brand: Carhartt, condition: Very good, size: 10, 40.00 $, 43.50 $"


def vinted_card(item_id, meta=VINTED_META, price="$40.00", meta_on_anchor=False):
    # Current markup (verified 2026-12-05): the metadata string lives on a
    # child <div title>, in the aria-labelledby span, and in img@alt, NOT on
    # the overlay <a>'s own @title (where it was until 2026-12).
    a_title = f' title="{meta}"' if meta_on_anchor else ""
    inner_title = "" if meta_on_anchor else f' title="{meta}"'
    return f"""
    <div class="NoC3Da_new-item-box__container" data-testid="product-item-id-{item_id}">
      <img alt="{meta}" src="https://images1.vinted.net/{item_id}.webp">
      <a aria-labelledby="lbl{item_id}" class="NoC3Da_new-item-box__overlay"{a_title} href="/items/{item_id}-coat?referrer=catalog">
        <span hidden id="lbl{item_id}">{meta}</span>
        <div aria-hidden="true"{inner_title}><div></div></div>
      </a>
      <p data-testid="product-item-id-{item_id}--price-text">{price}</p>
    </div>"""


def test_vinted_extracts_current_markup():
    [row] = extract_vinted_grid(vinted_card(11))
    assert row == {
        "url": "https://www.vinted.com/items/11-coat",
        "title": "Kids Carhart Coat",
        "price": 40.0,
        "currency": "USD",
        "isSold": False,
        "condition": "Very good",
        "imageUrl": "https://images1.vinted.net/11.webp",
        "size": "10",
    }


def test_vinted_legacy_anchor_title_still_extracts():
    [row] = extract_vinted_grid(vinted_card(12, meta_on_anchor=True))
    assert (row["title"], row["size"], row["condition"]) == ("Kids Carhart Coat", "10", "Very good")



# ── Depop ───────────────────────────────────────────────────────────────────


def depop_card(slug, price, original=None, brand="Gildan", size="XXL", img="https://media-photos.depop.com/p/P0.jpg"):
    # Current markup (verified 2026-12-22): data-product-card* attributes, CSS-Module
    # classes `_<role>_<hash>`. A sale card adds an originalPrice span with a hidden label.
    orig = (f'<span class="_priceValue_1iy2l_97 _originalPrice_1iy2l_102">'
            f'<span class="_visuallyHidden_1iy2l_114">Full price </span>{original}</span>') if original else ""
    return f"""
    <li><div class="_wrapper_1iy2l_6" data-product-card="true">
      <a class="BewhRW_unstyledLink" href="/products/{slug}/">
        <div class="_media_1iy2l_25"><img alt="" src="{img}"></div>
        <div class="_body_1iy2l_60" data-product-card-body="true">
          <div class="_details_1iy2l_66" data-product-card-details="true">
            <div class="_detailRow_1iy2l_71"><p class="_truncate_1iy2l_77">{brand}</p></div>
            <p class="_truncate_1iy2l_77">{size}</p>
          </div>
          <div class="_prices_1iy2l_85" data-product-card-price="true"><div class="_priceRow_1iy2l_90">
            <span class="_body-sm-bold_r8lx6_13 _priceValue_1iy2l_97">{price}</span>{orig}
          </div></div>
        </div>
      </a>
    </div></li>"""


def legacy_depop_card(slug, price):
    # 2026-08 markup: `styles-module__<hash>__<role>` classes, aria-description prices.
    return f"""
    <div class="styles-module__x1__productCardRoot">
      <a href="/products/{slug}/"><img class="styles-module__x1___mainImage" src="https://media-photos.depop.com/p/L.jpg"></a>
      <p class="styles-module__x1__brandName">Nike</p>
      <p class="styles-module__x1__sizeAttributeText">M</p>
      <p aria-description="Full price">$40.00</p>
      <p aria-description="Discounted price">{price}</p>
    </div>"""


def test_depop_extracts_current_markup():
    [row] = extract_search_grid("depop", depop_card("vintage_x-vintage-peter-frampton-band-tee-2ac2", "$11.19"))
    assert row == {
        "url": "https://www.depop.com/products/vintage_x-vintage-peter-frampton-band-tee-2ac2/",
        "title": "Gildan vintage peter frampton band tee",
        "price": 11.19,
        "currency": "USD",
        "isSold": False,
        "condition": None,
        "imageUrl": "https://media-photos.depop.com/p/P0.jpg",
        "size": "XXL",
    }


def test_depop_sale_card_takes_current_not_original_price():
    [row] = extract_search_grid("depop", depop_card("s-run-dmc-tee-3144", "$14.09", original="$16.45"))
    assert row["price"] == 14.09


def test_depop_legacy_markup_still_extracts():
    [row] = extract_search_grid("depop", legacy_depop_card("s-nike-hoodie-ab12", "$30.00"))
    assert (row["price"], row["size"], row["title"]) == (30.0, "M", "nike hoodie")
