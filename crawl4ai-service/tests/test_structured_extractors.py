"""Tier 1 (structured) extractors: listing-page HTML in, listing dict (or None) out.

Hand-built minimal pages matching the markup each extractor's docstring
documents, so a failure shows the whole input at a glance.
"""
import json

from structured_extractors import extract_mercari, extract_stockx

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
