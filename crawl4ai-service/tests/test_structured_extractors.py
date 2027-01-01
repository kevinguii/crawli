"""Tier 1 (structured) extractors: listing-page HTML in, listing dict (or None) out.

Hand-built minimal pages matching the markup each extractor's docstring
documents, so a failure shows the whole input at a glance. Real saved pages
are replayed in test_tier1_replay.py; eBay, ThredUp, Vestiaire, Vinted and
Mercari have no usable saved page, so this file is their only Tier 1 coverage.
"""
import json

import pytest

from structured_extractors import (
    extract_mercari,
    extract_poshmark,
    extract_stockx,
    extract_structured,
    extract_vinted,
)

# ── StockX ──────────────────────────────────────────────────────────────────


def stockx_page(ask="$189", og_image="https://images.stockx.com/x.jpg", title="Jordan 1 Retro High OG"):
    meta = f'<meta property="og:image" content="{og_image}">' if og_image else ""
    box = f'<div><span>Buy Now</span><h2 data-testid="trade-box-buy-amount">{ask}</h2></div>' if ask else ""
    return f"<html><head>{meta}</head><body><h1>{title}</h1>{box}</body></html>"


def test_stockx_listing_with_ask():
    row = extract_stockx(stockx_page())
    assert (row["title"], row["price"], row["imageUrl"]) == (
        "Jordan 1 Retro High OG", "$189", "https://images.stockx.com/x.jpg")


def test_stockx_no_ask_listing_is_still_a_listing_with_null_price():
    # A real product page with no live Ask: title + product image, no price.
    row = extract_stockx(stockx_page(ask=None))
    assert row is not None and row["title"] == "Jordan 1 Retro High OG" and row["price"] is None


def test_stockx_bot_check_page_is_not_a_listing():
    # Cloudflare challenge (shape of eval fixture blocked_stockx): an <h1> with the
    # domain, no Ask, no og:image. Must return None, not a listing titled "stockx.com".
    html = ("<html><head><title>Just a moment...</title></head><body><h1>stockx.com</h1>"
            "<p>Performing security verification</p></body></html>")
    assert extract_stockx(html) is None


# ── Mercari ─────────────────────────────────────────────────────────────────


def mercari_page(item: dict) -> str:
    data = {"props": {"pageProps": {"serverState": {"ItemDetail:m1": item}}}}
    return f'<html><body><script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script></body></html>'


def test_mercari_price_is_the_all_in_price_the_page_shows():
    # Live item m68803876514 (2026-12-22): page and search card show $53.57 = allInPrice;
    # price (5144) is the seller's amount before the buyer-protection fee.
    row = extract_mercari(mercari_page({"name": "Coach bag", "price": 5144, "allInPrice": 5357, "status": "on_sale"}))
    assert (row["price"], row["isSold"]) == (53.57, False)


def test_mercari_falls_back_to_price_without_all_in_price():
    row = extract_mercari(mercari_page({"name": "Coach bag", "price": 11000, "status": "sold_out"}))
    assert (row["price"], row["isSold"]) == (110.0, True)


# ── JSON-LD platforms ───────────────────────────────────────────────────────

JSONLD_PLATFORMS = ["depop", "grailed", "poshmark", "ebay", "thredup", "vestiaire"]


def jsonld_page(*nodes, body="") -> str:
    scripts = "".join(f'<script type="application/ld+json">{json.dumps(n)}</script>' for n in nodes)
    return f"<html><head>{scripts}</head><body>{body}</body></html>"


def product(price="129.99", availability="InStock", **extra) -> dict:
    offer = {"@type": "Offer", "priceCurrency": "USD", "availability": f"https://schema.org/{availability}",
             "itemCondition": "https://schema.org/UsedCondition"}
    if price is not None:
        offer["price"] = price
    return {"@type": "Product", "name": "Leather bag", "image": ["https://img/1.jpg"], "offers": offer, **extra}


@pytest.mark.parametrize("platform", JSONLD_PLATFORMS)
def test_jsonld_listing(platform):
    # The body shows a different price: only the JSON-LD one may be returned.
    html = jsonld_page({"@type": "BreadcrumbList"}, product(), body="<p>Similar items: $12.00</p>")
    assert extract_structured(platform, html) == {
        "title": "Leather bag", "price": "129.99", "currency": "USD", "isSold": False,
        "condition": "Used", "imageUrl": "https://img/1.jpg", "size": None, "color": None,
    }


@pytest.mark.parametrize("platform", JSONLD_PLATFORMS)
def test_jsonld_sold_listing_without_price_is_still_sold(platform):
    row = extract_structured(platform, jsonld_page(product(price=None, availability="OutOfStock")))
    assert (row["price"], row["isSold"]) == (None, True)


@pytest.mark.parametrize("platform", JSONLD_PLATFORMS)
def test_jsonld_without_price_or_sold_signal_falls_through_to_llm(platform):
    assert extract_structured(platform, jsonld_page(product(price=None))) is None


def test_jsonld_skips_a_broken_block_and_reads_graph():
    html = ('<script type="application/ld+json">{"@type": "Product", oops</script>'
            + jsonld_page({"@graph": [{"@type": "WebPage"}, product()]}))
    assert extract_structured("ebay", html)["price"] == "129.99"


def test_vestiaire_image_object():
    html = jsonld_page(product(image=[{"@type": "ImageObject", "contentUrl": "https://img/v.jpg"}]))
    assert extract_structured("vestiaire", html)["imageUrl"] == "https://img/v.jpg"


def test_depop_ignores_brand_new_in_free_text():
    html = jsonld_page(product(), body='<div data-testid="productPrimaryAttributes"><p>Size M</p>'
                                       "<p>Good condition</p></div><p>Brand new</p>")
    assert extract_structured("depop", html)["condition"] == "Used"


# ── Poshmark without JSON-LD (legacy parser) ────────────────────────────────


def legacy_poshmark_page(body="") -> str:
    return ('<html><head><meta property="og:title" content="Wool coat"><meta property="og:type" content="product">'
            # The sold-banner CSS rule is on every page, sold or not.
            '<style>.listing__status-banner__title--sold{color:red}</style></head>'
            f'<body><p class="h1"><span>$68</span><span>$180</span></p>{body}</body></html>')


def test_poshmark_legacy_takes_listing_price_not_original_price():
    row = extract_poshmark(legacy_poshmark_page())
    assert (row["title"], row["price"], row["isSold"]) == ("Wool coat", "68", False)


def test_poshmark_legacy_sold_banner():
    row = extract_poshmark(legacy_poshmark_page('<div class="listing__status-banner__title--sold">Sold</div>'))
    assert (row["price"], row["isSold"]) == ("68", True)


# ── Vinted ──────────────────────────────────────────────────────────────────


def test_vinted_takes_item_price_not_shipping_or_fee():
    # camelCase currencyCode = shipping option; later currency_code prices = fee, total.
    chunks = (r'\"price\":{\"amount\":\"40\",\"currencyCode\":\"CZK\"}'
              r'\"price\":{\"amount\":\"32.25\",\"currency_code\":\"EUR\"}'
              r'\"price\":{\"amount\":\"2.31\",\"currency_code\":\"EUR\"}')
    row = extract_vinted('<html><head><meta property="og:title" content="Levi\'s 501 | Vinted">'
                         '<meta property="og:image" content="https://img/v.jpg"></head>'
                         f'<body><script>self.__next_f.push([1,"{chunks}"])</script></body></html>')
    assert (row["title"], row["price"], row["currency"], row["imageUrl"]) == (
        "Levi's 501", "32.25", "EUR", "https://img/v.jpg")
