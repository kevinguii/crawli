"""Code graders: deterministic checks, no LLM judge.

Every field here has an objectively right answer on the page, so a code
check is cheaper, faster, reproducible, and can't drift the way a judge
model can. Rules:
  - price: exact to the cent. Never fuzzy: $189 vs $204 is the bug we exist to catch.
  - currency, isSold: exact.
  - size: normalized exact against a list of acceptable spellings.
  - title, condition: fuzzy (free text the model may reasonably rephrase).
  - expected null: output must be null (or an empty string).
A run passes only if the output is schema-valid, every graded field matches,
and it stays inside the case's latency and token budget.
"""
from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from typing import Optional

FUZZY_THRESHOLD = 0.8


def _blank(v) -> bool:
    return v is None or (isinstance(v, str) and not v.strip())


def _norm_text(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.lower())
    s = "".join(ch for ch in s if not unicodedata.combining(ch))  # é -> e
    return " ".join(re.findall(r"[a-z0-9]+", s))


def text_similarity(expected: str, got: str) -> float:
    """max(character similarity, share of expected words present in the output).

    The second term accepts reasonable additions ("Rick Owens " prepended by
    the page title) without accepting a different item.
    """
    e, g = _norm_text(expected), _norm_text(got)
    if not e or not g:
        return 0.0
    ratio = SequenceMatcher(None, e, g).ratio()
    e_words, g_words = e.split(), set(g.split())
    recall = sum(w in g_words for w in e_words) / len(e_words)
    return max(ratio, recall)


_SIZE_NOISE = re.compile(r"\b(men'?s|women'?s|size|taille|gr(o|ö)(ss|ß)e|us)\b")


def norm_size(s: str) -> str:
    return re.sub(r"[\s.]+", "", _SIZE_NOISE.sub(" ", s.lower())).replace(",", ".")


def grade_field(name: str, expected, got) -> tuple[bool, str]:
    """Return (ok, detail). detail is a short human-readable reason."""
    if expected is None:
        return _blank(got), "" if _blank(got) else f"expected null, got {got!r}"
    if _blank(got):
        return False, f"expected {expected!r}, got null"

    if name == "price":
        ok = isinstance(got, (int, float)) and abs(float(got) - float(expected)) < 0.005
    elif name == "currency":
        ok = str(got).strip().upper() == str(expected).upper()
    elif name == "isSold":
        ok = got is expected
    elif name == "size":
        ok = norm_size(str(got)) in {norm_size(e) for e in expected}
    elif name in ("title", "condition"):
        options = expected if isinstance(expected, list) else [expected]
        score = max(text_similarity(o, str(got)) for o in options)
        ok = score >= FUZZY_THRESHOLD
        return ok, "" if ok else f"similarity {score:.2f} < {FUZZY_THRESHOLD}: expected {options[0]!r}, got {got!r}"
    else:
        raise ValueError(f"no grader for field {name!r}")
    return ok, "" if ok else f"expected {expected!r}, got {got!r}"


def grade_run(case, result, budget: dict) -> dict:
    """Grade one extraction run of one case.

    `result` is listing_extraction.ExtractionResult; `budget` holds
    max_latency_s and max_total_tokens for this case.
    """
    output: Optional[dict] = result.listing
    failures: list[str] = []
    fields: dict[str, dict] = {}

    if not result.schema_valid:
        failures.append(f"schema invalid: {result.error}")
    graded = case.graded_fields
    for name, expected in graded.items():
        got = output.get(name) if output else None
        ok, detail = grade_field(name, expected, got)
        fields[name] = {"ok": ok, "expected": expected, "got": got}
        if not ok:
            failures.append(f"{name}: {detail}")

    required_present = all(
        output is not None and not _blank(output.get(n)) for n, e in graded.items() if e is not None
    )
    tokens = result.prompt_tokens + result.completion_tokens
    latency_ok = result.latency_s <= budget["max_latency_s"]
    tokens_ok = tokens <= budget["max_total_tokens"]
    if not latency_ok:
        failures.append(f"latency {result.latency_s:.1f}s > budget {budget['max_latency_s']}s")
    if not tokens_ok:
        failures.append(f"tokens {tokens} > budget {budget['max_total_tokens']}")

    return {
        "pass": not failures,
        "schema_valid": result.schema_valid,
        "required_present": required_present,
        "latency_ok": latency_ok,
        "tokens_ok": tokens_ok,
        "fields": fields,
        "failures": failures,
    }
