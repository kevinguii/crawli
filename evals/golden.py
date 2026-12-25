"""Load and validate the golden set (evals/golden.jsonl).

One line per case:
  id          unique, also the fixture's file name
  platform    selects the platform prompt + target_elements, as in production
  fixture     gzipped HTML captured by capture.py (or derived by mutate.py)
  source      "real" (captured page) | "mutated" (real page, deliberately damaged)
  tags        properties of the INPUT page (not of the expected output, not of
              the result), so per-tag scores say which kinds of page we're bad at
  must_pass   critical case: a pass -> fail flip blocks the merge on its own,
              whatever the average does
  expected    REQUIRED PROPERTIES only. A field listed here is graded; a field
              left out is not. null means "must be null" (e.g. block pages).
              title/condition: string or list of acceptable strings (fuzzy).
              size: list of acceptable values (normalized exact match).
              price: number, exact to the cent. currency/isSold: exact.
"""
from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, field_validator

EVALS_DIR = Path(__file__).resolve().parent
GOLDEN_PATH = EVALS_DIR / "golden.jsonl"
# Held-out set: same format, never used to tune prompts or code, never gated
# (a gate on it would pull it into the tuning loop). Run on purpose, e.g.
# before and after a change, to check that a golden-set gain generalizes.
HOLDOUT_PATH = EVALS_DIR / "holdout.jsonl"
SETS = {"golden": GOLDEN_PATH, "holdout": HOLDOUT_PATH}

# Closed vocabulary: a new tag has to be added here on purpose, so typos
# ("decoy_price") can't silently create a new one-case tag.
TAGS = {
    "blocked_page",          # bot check / error page: there is no listing
    "conflicting_field",     # title/description states another size or condition than the listing's field
    "decoys_before_price",   # other items' prices appear before the listing's own price
    "discounted",            # an original / pre-drop price is shown next to the current one
    "fee_and_bid_decoys",    # fee-inclusive, last-sale and bid prices next to the ask (StockX)
    "long_page",             # cleaned text longer than the truncation limit
    "malformed_html",        # HTML cut off mid-tag / unbalanced
    "missing_field",         # a graded field is absent from the page (expected null)
    "no_target_selector",    # no target_elements for the platform: whole <body> sent
    "non_english",           # page language is not English
    "sold",                  # the listing itself is sold
    "sold_count_text",       # "N sold" seller counter on an active listing
    "thousands_separator",   # price written with a thousands separator ("$1,280")
}

TextSpec = Optional[Union[str, list[str]]]


class Expected(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: TextSpec = None
    price: Optional[float] = None
    currency: Optional[str] = None
    isSold: Optional[bool] = None
    size: Optional[list[str]] = None
    condition: TextSpec = None


class GoldenCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    platform: str
    fixture: str
    source: Literal["real", "mutated"]
    source_url: str
    tags: list[str]
    must_pass: bool = False
    expected: Expected
    notes: str = ""
    budget: dict[str, float] = {}  # per-case overrides of gates.toml [per_case]

    @field_validator("tags")
    @classmethod
    def _known_tags(cls, tags: list[str]) -> list[str]:
        unknown = set(tags) - TAGS
        if unknown:
            raise ValueError(f"unknown tag(s) {sorted(unknown)}; add to golden.TAGS on purpose")
        return tags

    @property
    def graded_fields(self) -> dict:
        """Only the fields the case lists (explicit nulls included)."""
        return self.expected.model_dump(exclude_unset=True)

    def html(self) -> str:
        return gzip.decompress((EVALS_DIR / self.fixture).read_bytes()).decode()


def load_cases(path: Path = GOLDEN_PATH) -> list[GoldenCase]:
    cases = []
    for n, line in enumerate(path.read_text().splitlines(), 1):
        if line.strip():
            try:
                cases.append(GoldenCase.model_validate(json.loads(line)))
            except Exception as exc:
                raise ValueError(f"{path.name}:{n}: {exc}") from exc
    ids = [c.id for c in cases]
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes:
        raise ValueError(f"duplicate case ids: {sorted(dupes)}")
    return cases
