"""Capture live listing pages as offline eval fixtures.

Not part of the eval run: it's how evals/fixtures/*.html.gz were made, kept so
the set can be extended or re-captured. Needs Playwright + Chromium, which the
eval job does not install.

  # 1. find listing URLs from a platform search page
  python evals/capture.py discover depop "nike dunk"
  # 2. save one listing page as a fixture (prints the structured-extractor
  #    output, used as the starting point for the case's expected values)
  python evals/capture.py page depop_dunk_discounted depop https://www.depop.com/products/...
  # 3. re-run minimize/redaction over every saved fixture
  python evals/capture.py redact-all

What a fixture keeps and drops:
  - Kept: the rendered DOM and JSON-LD (so a reviewer can check the labels).
  - Dropped: other <script>s, <style>, <svg>: clean() drops these before the
    model sees the page anyway, so the model input is identical, and fixtures
    stay small and carry less embedded user data (e.g. __NEXT_DATA__).
  - Seller usernames found in profile links are replaced with "seller_redacted"
    everywhere in the page (best effort; the repo is public).
"""
from __future__ import annotations

import asyncio
import gzip
import json
import re
import sys
from pathlib import Path

from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "crawl4ai-service"))

from search_page_extractors import extract_search_grid, search_url_for  # noqa: E402
from structured_extractors import extract_structured  # noqa: E402

FIXTURES = ROOT / "fixtures"
UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# Profile-link patterns whose captured group is a seller username.
_SELLER_PATTERNS = [
    r"depop\.com/([A-Za-z0-9_.-]{3,})/?$",
    r"/closet/([A-Za-z0-9_.-]{3,})",
    r"/users/([A-Za-z0-9_.-]{3,})",
    r"/member/\d+-([A-Za-z0-9_.-]{3,})",
    r"/usr/([A-Za-z0-9_.-]{3,})",
    r"/u/([A-Za-z0-9_.-]{3,})",
    r"/profile/([A-Za-z0-9_.-]{3,})",
    r"^/([A-Za-z0-9_.-]{3,})/feedback$",  # Grailed: /<username>/feedback
]
_NOT_USERNAMES = {"products", "search", "category", "sell", "help", "login", "signup", "about", "shop"}


async def render(url: str, *, wait_s: float = 5.0, headless: bool = True) -> tuple[int, str]:
    from playwright.async_api import async_playwright

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=headless)
        ctx = await browser.new_context(user_agent=UA, locale="en-US", viewport={"width": 1366, "height": 900})
        page = await ctx.new_page()
        resp = await page.goto(url, wait_until="domcontentloaded", timeout=60_000)
        await page.wait_for_timeout(wait_s * 1000)
        for _ in range(4):  # trigger lazy-loaded content
            await page.mouse.wheel(0, 900)
            await page.wait_for_timeout(400)
        html = await page.content()
        await browser.close()
        return (resp.status if resp else 0), html


def minimize(html: str) -> tuple[str, list[str]]:
    soup = BeautifulSoup(html, "lxml")
    for tag in soup.find_all("script"):
        if (tag.get("type") or "").lower() != "application/ld+json":
            tag.decompose()
    for tag in soup(["style", "svg", "noscript", "link", "iframe"]):
        tag.decompose()
    usernames = set()
    for a in soup.find_all("a", href=True):
        for pat in _SELLER_PATTERNS:
            m = re.search(pat, a["href"].split("?")[0])
            if m and m.group(1).lower() not in _NOT_USERNAMES:
                usernames.add(m.group(1))
    out = str(soup)
    for name in sorted(usernames, key=len, reverse=True):
        out = re.sub(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])", "seller_redacted", out)
    return out, sorted(usernames)


async def cmd_discover(platform: str, query: str, headless: bool = True) -> None:
    url = search_url_for(platform, query)
    status, html = await render(url, wait_s=8, headless=headless)
    cards = extract_search_grid(platform, html, limit=40)
    print(f"{platform} {query!r} -> HTTP {status}, {len(cards)} cards ({url})")
    for c in cards:
        print(f"  {c.get('price')!s:>8}  {str(c.get('title'))[:60]:<60}  {c.get('url')}")


async def cmd_page(case_id: str, platform: str, url: str, headless: bool = True) -> None:
    status, html = await render(url, headless=headless)
    try:
        structured = extract_structured(platform, html)
    except Exception as exc:  # noqa: BLE001
        structured = {"error": str(exc)}
    small, redacted = minimize(html)
    FIXTURES.mkdir(exist_ok=True)
    path = FIXTURES / f"{case_id}.html.gz"
    path.write_bytes(gzip.compress(small.encode(), mtime=0))
    print(json.dumps({
        "id": case_id, "http": status, "raw_kb": len(html) // 1024,
        "fixture_kb": path.stat().st_size // 1024, "redacted_usernames": len(redacted),
        "structured": structured,
    }, indent=1, default=str))


def cmd_redact_all() -> None:
    """Re-run minimize() (idempotent) over every saved fixture, e.g. after
    adding a seller-link pattern."""
    for path in sorted(FIXTURES.glob("*.html.gz")):
        html, names = minimize(gzip.decompress(path.read_bytes()).decode())
        path.write_bytes(gzip.compress(html.encode(), mtime=0))
        print(f"{path.name}: {len(names)} username(s) redacted")


if __name__ == "__main__":
    cmd, *args = sys.argv[1:]
    headless = "--headed" not in args  # a visible browser gets past some bot checks
    args = [a for a in args if a != "--headed"]
    if cmd == "discover":
        asyncio.run(cmd_discover(*args, headless=headless))
    elif cmd == "page":
        asyncio.run(cmd_page(*args, headless=headless))
    elif cmd == "redact-all":
        cmd_redact_all()
    else:
        sys.exit(__doc__)
