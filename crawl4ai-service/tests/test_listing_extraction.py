"""Tests for listing_extraction.py (the Tier 2 LLM extraction pipeline).

The LLM is never called: litellm is replaced by a fake module in sys.modules,
the same trick test_endpoints.py uses (litellm isn't installed in CI).
"""
import asyncio
import json
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import listing_extraction as le

LISTING_HTML = """
<html><head><title>Nike Dunk Low | Depop</title>
<script type="application/ld+json">{"@type": "Product", "offers": {"price": "999"}}</script>
<style>.x{color:red}</style></head>
<body>
  <nav>Home  Sell  Help</nav>
  <main>
    <img src="https://media.example.com/dunk.jpg" alt="Nike Dunk Low">
    <h1>Nike Dunk Low Panda</h1>
    <p>$85.00</p><p>Size 10 · Used - Excellent</p>
  </main>
  <footer>More from this seller $12</footer>
</body></html>
"""


def fake_litellm(*replies):
    """A litellm stand-in whose acompletion returns each reply in turn.

    A reply is a str (model content) or an Exception (raised by the call).
    """
    responses = [
        r if isinstance(r, Exception)
        else {"choices": [{"message": {"content": r}}], "usage": {"prompt_tokens": 100, "completion_tokens": 20}}
        for r in replies
    ]
    return SimpleNamespace(
        acompletion=AsyncMock(side_effect=responses),
        completion_cost=lambda completion_response: 0.0001,
    )


def run(coro):
    return asyncio.run(coro)


GOOD_REPLY = json.dumps({
    "title": "Nike Dunk Low Panda", "price": 85, "currency": "usd", "isSold": False,
    "condition": "Used - Excellent", "imageUrl": "https://media.example.com/dunk.jpg", "size": "10",
})


# ── clean ────────────────────────────────────────────────────────────────────


def test_clean_scopes_to_target_element_and_drops_scripts():
    page = le.clean(LISTING_HTML, "depop")  # depop target_elements start with "main"

    assert page.scope == "main"
    assert "Nike Dunk Low Panda" in page.text and "$85.00" in page.text
    assert "999" not in page.text            # JSON-LD script dropped
    assert "More from this seller" not in page.text  # outside <main>
    assert "[image: https://media.example.com/dunk.jpg" in page.text
    assert page.text.startswith("Page title: Nike Dunk Low | Depop")


def test_clean_falls_back_to_body_when_no_selector_matches():
    # Grailed's stale selectors (PLATFORM_STATUS.md): crawl4ai sent the LLM
    # nothing here. We fall back to the whole body instead.
    html = "<html><body><div id='new-layout'><h1>Rick Owens Geobasket</h1><p>$640</p></div></body></html>"
    page = le.clean(html, "grailed")

    assert page.scope == "body"
    assert "$640" in page.text


def test_clean_truncates_long_pages():
    html = "<html><body><main>" + ("<p>filler text line</p>" * 5000) + "</main></body></html>"
    page = le.clean(html, "ebay")

    assert page.truncated is True
    assert len(page.text) == le.MAX_CLEAN_CHARS
    assert page.raw_chars > le.MAX_CLEAN_CHARS


def test_clean_windows_long_pages_at_the_listing_title():
    # 5000 recommendation lines BEFORE the listing: the old top-of-page cut lost the price.
    filler = "".join(f"<p>Other item {i} $9{i % 10}</p>" for i in range(5000))
    html = (f"<html><head><title>Rick Owens Turbodrk High | Grailed</title></head><body><main>{filler}"
            "<div><p>Rick Owens Turbodrk High</p><p>$258</p></div></main></body></html>")
    page = le.clean(html, "grailed")

    assert page.truncated and page.window_start > 0
    assert len(page.text) <= le.MAX_CLEAN_CHARS
    assert page.text.startswith("Page title: Rick Owens Turbodrk High")
    assert "$258" in page.text


def test_clean_window_falls_back_to_top_when_title_not_found():
    html = "<html><body><main>" + ("<p>filler text line</p>" * 5000) + "</main></body></html>"
    assert le.clean(html, "ebay").window_start == 0


# ── check_price ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("token, value", [
    ("1,280", 1280.0), ("1.280,50", 1280.5), ("94,00", 94.0), ("16.45", 16.45), ("1 280", 1280.0), ("189", 189.0),
])
def test_parse_amount(token, value):
    assert le.parse_amount(token) == value


RELATED_HTML = """<html><body><main>
  <h1>Lynyrd Skynyrd tee</h1><p>Size M</p><p class="likes">12</p>
  <section>More from this seller
    <a href="/products/other-1/"><p>Nike</p><p>$8.05</p></a>
    <a href="/products/other-2/"><span>$</span><span>30.00</span></a>
  </section>
  <p>Price: <span>$</span><span>45</span></p>
</main></body></html>"""


@pytest.mark.parametrize("price, verdict, kept", [
    (45, "grounded", 45),             # own price, split across spans, outside any link
    (8.05, "only_in_links", None),    # a related listing's price (inside a link to it)
    (30, "only_in_links", None),      # split price inside a link
    (12, "not_on_page", None),        # a bare number (like count), never shown as a price
    (99, "not_on_page", None),        # invented
    (None, None, None),               # nothing to check
])
def test_check_price(price, verdict, kept):
    listing, got = le.check_price({"title": "t", "price": price}, le.clean(RELATED_HTML, "depop"))
    assert (got, listing["price"]) == (verdict, kept)


def test_extract_listing_drops_a_borrowed_price(mocker):
    reply = json.dumps({"title": "Lynyrd Skynyrd tee", "price": 8.05, "currency": "USD", "isSold": False})
    mocker.patch.dict(sys.modules, {"litellm": fake_litellm(reply)})

    res = run(le.extract_listing(RELATED_HTML, "depop", model="m", api_key="k"))

    assert res.schema_valid and res.listing["price"] is None
    assert (res.price_check, res.dropped_price) == ("only_in_links", 8.05)
    assert res.listing["title"] == "Lynyrd Skynyrd tee"  # the rest of the listing is kept


# ── parse_listing ────────────────────────────────────────────────────────────


def test_parse_listing_accepts_valid_reply_and_uppercases_currency():
    listing, error = le.parse_listing(GOOD_REPLY)

    assert error is None
    assert listing["price"] == 85.0 and listing["currency"] == "USD"


@pytest.mark.parametrize("reply, expected_error", [
    ('{"price": "$85"}', "schema: price"),          # string price is not a number
    ('{"isSold": "yes"}', "schema: isSold"),
    ('{"price": -5}', "schema: price"),
    ('[{"price": 85}]', "expected a JSON object"),
    ("Sure! The price is $85.", "not JSON"),
    ("", "empty reply"),
])
def test_parse_listing_rejects_invalid_replies(reply, expected_error):
    listing, error = le.parse_listing(reply)

    assert listing is None
    assert error.startswith(expected_error)


def test_parse_listing_tolerates_markdown_fence():
    listing, error = le.parse_listing(f"```json\n{GOOD_REPLY}\n```")

    assert error is None and listing["title"] == "Nike Dunk Low Panda"


def test_prompt_version_changes_when_platform_rules_change():
    assert le.prompt_version("stockx") != le.prompt_version("depop")
    assert le.prompt_version("stockx") == le.prompt_version("stockx")


# ── extract_listing (whole pipeline, fake LLM) ───────────────────────────────


def test_extract_listing_happy_path(mocker):
    fake = fake_litellm(GOOD_REPLY)
    mocker.patch.dict(sys.modules, {"litellm": fake})

    res = run(le.extract_listing(LISTING_HTML, "depop", model="gemini/x", api_key="k"))

    assert res.schema_valid and res.first_attempt_valid and res.attempts == 1
    assert res.listing["price"] == 85.0 and res.price_check == "grounded"
    assert (res.prompt_tokens, res.completion_tokens) == (100, 20)
    assert res.prompt_version == le.prompt_version("depop")
    sent = fake.acompletion.await_args.kwargs
    assert sent["temperature"] == 0 and sent["response_format"] == {"type": "json_object"}
    assert "$85.00" in sent["messages"][1]["content"]


def test_extract_listing_repairs_an_invalid_reply_once(mocker):
    fake = fake_litellm('{"price": "$85"}', GOOD_REPLY)
    mocker.patch.dict(sys.modules, {"litellm": fake})

    res = run(le.extract_listing(LISTING_HTML, "depop", model="gemini/x", api_key="k"))

    assert res.schema_valid and not res.first_attempt_valid
    assert res.attempts == 2 and res.retry_reasons == ["invalid_output"]
    assert res.prompt_tokens == 200  # tokens from both calls are counted
    repair_msg = fake.acompletion.await_args.kwargs["messages"][-1]["content"]
    assert "invalid" in repair_msg and "price" in repair_msg


def test_extract_listing_gives_up_after_two_invalid_replies(mocker):
    mocker.patch.dict(sys.modules, {"litellm": fake_litellm("nope", "still nope")})

    res = run(le.extract_listing(LISTING_HTML, "depop", model="gemini/x", api_key="k"))

    assert res.listing is None and not res.schema_valid
    assert res.attempts == 2 and res.error.startswith("not JSON")


def test_extract_listing_retries_api_errors(mocker):
    mocker.patch.dict(sys.modules, {"litellm": fake_litellm(TimeoutError("slow"), GOOD_REPLY)})
    mocker.patch.object(le.asyncio, "sleep", new=AsyncMock())

    res = run(le.extract_listing(LISTING_HTML, "depop", model="gemini/x", api_key="k"))

    assert res.schema_valid and res.retry_reasons == ["api_error"]


def test_extract_listing_skips_llm_on_empty_page(mocker):
    fake = fake_litellm(GOOD_REPLY)
    mocker.patch.dict(sys.modules, {"litellm": fake})

    res = run(le.extract_listing("", "depop", model="gemini/x", api_key="k"))

    assert res.listing is None and res.attempts == 0
    fake.acompletion.assert_not_awaited()


def test_is_empty_listing():
    assert le.is_empty_listing(None)
    assert le.is_empty_listing({"title": None, "price": None, "isSold": None})
    assert not le.is_empty_listing({"title": "x", "price": None})


def test_extract_listing_does_not_retry_permanent_api_errors(mocker):
    out_of_credits = Exception("prepayment credits are depleted")
    out_of_credits.status_code = 402
    fake = fake_litellm(out_of_credits, GOOD_REPLY)
    mocker.patch.dict(sys.modules, {"litellm": fake})

    res = run(le.extract_listing(LISTING_HTML, "depop", model="gemini/x", api_key="k"))

    assert res.listing is None and res.attempts == 1 and res.retry_reasons == []
    assert fake.acompletion.await_count == 1


# ── check_fields ─────────────────────────────────────────────────────────────

GRAILED_HTML = """<html><body><main>
<a href="/listings/2"><p class="x_metadata">US S<span>•</span>New</p></a>
<p class="AbC_metadata">Men's US M / EU 48-50 / 2<span class="AbC_separator">•</span>Worn</p>
<p>Seller Description</p><p>Size: 42 (21 x 24)</p><p>Condition: Used vintage</p>
</main></body></html>"""
DEPOP_HTML = """<html><body><main><div data-testid="productPrimaryAttributes">
<p>Size 36"</p><span>•</span><p>Excellent condition</p><span>•</span><p>Levi's</p></div>
<p>Size: 36x34</p></main></body></html>"""
POSH_HTML = """<html><body><main><dl>
<div class="item-details__row"><dt>Size</dt><dd><span>25</span><button>Size Chart</button></dd></div>
<div class="item-details__row"><dt>Condition</dt><dd></dd></div></dl></main></body></html>"""
MERCARI_HTML = """<html><body><p data-testid="ItemDetailsSize">Tall XXL</p>
<span data-testid="ItemDetailsCondition"><p data-testid="ItemDetailsCondition">Like new</p></span></body></html>"""


@pytest.mark.parametrize(("html", "platform", "fields"), [
    (GRAILED_HTML, "grailed", {"size": "US M / EU 48-50 / 2", "condition": "Worn"}),  # not the linked card
    (DEPOP_HTML, "depop", {"size": '36"', "condition": "Excellent condition"}),
    (POSH_HTML, "poshmark", {"size": "25"}),            # an empty field is absent
    (MERCARI_HTML, "mercari", {"size": "Tall XXL", "condition": "Like new"}),
    (GRAILED_HTML, "stockx", {}),                       # platform without a reader
    ("<html><body><p>Size: 42</p></body></html>", "grailed", {}),  # markup changed
])
def test_page_fields(html, platform, fields):
    assert le.clean(html, platform).page_fields == fields


def test_check_fields_replaces_description_values():
    model = {"title": "Jacket", "price": 290.0, "size": "42", "condition": "Used"}
    listing, replaced = le.check_fields(model, le.clean(GRAILED_HTML, "grailed"))
    assert (listing["size"], listing["condition"]) == ("US M / EU 48-50 / 2", "Worn")
    assert replaced == {"size": "42", "condition": "Used"}


def test_check_fields_keeps_model_values_when_no_field_is_found():
    model = {"title": "Jacket", "price": 290.0, "size": "42", "condition": "Used"}
    assert le.check_fields(model, le.clean("<html><body><p>Jacket</p></body></html>", "grailed")) == (model, {})


def test_check_fields_leaves_an_empty_listing_alone():
    empty = {"title": None, "price": None, "size": None, "condition": None}
    assert le.check_fields(empty, le.clean(GRAILED_HTML, "grailed")) == (empty, {})
