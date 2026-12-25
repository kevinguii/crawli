# Extraction evals

Offline eval and merge gate for Crawli's Tier 2 LLM extraction
(`crawl4ai-service/listing_extraction.py`: clean → prompt → LLM → parse/validate → check_price → check_fields).
It replays 40 saved listing pages through the **production code**, grades the
output with deterministic code (no LLM judge), compares the result to a
committed baseline, and blocks the PR if anything regresses. A separate
15-page **held-out set** is never tuned on and never gated (see below).

```
golden.jsonl ─► run.py (k=3 per case) ─► results.json ─► compare.py vs baseline.json ─► pass / fail
   fixtures/        │                                         gates.toml
                    └─ Langfuse traces (env "eval"), one per run, linked from results.json
```

## How to run

```bash
cd crawl4ai-service && uv venv --python 3.11 .venv-test && cd ..
uv pip install --python crawl4ai-service/.venv-test/bin/python -r evals/requirements.txt
PY=crawl4ai-service/.venv-test/bin/python

$PY -m pytest -q evals/tests                                   # free: graders, gates, label lint
$PY evals/run.py --model oracle                                # free: whole harness, no LLM
$PY evals/run.py --model openrouter/openai/gpt-4o-mini-2024-07-18         # real run, ~1 min, ~$0.03
$PY evals/compare.py                                           # gate vs baseline, exit 1 on fail
$PY evals/run.py --model <m> --only stockx_fr_chicago_lf --k 1 # one case (or a tag name)
$PY evals/run.py --model <m> --set holdout --out /tmp/ho.json   # held-out set, ~$0.013 (not gated)
```

Keys come from the repo-root `.env` (`OPENROUTER_API_KEY`, optional `LANGFUSE_*`).
`--model` is any litellm model string, so comparing models is one flag.
Use the dated snapshot, not the bare `gpt-4o-mini` alias: the provider can repoint an alias,
which would move the baseline without any change on our side.
`oracle` is not a model: it answers with each case's expected values to test the
harness itself, and `compare.py` refuses it as a baseline.

## Files

| File | What it is |
|---|---|
| `golden.jsonl` | 40 cases: id, platform, fixture, `source` (real/mutated), tags, `must_pass`, `expected` |
| `holdout.jsonl` | 15 held-out cases, same format, `must_pass` always false |
| `fixtures/*.html.gz`, `fixtures/holdout/` | Captured pages (scripts/styles stripped, usernames and seller display names redacted). `capture.py` made them, `mutate.py` derives the 4 mutated ones |
| `golden.py` | Case schema (pydantic) and the closed tag vocabulary |
| `graders.py` | Field graders |
| `run.py` | Runner: k runs per case, aggregates, tags traces, writes `results.json` |
| `compare.py` | Gates + diff; `--update-baseline` |
| `gates.toml` | Every threshold and budget, with the measurement behind it |
| `baseline.json` | Accepted numbers (committed). `results.json` is gitignored; CI uploads it as an artifact |
| `tests/` | Grader and gate unit tests, plus lint that labels are visible to the model and tags are true of the page |

## Cases and tags

A **case** is one saved page plus the properties its extraction must have.
`expected` lists only **required properties**: a field not listed is not graded;
`null` means "must be null". Labels come from what the page *visibly* shows,
cross-checked against its JSON-LD (they disagree on Mercari, see below).

A **tag** describes the *input page* (not the expected output, not the result),
so per-tag scores answer "which kinds of page are we bad at". The vocabulary is
closed (`golden.TAGS`) and `tests/test_golden.py` checks tags against the page
where it can (e.g. `long_page` ⇔ the cleaned text is truncated).

| Tag | n | Tag | n |
|---|---|---|---|
| decoys_before_price | 19 | non_english | 3 |
| discounted | 18 | fee_and_bid_decoys | 3 |
| sold_count_text | 7 | no_target_selector | 4 |
| blocked_page | 5 | malformed_html | 2 |
| conflicting_field | 9 | | |
| sold | 3 | missing_field, long_page, thousands_separator | 1 each |

Platforms: Grailed 12, Poshmark 9, Depop 7, StockX 4 (FR/DE pages + one block page), Mercari 4,
eBay/ThredUp/Vestiaire/Vinted 1 each (real bot-check/error pages). 36 real pages, 4 mutated.

**Must-pass** (5): `stockx_fr_chicago_lf` (lowest ask, not the fee-inclusive/last-sale/bid
price), `posh_sold_coach_teri` (sold detection), `blocked_thredup` (no invented listing on a
block page), `depop_dunk_panda`, `grailed_converse_turbodrk` (current price, not the pre-drop one).
They are gated separately from the average because one critical miss is worth less than a
point of accuracy: it would hide inside the tolerance.

## Held-out set

`holdout.jsonl`: 15 listing pages captured on 2026-12-22 (Depop, Grailed, Poshmark, Mercari,
StockX FR/DE; 3 each), different items from the golden set, labeled from the visible page
**before** any model output was seen. The same label lint runs on it.

Why it exists: every prompt fix was tuned on the 32 golden cases, so the golden score is
optimistic by construction. The held-out set answers "does the gain generalize?".

Rules that keep it honest:
- **Never gated, never baselined.** `compare.py` refuses a held-out run both as a gate input
  and as a baseline. A gate on it would make people tune against it, and then it's a second
  golden set.
- **Never fix a failure found only on it.** Note it; fix it only once a golden case (or a
  new held-out page) shows the same failure. Otherwise its score stops meaning anything.
- Run it before and after a change you expect to generalize, and record both numbers here.

| Run (gpt-4o-mini, k=3) | Golden | Held-out |
|---|---|---|
| Pipeline on `main` (prompt fixes 1–3) | 93.8% | **93.3%** |
| + `check_price` + title-anchored window | 100.0% | 93.3% (0 prices dropped) |

Reading: 93.3% on unseen pages vs 93.8% on the tuning set, so the prompt fixes generalized.
`check_price` dropped no correct price on unseen pages (no false positives), but none of the 15
pages had a borrowed-price trap, so the held-out set can't show it *helps* there: the golden
100% is still optimistic for those two fixes. The one held-out failure was a new instance of
failure mode 3 (row 5 below), left unfixed until a golden case showed it too (2026-12-25).

### Harder cases (2026-12-24)

At 100% the gate could only catch drops, so 8 real pages were added where the seller's title or
description contradicts the marketplace's own field (tag `conflicting_field`). Labels come from the
field and were written before any model output was seen. Golden went 100% → **95.0%** (38/40);
held-out unchanged at 93.3%.

- `grailed_unik_moto` and `depop_levis_560` took the size from a "Size: ..." line in the description.
  Rewording the size rule to forbid exactly that changed nothing (95.0% before and after), so the edit
  was reverted and a code check added instead (next section).
- **Correction (2026-12-25):** this section first said the condition failure (row 5) did not reproduce
  here. It did: `grailed_unik_moto` also returned "Used" (description) for "Worn" (field). It was missed
  because the report prints only the first failure of a case, and size came first.

### Size and condition read by code (2026-12-25)

`check_fields` reads the marketplace's own size and condition fields and uses them instead of the
model's answer. `check_price` can only drop a wrong price; here the right value is known, so it replaces.

| gpt-4o-mini, k=3 | Golden | Held-out |
|---|---|---|
| Before | 95.0% | 93.3% |
| + `check_fields` | **100.0%** | 100.0% |

- Covers Grailed, Depop, Poshmark and Mercari. Where no field is found (other platforms, changed markup,
  an empty field, Poshmark's second sold layout) the model's value stands, so a site redesign brings
  the old behaviour back rather than breaking extraction.
- `test_page_fields_match_labels` checks the reader against every labeled size and condition, with no LLM.
- **The held-out 100% is not independent evidence for this fix**: the reader was written with the
  held-out pages' markup in view, and that test runs on them. Fresh pages are needed to measure
  generalization again. With both sets at 100%, the gate can again only catch drops.

## Model comparison (2026-12-25)

Same prompt and code checks, 40 golden cases, k=3, one flag changed. "Before" is the 2026-12-24 run
without `check_fields`:

| Model | Accuracy | Before | Must-pass | p50 / p95 | Cost/run | Flaky |
|---|---|---|---|---|---|---|
| `openai/gpt-4o-mini-2024-07-18` (current) | **100.0%** | 95.0% | 5/5 | 2.5 / 3.2 s | $0.044 | 0 |
| `google/gemini-2.5-flash-lite` | 97.5% | 92.5% | 5/5 | **1.0 / 1.7 s** | $0.026 | 0 |
| `mistralai/mistral-small-3.2-24b-instruct` | 90.0% | 77.5% | 4/5 | 3.6 / 8.4 s | $0.033 | 3 |
| `openai/gpt-4.1-nano` | 87.5% | 68.3% | 5/5 | 1.4 / 2.5 s | $0.026 | 0 |

Decision: keep gpt-4o-mini. Gemini is ~2.4x faster and ~41% cheaper but one case worse
(`depop_frampton_tee`: a different title from the page), which the gate would block. The check narrowed
every gap: work moved from the model to code makes the model choice matter less. Caveats: the prompt was
tuned on gpt-4o-mini, and some misses are strict grading or latency/token budgets set for it.

## Graders (why no LLM judge)

Every graded field has one objectively right answer on the page, so code is
cheaper, deterministic, and can't drift or be talked into a wrong answer.

- `price`: exact to the cent. **Never fuzzy**: $189 vs $204 is the bug the eval exists for.
- `currency`, `isSold`: exact. `size`: normalized exact against a list of accepted spellings.
- `title`, `condition`: fuzzy, `max(character similarity, share of expected words present) >= 0.8`.
- A run also fails if it is schema-invalid, or over the case's latency or token budget.
- A case **passes** if most of its k=3 runs pass (used by the must-pass gate and the flip list).
  **Accuracy** = mean pass rate over all runs = expected **pass@1**, the right number because
  production makes one call per page; it is also more sensitive than the majority score, which
  hides flaky cases. The report also prints **pass^k** (all k runs pass: reliability) and
  **pass@k** (any run passes: optimistic, production gets no second chance at a wrong-but-valid
  answer). Neither is gated. With zero measured noise all of them currently coincide.

## What each gate means

| Gate | Fails when | Typical cause |
|---|---|---|
| `valid_run` | any API error, or an oracle run | key/quota/outage: not a model result, fix infra and rerun |
| `schema_validity` | any run ends without valid JSON (after the repair retry) | prompt/format change, model swap |
| `must_pass` | a must-pass case flips pass → fail | a change broke a critical behaviour |
| `accuracy` | accuracy drops more than 2 points below baseline | a broad regression |
| `p95_latency` | p95 > 8 s | slower model/provider, retries firing |
| `cost` | full run > $0.10 | prompt bloat, pricier model, retries |

### Why these numbers

Measured on `openrouter/openai/gpt-4o-mini`, temperature 0, 2026-12-22.
Re-run on the pinned snapshot `openrouter/openai/gpt-4o-mini-2024-07-18` on 2026-12-23: 100%, must-pass 5/5,
0 flaky in 192 case-runs, p95 3.4 s. That is now the baseline and CI's `EVAL_MODEL`.

- **Tolerance 2%** (3% until the set grew from 32 to 40 cases: one whole case is now 2.5%, so 3% would
  have let it through; 2% allows 2 noise flips, 1.7%). The original 3% reasoning: Run-to-run noise was **zero**: 0 flaky cases in 576 case-runs (6 full
  runs × k=3 × 32 cases), and 0 pass/fail differences between two separate runs of the same
  prompt (the model's wording differed in 5/96 outputs; fuzzy grading absorbs that). Zero in
  576 trials bounds the per-run flip rate at ~0.5% (95%, rule of three), i.e. ≤ ~0.5 noise
  flips per 96-run eval, each worth 1.04 points. 3% tolerates 2 noise flips (2.1%) but not a
  whole case failing all 3 runs (3.125%): with noise this low, that is a real regression, so
  it must either be fixed or accepted explicitly in the baseline.
- **Budgets** are ~3× what was observed: p95 2.6–3.0 s → 8 s; $0.031–0.037/run → $0.10;
  max single run 5.3 s (7.4 s with a retry) → 15 s; tokens up to 19.7k (the 40k-char cap on
  a dense page) → 24k. Loose enough not to flake, tight enough to catch a 3× blowup.
- Re-measure (and re-justify here) when the model or provider changes: noise is a property
  of the model, not of the harness.

## Updating the baseline

When a PR changes behaviour on purpose (better prompt, new model, new cases):

```bash
$PY evals/run.py --model "$EVAL_MODEL"
$PY evals/compare.py                    # read what moved
$PY evals/compare.py --update-baseline  # refuses oracle runs, API errors, failing must-pass cases
git add evals/baseline.json             # same PR as the change
```

The reviewer approves the new numbers in the `baseline.json` diff. A new golden case
changes `golden_sha256`, which compare flags as "golden set differs": update the
baseline in that PR too.

## Debugging a red gate

1. **Which gate?** The table at the top of the report (CI: job summary / log).
   `valid_run` red means infrastructure, stop there.
2. **Which cases flipped?** "Cases that flipped pass -> fail" lists each with its tags,
   how many of k runs failed, the first grader failure (`price: expected 189, got 204`) and
   a **trace link**.
3. **Which kind of input?** Per-tag changes: one tag at -100% means one page shape broke;
   everything down a little means a broad change. "prompt changed for: stockx" says which
   prompt hash moved.
4. **Open the trace** of one failing case. The tree is `eval_case → fetch, extract_listing →
   clean → llm_call → parse_validate`: `clean` shows scope/truncation and a preview, `llm_call`
   shows the exact prompt and page text the model saw, its raw reply, tokens, cost, attempt
   and prompt version; `parse_validate` is red if the reply was invalid. Filter Langfuse by
   environment `eval`, session = `run_id`, or the `eval_pass` score = 0.
5. Decide: fix the change, or (if the new behaviour is right) fix the labels/baseline in the PR.

Worked example (deliberate break, 2026-12-22): changing the StockX rule to "the price the
buyer actually pays, including platform fees" turned the gate red on `must_pass`
(`stockx_fr_chicago_lf`) and `accuracy` (93.8% → 84.4%); per-tag showed `fee_and_bid_decoys`
and `non_english` at -100% (all three StockX cases); the trace showed the model reading
`189 $US | 204 $US, frais de plateforme inclus` and correctly following the new rule to 204.
Verdict: the prompt change, not the model, so revert (or change the spec and labels on purpose).

## Tracing

`crawl4ai-service/tracing.py` wraps Langfuse `@observe`. It is a no-op unless
`LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` are set and the package is installed,
decided per call (the sidecar loads `.env` after its imports). Production traces
`scrape` / `refresh_price` → `fetch` → `extract_listing` → …; eval runs are tagged
`environment=eval`, `session_id=run_id`, tags `eval`, `run:<id>`, `case:<id>`, `model:<m>`,
metadata `run_id, case_id, git_sha, prompt_version, replicate`, version = prompt hash, and get
an `eval_pass` score. `results.json` stores each run's `trace_id` and `trace_url`.
Raw HTML is never sent (too large); the cleaned text the model reads is. A `check_price` span
records the price verdict; `results.json` stores it per run (`price_check`, `dropped_price`) and
the summary counts drops (`prices_dropped`). A `check_fields` span does the same for size and
condition (`replaced_fields`: the model's value where the page field replaced it, including spelling-only differences).

## Failure modes found (build + first runs)

Baseline before fixes: 81.2% accuracy, must-pass 4/5, first-try schema validity 89.6%,
p95 6.3 s. After prompt fixes 1–3: 93.8%, 5/5, 100%, 3.0 s. After the code fixes in row 4:
**100%** (held-out: 93.3%). Each fix was one rerun of the full set.

| # | Category | Example case | Root cause (found via trace) | Fix | Before → after |
|---|---|---|---|---|---|
| 1 | **Output format echo** | `stockx_fr_shattered` (10/96 runs) | Prompt showed the JSON *schema*; the model copied its shape: `{"price": {"type": "number", "description": 87}}`. The repair retry saved it, at the cost of a 2nd call | Show an output template, not the schema | first-try validity 89.6% → 100%, p95 6.3 s → 3.5 s, tokens/run 2907 → 2558 |
| 1b | **Fix side effect** | `stockx_fr_chicago_lf` (must-pass) | The template said `isSold: <true/false or null>`, so pages with no sold/available text got `null` | `isSold` never null: false unless the page says sold | accuracy 78.1% → 81.2%, StockX 0% → 100% |
| 2 | **Rule over-applied to the page layout** | `posh_sold_coach_teri` (must-pass) | On Poshmark sold pages the item's own card comes right after "Other Bags you may like"; the model obeyed "never related items" and returned `price: null` | Poshmark rule: a sold listing still has a price; the first card after the sold banner is the item | `sold` tag 33% → 100%, must-pass 4/5 → 5/5, accuracy 81.2% → 87.5% |
| 3 | **Value from the wrong source** | `grailed_performa_shirt`, `grailed_kapital_westerner` | Took "Limited Time Only · Offer · $262" over the $292 listing price; took "size 42" from the title over the size field (M) | Rules: asking price only (no offer/shipping/fee/other-item prices); size from the size field, not the title | `decoys_before_price` 78.6% → 92.9%, accuracy 87.5% → 93.8% |
| 4a | **Prompt rule ignored: borrowed price** | `depop_skynyrd_tee__no_price` | With its own price removed, the model still returned a related item's ($8.05 / $12) despite an explicit rule. Prompting harder wasn't going to fix it | Code check after the model (`check_price`): keep a price only if the page shows it with a currency marker **outside a link**; related-item cards are links to other listings. Measured first: 27/27 labeled prices grounded, both decoys not. A distance-to-title rule was measured and rejected (own prices up to ~3.7k chars from the title, a decoy 106 chars away) | 0% → 100%; 0 correct prices dropped on golden or held-out |
| 4b | **Price cut off on a long page** | `grailed_converse_turbodrk__long` | 4,000 recommendation cards ahead of the listing pushed its price past the 40k-char cut | Window starts 1k chars before the listing's title (`<h1>`, else the page `<title>`), not at the page top. Only pages over the cap change: the other 31 get byte-identical input | 0% → 100% |
| 5 | **Value from the wrong source (again)** | `ho_grailed_arcteryx_softshell` (held-out) | Condition taken from the seller description ("good used") over the condition field ("Gently Used"): row 3's failure on a field row 3's rule doesn't cover | Left unfixed until a golden case showed it (`grailed_unik_moto`), then fixed in code with the size failures: `check_fields` | 0% → 100% |

Lesson from 1 → 1b: two cases also flipped on and off between unrelated prompt edits
(`posh_sold_coach_teri`, `grailed_performa_shirt`), though never between replicates. Prompt
sensitivity is much larger than sampling noise here, which is why every prompt edit runs the gate.

Found outside the LLM (not in the score), all fixed 2026-12-22 with unit tests:
- **StockX Tier 1 turned a Cloudflare page into a listing** titled `stockx.com`, which `/scrape`
  would cache. Now: no Ask and no `og:image` means not a product page, so it returns None and the
  LLM tier handles it (it returns all-null on block pages, case `blocked_stockx`).
- **Mercari tiers disagreed on price.** Tier 1 read `__NEXT_DATA__.price` (seller amount); the page
  and the search card show `allInPrice` (+ buyer-protection fee), 3 of 3 live items. A watchlist
  refresh through Tier 1 read as a price drop that never happened. Tier 1 now reads `allInPrice`.
- **Depop search grid parsed 0 of 24 cards**: markup rotated to `data-product-card*`
  attributes (now the anchor, with the old class selectors as fallback). **Mercari's grid was not
  broken**: one capture got Mercari's own "0 results" page; 3 reruns returned 28 cards.
- **Fixture redaction missed usernames** in relative profile links (`/<user>/`), review authors,
  `@handles` in text and Mercari seller display names: 24 distinct names in 10 golden fixtures already
  on `main`. `capture.minimize` now catches all four (tested); every fixture was re-redacted.
- **...and that redaction still missed Depop product links**, whose slug starts with the seller's
  username. Found 2026-12-24 by scanning raw fixtures instead of re-running the redactor. Slugs are now
  replaced, and `test_no_seller_usernames_in_product_links` checks the raw files.

## Shortcuts and limits

- **Fixes were tuned on the same 32 cases they are scored on**, so the golden 100% is optimistic;
  the held-out set (93.3% before `check_fields`, which was built with those pages in view) is the honest number. It is small (15 pages, n≈3 per platform).
  Labels were written before any model output was seen, on both sets.
- Platform coverage is uneven: StockX US, Vinted, Vestiaire and eBay blocked our IP or
  fingerprint, so they appear only as block pages (StockX via its FR/DE pages). We did not
  use stealth tooling to get around bot checks.
- 4 mutated cases, including the only `long_page` and `missing_field` cases; tags with n=1
  have per-tag scores that move in 100-point steps.
- Four models compared, but noise, latency and cost budgets are set for gpt-4o-mini only and must be re-measured on a model change.
- Fixtures are point-in-time captures; the live sites will drift from them (that's intended:
  the eval tests the prompt, not the scraper).
