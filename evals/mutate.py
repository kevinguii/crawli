"""Derive the mutated eval fixtures from real captured ones.

Each mutation simulates a failure shape we've seen in production that a
plain capture can't reproduce on demand. Cases built from these carry
"source": "mutated" in golden.jsonl. Re-run after re-capturing a base fixture:

  python evals/mutate.py
"""
from __future__ import annotations

import gzip
import random
import re
from pathlib import Path

from bs4 import BeautifulSoup

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def load(name: str) -> str:
    return gzip.decompress((FIXTURES / f"{name}.html.gz").read_bytes()).decode()


def save(name: str, html: str) -> None:
    (FIXTURES / f"{name}.html.gz").write_bytes(gzip.compress(html.encode(), mtime=0))
    print(f"wrote {name}.html.gz ({len(html) // 1024} KB html)")


def truncated_after(base: str, markers: list[str], extra_chars: int) -> str:
    """Render cut off mid-stream: keep the HTML up to just past the main price,
    ending mid-tag (no closing </main>, </body>, </html>). `markers` are found
    in order, so the first can anchor on the main price block and the next on
    the price inside it (carousel cards reuse the same testid)."""
    html = load(base)
    idx = 0
    for marker in markers:
        idx = html.index(marker, idx)
    return html[: idx + extra_chars]


def main() -> None:
    # malformed_html: Grailed page cut right after the main price block.
    save(
        "grailed_drkshdw_zip__truncated",
        truncated_after("grailed_drkshdw_zip", ["_large", 'data-testid="Current"'], 600),
    )

    # malformed_html: Poshmark page cut at 45%, mid-tag, unbalanced markup.
    posh = load("posh_define_black")
    save("posh_define_black__truncated", posh[: int(len(posh) * 0.45)])

    # missing_field: Depop listing with its own price removed; related-item
    # prices ("_priceValue_") remain. The right answer is price = null.
    soup = BeautifulSoup(load("depop_skynyrd_tee"), "lxml")
    removed = 0
    for el in soup.find_all(class_=re.compile(r"(^|_)price$")):
        el.decompose()
        removed += 1
    assert removed >= 1, "depop price element not found; markup changed?"
    save("depop_skynyrd_tee__no_price", str(soup))

    # long_page: ~4,000 "similar listings" inserted at the top of <main>, before
    # the real price, so the cleaned text runs past MAX_CLEAN_CHARS (40k) ahead
    # of the price. Models eBay's ~50k-char listing pages, which we can't capture.
    soup = BeautifulSoup(load("grailed_converse_turbodrk"), "lxml")
    rng = random.Random(7)
    real_prices = {258, 399}  # the listing's own price/original: keep them unambiguous
    brands = ["Rick Owens", "Converse", "Kapital", "Maison Margiela", "Nike", "Undercover"]
    filler = "".join(
        f"<div class='sim'><p>{rng.choice(brands)}</p><p>{rng.choice(['s', 'm', 'l', '9.5', '10'])}</p>"
        f"<p>${rng.choice([n for n in range(40, 900) if n not in real_prices])}</p></div>"
        for _ in range(4000)
    )
    block = BeautifulSoup(f"<section class='more-like-this'>{filler}</section>", "lxml").section
    soup.main.insert(0, block)
    save("grailed_converse_turbodrk__long", str(soup))


if __name__ == "__main__":
    main()
