"""LLM extraction of one listing page: clean -> prompt -> LLM call -> parse/validate.

This is the Tier 2 fallback behind the structured (JSON-LD / testid) extractors,
used by /scrape and /refresh-price. It replaced crawl4ai's LLMExtractionStrategy
so that we own the prompt, can see every step (tracing), and can replay saved
HTML through the exact production code offline (evals/run.py). The caller
fetches the HTML; everything after that lives here.

Design notes:
  - clean() is pure and deterministic, so eval differences come from the model.
  - The prompt version is a hash of the exact prompt text, not a hand-bumped
    label: a hand label drifts when someone edits a prompt and forgets to bump it.
  - parse_listing() is strict (price must be a JSON number, isSold a boolean).
    A reply that fails it is "schema invalid" and gets ONE repair retry that
    shows the model its own error. Production then coerces leniently on top.
  - The call is bounded by asyncio.wait_for, not litellm's timeout= (which is
    not a hard ceiling, see docs/core/PITFALLS.md "LLM / sidecar").
  - The model extracts, code verifies: a price must appear on the page, with a
    currency marker, outside any link (related-item cards are links to other
    listings). Otherwise it is dropped to null (check_price). A missing price
    costs one listing; a wrong one misleads a buyer.
  - Size and condition have their own field on the page, so code reads that field
    and it wins over the model, which sometimes copies a different size or
    condition from the seller's description (check_fields).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Optional

from bs4 import BeautifulSoup
from pydantic import BaseModel, ConfigDict, Field, ValidationError

import tracing
from extractors import LISTING_SCHEMA, get_crawler_options, get_prompt

log = logging.getLogger("crawl4ai-sidecar")

# Cap on cleaned page text sent to the model (~10k tokens). Long pages (eBay)
# are windowed rather than chunked: one call is cheaper and easier to grade.
# The window starts just before the listing's own title (its <h1>, else the
# page <title>), not at the top of the page: a long run of recommendations
# ahead of the listing used to push its price past the cut (evals failure mode 4b).
MAX_CLEAN_CHARS = 40_000
WINDOW_LEAD_CHARS = 1_000   # text kept before the title (breadcrumbs, brand line)
MAX_IMAGES = 5          # image URLs kept in the cleaned text (for imageUrl)
LLM_TIMEOUT_S = 30.0
MAX_ATTEMPTS = 2        # first try + one repair/transient retry

_JSON_TYPES = {"string": "string", "number": "number", "boolean": "true/false"}
# An output TEMPLATE, not a JSON schema: given the schema itself
# ({"title": {"type": ..., "description": ...}}), gpt-4o-mini copied its shape
# in ~10% of replies (evals failure mode 1).
# isSold is never null on a real listing: saying "or null" made the model return
# null whenever no sold/available text was shown (StockX; evals failure mode 1b).
_NEVER_NULL = {"isSold"}
_OUTPUT_TEMPLATE = "{" + ", ".join(
    f'"{k}": <{_JSON_TYPES[v["type"]]}{"" if k in _NEVER_NULL else " or null"}>'
    for k, v in LISTING_SCHEMA["properties"].items()
) + "}"
_FIELD_NOTES = "\n".join(f"- {k}: {v['description']}" for k, v in LISTING_SCHEMA["properties"].items())

SYSTEM_PROMPT = (
    "You extract structured data from ONE secondhand-fashion marketplace listing page.\n"
    f"Return ONLY a flat JSON object of this shape (use null when a value is not shown on the page; "
    f"never guess):\n{_OUTPUT_TEMPLATE}\n"
    f"Fields:\n{_FIELD_NOTES}\n"
    "Rules:\n"
    "- price is a JSON number with no currency symbol or thousands separator (e.g. 1250.5), or null.\n"
    "- isSold is a JSON boolean: true only if the page says this item is sold or no longer available, "
    "otherwise false.\n"
    "- currency is a 3-letter ISO code (USD, EUR, GBP...).\n"
    "- Describe only the main listing, never related, similar or recommended items.\n"
    "- price is the listing's current asking price. Ignore offer prices ('Offer', 'limited time', "
    "'make an offer'), shipping, fees and other items' prices. If this item's own price is not shown, "
    "price is null: never take a price from another item.\n"
    "- size comes from the listing's size field (a 'Size' label or the size line next to the condition), "
    "not from a size written in the title or description.\n"
    "- If the page is not a product listing (an error page, captcha, bot check or "
    "'access denied' page), return every key as null."
)


class LLMListing(BaseModel):
    """What the model must return. Strict types: '$45' is not a price."""

    model_config = ConfigDict(extra="ignore", strict=True)

    title: Optional[str] = None
    price: Optional[float] = Field(default=None, ge=0)  # strict float still accepts JSON ints
    currency: Optional[str] = None
    isSold: Optional[bool] = None
    condition: Optional[str] = None
    imageUrl: Optional[str] = None
    size: Optional[str] = None


@dataclass
class CleanedPage:
    text: str
    scope: str            # the target_elements selector used, or "body" when none matched
    truncated: bool
    raw_chars: int
    window_start: int = 0  # offset of the kept window in the full text (long pages only)
    # Price amounts written with a currency marker on the page, and whether any
    # occurrence sits outside a link: {amount: True if seen outside a link}.
    price_mentions: dict[float, bool] = field(default_factory=dict)
    # The marketplace's own size/condition fields, read by code: {"size": "US M"}.
    # A field that is empty or not found is absent.
    page_fields: dict[str, str] = field(default_factory=dict)


@dataclass
class ExtractionResult:
    listing: Optional[dict]          # validated LLMListing as a dict, None on failure
    schema_valid: bool
    first_attempt_valid: bool
    attempts: int
    error: Optional[str] = None
    raw_reply: Optional[str] = None
    model: str = ""
    prompt_version: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    latency_s: float = 0.0
    clean: Optional[CleanedPage] = None
    retry_reasons: list[str] = field(default_factory=list)
    trace_id: Optional[str] = None   # set by callers that trace (evals/run.py)
    # check_price verdict on the model's price: "grounded", "only_in_links"
    # (another listing's price), "not_on_page" (invented), or None (no price).
    price_check: Optional[str] = None
    dropped_price: Optional[float] = None  # the model's price when check_price nulled it
    # The model's size/condition where check_fields replaced it: {"size": "42"}.
    replaced_fields: dict[str, Optional[str]] = field(default_factory=dict)


# ── Step 1: clean ────────────────────────────────────────────────────────────

_DROP_TAGS = ("script", "style", "noscript", "svg", "iframe", "template", "head")
_BLANK_RUNS = re.compile(r"\n\s*\n+")


@tracing.observe("clean", capture_input=False, capture_output=False)  # raw HTML is too big for a trace
def clean(html: str, platform: str) -> CleanedPage:
    """Raw HTML -> compact text the model reads.

    Scopes to the platform's target_elements (first selector with real text),
    falling back to <body> when none match. The fallback matters: crawl4ai
    sent the LLM nothing when a selector went stale (Grailed, PLATFORM_STATUS).
    """
    soup = BeautifulSoup(html or "", "lxml")
    page_title = soup.title.get_text(strip=True) if soup.title else ""
    for tag in soup(_DROP_TAGS):  # also drops JSON-LD: Tier 1 already read it
        tag.decompose()
    mentions = _price_mentions(soup)
    page_fields = read_page_fields(soup, platform)

    root, scope = None, "body"
    for selector in get_crawler_options(platform).get("target_elements", []):
        try:
            node = soup.select_one(selector)
        except Exception:  # noqa: BLE001 — a bad selector must not break extraction
            node = None
        if node is not None and len(node.get_text(strip=True)) >= 20:
            root, scope = node, selector
            break
    if root is None:
        root = soup.body or soup
    h1 = root.find("h1") or soup.find("h1")
    anchor = " ".join(h1.get_text(" ").split()) if h1 else ""
    if len(anchor) < 8:  # no usable <h1> (Grailed has none): page <title> minus " | Site"
        anchor = re.split(r"\s[|–-]\s", page_title)[0].strip()

    # Keep a few image URLs inline, where they sit in the page.
    for i, img in enumerate(root.find_all("img")):
        src = img.get("src") or img.get("data-src") or ""
        if i < MAX_IMAGES and src.startswith("http"):
            img.replace_with(f"\n[image: {src} {img.get('alt', '')}]\n")
        else:
            img.decompose()

    text = root.get_text("\n")
    text = "\n".join(line.strip() for line in text.splitlines())
    text = _BLANK_RUNS.sub("\n", text).strip()
    header = f"Page title: {page_title}\n" if page_title else ""
    raw_chars = len(header) + len(text)
    truncated = raw_chars > MAX_CLEAN_CHARS
    start = _window_start(text, anchor, MAX_CLEAN_CHARS - len(header)) if truncated else 0
    page = CleanedPage(text=(header + text[start:])[:MAX_CLEAN_CHARS], scope=scope, truncated=truncated,
                       raw_chars=raw_chars, window_start=start, price_mentions=mentions,
                       page_fields=page_fields)
    tracing.update_span(
        input={"platform": platform, "html_chars": len(html or "")},
        output={"scope": scope, "chars": raw_chars, "truncated": truncated, "window_start": start,
                "page_fields": page_fields, "preview": page.text[:1500]},
        level="WARNING" if truncated or scope == "body" else None,
    )
    return page


def _window_start(text: str, anchor: str, budget: int) -> int:
    """Where a too-long page's kept window starts: WINDOW_LEAD_CHARS before the
    listing's title, so the title and the details after it (price, size,
    condition) fit. Falls back to the top when the title isn't found."""
    if len(anchor) < 8:
        return 0
    pos = text.lower().find(anchor[:60].lower())
    if pos < 0:
        return 0
    return max(0, min(pos - WINDOW_LEAD_CHARS, len(text) - budget))


# Amount next to a currency marker: "$1,280", "189 $US", "€94,00", "USD 12".
_CURRENCY = r"(?:US\$|\$US|C\$|A\$|[$€£¥]|USD|EUR|GBP|CAD|AUD|JPY|CHF)"
_AMOUNT = r"\d{1,3}(?:[,.\u00a0\u202f ]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?"
_PRICE_TEXT = re.compile(rf"{_CURRENCY}\s?({_AMOUNT})(?!\d)|(?<![\d.,])({_AMOUNT})\s?{_CURRENCY}")
_HAS_DIGIT = re.compile(r"\d")


def parse_amount(token: str) -> Optional[float]:
    """'1,280' / '1.280,50' / '189' / '94,00' -> float. A lone separator followed
    by exactly 3 digits is a thousands separator, otherwise a decimal point."""
    t = re.sub(r"[\s\u00a0\u202f]", "", token)
    if "," in t and "." in t:
        dec = "," if t.rfind(",") > t.rfind(".") else "."
        t = t.replace("." if dec == "," else ",", "").replace(dec, ".")
    elif "," in t or "." in t:
        sep = "," if "," in t else "."
        parts = t.split(sep)
        t = t.replace(sep, "") if len(parts[-1]) == 3 else "".join(parts[:-1]) + "." + parts[-1]
    try:
        return float(t)
    except ValueError:
        return None


def _price_mentions(soup) -> dict[float, bool]:
    """Every currency amount on the page -> True if any occurrence is outside a
    link. Prices are often split across tags (<span>$</span><span>258</span>),
    so each number is matched in its own element's text, widening to at most 2
    parents while that text stays short (one price chip, not a whole card)."""
    found: dict[float, bool] = {}
    for s in soup.find_all(string=_HAS_DIGIT):
        el = s.parent
        for _ in range(3):
            if el is None:
                break
            txt = " ".join(el.get_text(" ").split())
            if len(txt) > 60:
                break
            amounts = [parse_amount(m.group(1) or m.group(2)) for m in _PRICE_TEXT.finditer(txt)]
            amounts = [a for a in amounts if a is not None]
            if amounts:
                outside = el.name != "a" and el.find_parent("a", href=True) is None
                for a in amounts:
                    found[round(a, 2)] = found.get(round(a, 2), False) or outside
                break
            el = el.parent
    return found


# Selectors use test ids or the readable half of a CSS-module class
# ("BlytrG_metadata"): the hash half changes on every site build.
_MAX_FIELD_CHARS = 40  # a longer "value" is a paragraph, not a field


def _page_field_values(soup, platform: str) -> dict[str, str]:
    if platform == "grailed":  # "Men's US M / EU 48-50 / 2 • Worn"
        for el in soup.select('p[class*="_metadata"]'):
            parts = el.get_text("").split("•")
            if len(parts) == 2 and el.find_parent("a") is None:
                return {"size": re.sub(r"^\s*(?:Wom|M)en['’]s\s+", "", parts[0]), "condition": parts[1]}
    elif platform == "depop":  # "Size 36\"" • "Excellent condition" • brand
        el = soup.select_one('[data-testid="productPrimaryAttributes"]')
        parts = [p.strip() for p in el.get_text("\n").split("\n")] if el else []
        return {
            "size": next((p[5:] for p in parts if p.startswith("Size ")), ""),
            "condition": next((p for p in parts if p == "Brand new" or p.endswith(" condition")), ""),
        }
    elif platform == "poshmark":  # <dt>Size</dt><dd>4 <button>Size Chart</button></dd>
        out = {}
        for row in soup.select(".item-details__row"):
            parts = [s.strip() for s in row.find_all(string=True) if s.strip()]
            if len(parts) >= 2 and parts[0] in ("Size", "Condition"):
                out.setdefault(parts[0].lower(), parts[1])
        return out
    elif platform == "mercari":
        found = {"size": soup.select_one('[data-testid="ItemDetailsSize"]'),
                 "condition": soup.select_one('[data-testid="ItemDetailsCondition"]')}
        return {name: el.get_text(" ") for name, el in found.items() if el is not None}
    return {}


def read_page_fields(soup, platform: str) -> dict[str, str]:
    """The listing's own size and condition fields, or {} where the platform or
    layout isn't covered (then the model's values stand)."""
    values = {k: " ".join(v.split()) for k, v in _page_field_values(soup, platform).items()}
    return {k: v for k, v in values.items() if 0 < len(v) <= _MAX_FIELD_CHARS}


# ── Step 2: build the prompt ─────────────────────────────────────────────────


def build_messages(page_text: str, platform: str) -> list[dict]:
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {
            "role": "user",
            "content": f"Platform: {platform}\nPlatform rules: {get_prompt(platform)}\n\nPAGE:\n{page_text}",
        },
    ]


def prompt_version(platform: str) -> str:
    """Hash of the exact prompt text for this platform (system + platform rules)."""
    digest = hashlib.sha256(f"{SYSTEM_PROMPT}\n{get_prompt(platform)}".encode()).hexdigest()
    return digest[:8]


# ── Step 3: the LLM call ─────────────────────────────────────────────────────


def _field(obj, key, default=None):
    """litellm responses support both obj[key] and obj.key; test mocks use dicts."""
    try:
        return obj[key]
    except (KeyError, TypeError, IndexError):
        return getattr(obj, key, default)


@tracing.observe("llm_call", as_type="generation", capture_input=False, capture_output=False)
async def call_llm(messages: list[dict], *, model: str, api_key: Optional[str], attempt: int = 1,
                   prompt_ver: str = "") -> dict:
    """One completion. Returns content + usage + cost; raises on API errors/timeouts."""
    import litellm  # lazy: not installed in the lint/unit-test CI job

    resp = await asyncio.wait_for(
        litellm.acompletion(
            model=model,
            api_key=api_key,
            messages=messages,
            response_format={"type": "json_object"},
            temperature=0,
        ),
        timeout=LLM_TIMEOUT_S,
    )
    content = _field(_field(_field(resp, "choices")[0], "message"), "content")
    usage = _field(resp, "usage") or {}
    try:
        cost = float(litellm.completion_cost(completion_response=resp) or 0.0)
    except Exception:  # noqa: BLE001 — unknown model price or a mock: report 0, don't fail
        cost = 0.0
    out = {
        "content": content,
        "prompt_tokens": int(_field(usage, "prompt_tokens", 0) or 0),
        "completion_tokens": int(_field(usage, "completion_tokens", 0) or 0),
        "cost_usd": cost,
    }
    tracing.update_generation(
        input=messages, output=content, model=model, version=prompt_ver,
        model_parameters={"temperature": 0, "response_format": "json_object"},
        usage_details={"input": out["prompt_tokens"], "output": out["completion_tokens"]},
        cost_details={"total": cost},
        metadata={"attempt": attempt, "prompt_version": prompt_ver},
    )
    return out


# ── Step 4: parse + validate ─────────────────────────────────────────────────


@tracing.observe("parse_validate", capture_input=False, capture_output=False)
def parse_listing(content) -> tuple[Optional[dict], Optional[str]]:
    """Model reply -> (listing dict, None) or (None, error message)."""
    listing, error = _parse_listing(content)
    tracing.update_span(output={"valid": listing is not None, "error": error, "listing": listing},
                        level="ERROR" if error else None, status_message=error)
    return listing, error


def _parse_listing(content) -> tuple[Optional[dict], Optional[str]]:
    if not isinstance(content, str) or not content.strip():
        return None, "empty reply"
    text = content.strip()
    if text.startswith("```"):  # tolerate a markdown fence around the JSON
        text = text.strip("`").removeprefix("json").strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return None, f"not JSON: {exc.msg}"
    if not isinstance(data, dict):
        return None, f"expected a JSON object, got {type(data).__name__}"
    try:
        listing = LLMListing.model_validate(data)
    except ValidationError as exc:
        errs = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:5])
        return None, f"schema: {errs}"
    out = listing.model_dump()
    if out["currency"]:
        out["currency"] = out["currency"].strip().upper()
    return out, None


# ── Step 5: verify the price against the page ────────────────────────────────


@tracing.observe("check_price", capture_input=False, capture_output=False)
def check_price(listing: dict, page: CleanedPage) -> tuple[dict, Optional[str]]:
    """Keep the model's price only if the page shows it, with a currency marker,
    somewhere outside a link. Returns (listing, verdict); the listing's price is
    set to None unless the verdict is "grounded".

    Why outside a link: related / "more from this seller" cards are links to
    other listings, so a price seen only inside links belongs to another item
    (eval case depop_skynyrd_tee__no_price). Measured on the golden set before
    adopting it: all 27 labeled prices are grounded; both decoy prices the model
    borrowed are not. Distance to the title was tried first and rejected: own
    prices sat up to ~3.7k chars from the title, a decoy 106 chars away.
    """
    price = listing.get("price")
    if price is None:
        return listing, None
    seen = page.price_mentions.get(round(float(price), 2))
    verdict = "grounded" if seen else ("only_in_links" if seen is False else "not_on_page")
    if verdict != "grounded":
        listing = {**listing, "price": None}
    tracing.update_span(input={"price": price}, output={"verdict": verdict},
                        level="WARNING" if verdict != "grounded" else None)
    return listing, verdict


# ── Step 6: size and condition come from the page's own fields ───────────────


@tracing.observe("check_fields", capture_input=False, capture_output=False)
def check_fields(listing: dict, page: CleanedPage) -> tuple[dict, dict]:
    """Page fields win over the model's size and condition. Returns (listing,
    {field: the model's value} for each one replaced).

    check_price can only drop a wrong price: it knows which prices are on the
    page, not which is the right one. Here the right value is known, so replace.
    A listing with no title and price is a blocked page and is left alone.
    """
    if is_empty_listing(listing):
        return listing, {}
    replaced = {k: listing.get(k) for k, v in page.page_fields.items()
                if (listing.get(k) or "").strip().lower() != v.lower()}
    tracing.update_span(input={"page_fields": page.page_fields}, output={"replaced": replaced})
    return {**listing, **{k: page.page_fields[k] for k in replaced}}, replaced


def is_empty_listing(listing: Optional[dict]) -> bool:
    """True when the model found no listing (blocked/error page): no title, no price."""
    return not listing or (listing.get("title") is None and listing.get("price") is None)


# ── Pipeline ─────────────────────────────────────────────────────────────────

# 4xx errors other than 429 (bad key, no credits, bad request) fail the same way
# every time, so retrying them only adds latency. Retry 429, 5xx and timeouts.
_PERMANENT_STATUS = {400, 401, 402, 403, 404}


def _is_transient(exc: Exception) -> bool:
    return getattr(exc, "status_code", None) not in _PERMANENT_STATUS


@tracing.observe("extract_listing", capture_input=False, capture_output=False)
async def extract_listing(html: str, platform: str, *, model: str, api_key: Optional[str]) -> ExtractionResult:
    """Run clean -> prompt -> LLM -> parse, with one retry. Never raises."""
    result = await _extract_listing(html, platform, model=model, api_key=api_key)
    tracing.update_span(
        input={"platform": platform, "html_chars": len(html or ""), "model": model,
               "prompt_version": result.prompt_version},
        output={"listing": result.listing, "schema_valid": result.schema_valid, "error": result.error},
        metadata={"attempts": result.attempts, "retry_reasons": result.retry_reasons,
                  "price_check": result.price_check, "dropped_price": result.dropped_price,
                  "replaced_fields": result.replaced_fields,
                  "first_attempt_valid": result.first_attempt_valid,
                  "prompt_tokens": result.prompt_tokens, "completion_tokens": result.completion_tokens,
                  "cost_usd": result.cost_usd, "latency_s": round(result.latency_s, 3)},
        level="ERROR" if not result.schema_valid else ("WARNING" if result.retry_reasons else None),
    )
    return result


async def _extract_listing(html: str, platform: str, *, model: str, api_key: Optional[str]) -> ExtractionResult:
    started = time.perf_counter()
    result = ExtractionResult(
        listing=None, schema_valid=False, first_attempt_valid=False, attempts=0,
        model=model, prompt_version=prompt_version(platform),
    )
    page = clean(html, platform)
    result.clean = page
    if not page.text:
        result.error = "empty page after cleaning"
        result.latency_s = time.perf_counter() - started
        return result

    messages = build_messages(page.text, platform)
    for attempt in range(1, MAX_ATTEMPTS + 1):
        result.attempts = attempt
        try:
            reply = await call_llm(messages, model=model, api_key=api_key, attempt=attempt,
                                   prompt_ver=result.prompt_version)
        except Exception as exc:  # noqa: BLE001 — API error / timeout: retry once, then give up
            result.error = f"llm call failed: {type(exc).__name__}: {str(exc)[:200]}"
            if not _is_transient(exc):
                break
            result.retry_reasons.append("api_error")
            if attempt < MAX_ATTEMPTS:
                await asyncio.sleep(1.0)
            continue
        result.prompt_tokens += reply["prompt_tokens"]
        result.completion_tokens += reply["completion_tokens"]
        result.cost_usd += reply["cost_usd"]
        result.raw_reply = reply["content"]

        listing, error = parse_listing(reply["content"])
        if listing is not None:
            checked, result.price_check = check_price(listing, page)
            if checked["price"] != listing["price"]:
                result.dropped_price = listing["price"]
                log.warning("[llm-extract] %s: dropped price %s (%s)", platform, listing["price"],
                            result.price_check)
            checked, result.replaced_fields = check_fields(checked, page)
            result.listing, result.schema_valid, result.error = checked, True, None
            result.first_attempt_valid = attempt == 1
            break
        # Repair retry: show the model its invalid reply and the validation error.
        result.error = error
        result.retry_reasons.append("invalid_output")
        messages = messages + [
            {"role": "assistant", "content": str(reply["content"])},
            {"role": "user", "content": f"That reply was invalid ({error}). Return only the corrected JSON object."},
        ]

    result.latency_s = time.perf_counter() - started
    if not result.schema_valid:
        log.warning("[llm-extract] %s failed after %d attempt(s): %s", platform, result.attempts, result.error)
    return result
