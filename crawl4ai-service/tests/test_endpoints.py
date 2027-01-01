"""Endpoint tests: real HTTP requests into the FastAPI app via TestClient.

The other test files call pure functions. These go one level up: they send a
request to a route and check the JSON that comes back, with the slow or paid
outside services (Chromium via crawl4ai, Firecrawl, the LLM) replaced by mocks.

Two things keep this runnable in CI without crawl4ai or a browser installed:
  - TestClient(app) is NOT used as a context manager, so FastAPI's lifespan
    (which launches the Chromium pool) never runs.
  - crawl4ai and litellm are imported lazily inside functions in main.py, so
    importing main only needs fastapi/pydantic/cachetools/dotenv.
"""
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

import main

client = TestClient(main.app)


def grailed_page(n):
    """Minimal Grailed search page with n listing cards (current markup)."""
    cards = "".join(
        f"""
        <div class="Ok0BZq_root">
          <a href="/listings/{i}-nike-af1?g_aidx=x" class="Ok0BZq_link">
            <div class="Ok0BZq_listingCoverPhoto"><img alt="Nike AF1" src="https://media.grailed.com/{i}.jpg"></div>
            <span class="Ok0BZq_title">Air Force 1 #{i}</span>
            <p class="Ok0BZq_size">xl</p>
          </a>
          <div class="Ok0BZq_priceAndHeart"><span data-testid="Current">${100 + i}</span></div>
        </div>"""
        for i in range(1, n + 1)
    )
    return f"<html><body>{cards}</body></html>"


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    """Every test starts with empty caches, a 'live' crawler, and no LLM key."""
    main._search_cache.clear()
    main._expand_cache.clear()
    # /scrape-search asserts a crawler exists; lifespan normally sets it.
    # Any non-None object passes, nothing ever calls it (the render is mocked).
    monkeypatch.setattr(main, "crawler", object())
    monkeypatch.setattr(main, "_driver_dead", False)
    # The local .env may set LLM_PROVIDER; tests must not depend on it.
    monkeypatch.delenv("LLM_PROVIDER", raising=False)


# ── /health ─────────────────────────────────────────────────────────────────


def test_health_reports_stub_mode_without_llm():
    resp = client.get("/health")

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["llm_mode"] == "stub"
    assert body["provider"] is None
    assert body["crawler_alive"] is True


# ── /scrape-search ──────────────────────────────────────────────────────────


def test_scrape_search_returns_listings_from_rendered_page(mocker):
    # Replace the Playwright render with a fake result carrying our HTML.
    render = mocker.patch.object(
        main,
        "_arun_with_retry",
        new=AsyncMock(return_value=SimpleNamespace(success=True, html=grailed_page(3))),
    )
    firecrawl = mocker.patch.object(main, "_firecrawl_fallback_response", new=AsyncMock())

    resp = client.post("/scrape-search", json={"platform": "grailed", "query": "nike af1"})

    assert resp.status_code == 200
    results = resp.json()["results"]
    assert len(results) == 3
    assert results[0]["url"] == "https://www.grailed.com/listings/1-nike-af1"
    assert results[0]["price"] == 101.0
    render.assert_awaited_once()
    firecrawl.assert_not_awaited()  # native render worked, so no paid fallback


def test_scrape_search_caches_so_second_call_skips_render(mocker):
    render = mocker.patch.object(
        main,
        "_arun_with_retry",
        new=AsyncMock(return_value=SimpleNamespace(success=True, html=grailed_page(2))),
    )

    first = client.post("/scrape-search", json={"platform": "grailed", "query": "nike af1"})
    # Same query, different case and spacing: the cache key normalizes it.
    second = client.post("/scrape-search", json={"platform": "grailed", "query": "  Nike AF1 "})

    assert first.json() == second.json()
    render.assert_awaited_once()


def test_scrape_search_blocked_render_falls_back_to_firecrawl(mocker):
    # A 403 from the platform: the route should hand off to Firecrawl.
    mocker.patch.object(
        main,
        "_arun_with_retry",
        new=AsyncMock(return_value=SimpleNamespace(success=False, status_code=403, error_message="blocked")),
    )
    fallback_listing = main.ScrapedListing(url="https://www.depop.com/products/x", title="From Firecrawl", price=40)
    firecrawl = mocker.patch.object(
        main,
        "_firecrawl_fallback_response",
        new=AsyncMock(return_value=main.ScrapeSearchResponse(results=[fallback_listing])),
    )

    resp = client.post("/scrape-search", json={"platform": "depop", "query": "levis 501"})

    assert resp.status_code == 200
    assert resp.json()["results"][0]["title"] == "From Firecrawl"
    firecrawl.assert_awaited_once()
    assert firecrawl.await_args.args[0] == "depop"


def test_scrape_search_returns_503_when_driver_is_dead(mocker, monkeypatch):
    monkeypatch.setattr(main, "_driver_dead", True)
    restart = mocker.patch.object(main, "_trigger_restart_in_background")
    render = mocker.patch.object(main, "_arun_with_retry", new=AsyncMock())

    resp = client.post("/scrape-search", json={"platform": "grailed", "query": "nike"})

    assert resp.status_code == 503
    assert resp.json()["error"] == "sidecar restarting"
    restart.assert_called_once()
    render.assert_not_awaited()  # never touches the dead browser


# ── /expand-query ───────────────────────────────────────────────────────────


def test_expand_query_parses_llm_json(mocker):
    mocker.patch.object(main, "resolve_llm", return_value=("openai/gpt-4o-mini", "sk-test"))
    llm_reply = (
        '{"aliasesByToken": {"Bape": ["A Bathing Ape", "bathing ape"]},'
        ' "normalized": {"brand": "bape", "color": "black", "condition": null, "size": null}}'
    )
    # litellm is imported inside the route, and isn't installed in CI. Putting
    # a fake module in sys.modules means `import litellm` picks up the mock.
    fake_litellm = SimpleNamespace(
        acompletion=AsyncMock(return_value={"choices": [{"message": {"content": llm_reply}}]})
    )
    mocker.patch.dict(sys.modules, {"litellm": fake_litellm})

    resp = client.post("/expand-query", json={"query": "black bape hoodie"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["aliasesByToken"] == {"bape": ["a bathing ape", "bathing ape"]}  # lowercased
    assert body["normalized"]["brand"] == "bape"
    fake_litellm.acompletion.assert_awaited_once()


def test_expand_query_survives_llm_error(mocker):
    mocker.patch.object(main, "resolve_llm", return_value=("openai/gpt-4o-mini", "sk-test"))
    fake_litellm = SimpleNamespace(acompletion=AsyncMock(side_effect=TimeoutError("LLM down")))
    mocker.patch.dict(sys.modules, {"litellm": fake_litellm})

    resp = client.post("/expand-query", json={"query": "bape hoodie"})

    # Expansion is best-effort: an LLM outage must not break search.
    assert resp.status_code == 200
    assert resp.json() == {
        "aliasesByToken": {},
        "normalized": {"brand": None, "color": None, "condition": None, "size": None},
    }


# ── /scrape and /refresh-price LLM tier (listing_extraction.py) ─────────────

LISTING_PAGE = (
    "<html><head><title>Vintage Levi's 501 | Vinted</title></head><body><main>"
    "<h1>Vintage Levi's 501</h1><p>45,00 €</p><p>W32 · Very good</p></main></body></html>"
)


def rendered(html):
    return SimpleNamespace(success=True, html=html, metadata={"title": "t"}, error_message=None)


def fake_llm_reply(content):
    return SimpleNamespace(
        acompletion=AsyncMock(return_value={
            "choices": [{"message": {"content": content}}],
            "usage": {"prompt_tokens": 50, "completion_tokens": 10},
        }),
        completion_cost=lambda completion_response: 0.0,
    )


@pytest.fixture
def llm_on(mocker):
    main._scrape_cache.clear()
    mocker.patch.object(main, "resolve_llm", return_value=("gemini/gemini-2.5-flash-lite", "k"))


def test_scrape_tier1_hit_is_returned_without_calling_the_llm(mocker, llm_on):
    page = ('<html><script type="application/ld+json">{"@type": "Product", "name": "Levi 501", "offers": '
            '{"price": "1,280.50", "priceCurrency": "USD"}}</script></html>')
    mocker.patch.object(main, "_arun_with_retry", new=AsyncMock(return_value=rendered(page)))
    fake = fake_llm_reply('{"title": "wrong", "price": 1}')
    mocker.patch.dict(sys.modules, {"litellm": fake})

    resp = client.post("/scrape", json={"url": "https://www.ebay.com/itm/1", "platform": "ebay"})

    assert (resp.json()["result"]["title"], resp.json()["result"]["price"]) == ("Levi 501", 1280.5)
    fake.acompletion.assert_not_awaited()


def test_scrape_falls_back_to_llm_and_reuses_tier1_render(mocker, llm_on):
    render = mocker.patch.object(main, "_arun_with_retry", new=AsyncMock(return_value=rendered(LISTING_PAGE)))
    mocker.patch.object(main, "_try_structured_extract", return_value=None)  # Tier 1 miss
    fake = fake_llm_reply('{"title": "Vintage Levi\'s 501", "price": 45, "currency": "EUR", "isSold": false}')
    mocker.patch.dict(sys.modules, {"litellm": fake})

    resp = client.post("/scrape", json={"url": "https://www.vinted.com/items/1", "platform": "vinted"})

    assert resp.status_code == 200
    result = resp.json()["result"]
    assert result["price"] == 45.0 and result["currency"] == "EUR" and result["isSold"] is False
    render.assert_awaited_once()  # Tier 2 used Tier 1's HTML, no second render
    assert "45,00 €" in fake.acompletion.await_args.kwargs["messages"][1]["content"]


def test_scrape_returns_null_when_llm_finds_no_listing(mocker, llm_on):
    # A bot-check page: the model is told to return all nulls, and /scrape must
    # turn that into "no result", not a listing with no title and no price.
    mocker.patch.object(main, "_arun_with_retry", new=AsyncMock(return_value=rendered(
        "<html><body><h1>Access denied</h1><p>Please verify you are a human</p></body></html>")))
    mocker.patch.object(main, "_try_structured_extract", return_value=None)
    mocker.patch.dict(sys.modules, {"litellm": fake_llm_reply('{"title": null, "price": null}')})

    resp = client.post("/scrape", json={"url": "https://www.thredup.com/product/x", "platform": "thredup"})

    assert resp.json() == {"result": None}


def test_refresh_price_llm_tier_uses_rendered_html(mocker, llm_on):
    mocker.patch.object(main, "_wait_for_domain_slot", new=AsyncMock())
    mocker.patch.object(main, "_http_semaphore", None)  # Tier 1 (httpx) errors out and is skipped
    mocker.patch.object(main, "_arun_with_retry", new=AsyncMock(return_value=rendered(LISTING_PAGE)))
    mocker.patch.object(main, "_try_structured_extract", return_value=None)
    mocker.patch.dict(sys.modules, {"litellm": fake_llm_reply('{"title": "x", "price": 45, "isSold": true}')})

    resp = client.post("/refresh-price", json={"url": "https://www.vinted.com/items/1", "platform": "vinted"})

    assert resp.json() == {"price": 45.0, "isSold": True, "fetched": True, "tier": "llm", "isGone": False}
