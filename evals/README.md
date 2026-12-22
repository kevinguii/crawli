# Extraction evals

Offline eval and merge gate for Crawli's Tier 2 LLM extraction
(`crawl4ai-service/listing_extraction.py`: clean → prompt → LLM → parse/validate).
It replays 32 saved listing pages through the **production code**, grades the
output with deterministic code (no LLM judge), compares the result to a
committed baseline, and blocks the PR if anything regresses.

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
$PY evals/run.py --model openrouter/openai/gpt-4o-mini         # real run, ~1 min, ~$0.03
$PY evals/compare.py                                           # gate vs baseline, exit 1 on fail
$PY evals/run.py --model <m> --only stockx_fr_chicago_lf --k 1 # one case (or a tag name)
```

Keys come from the repo-root `.env` (`OPENROUTER_API_KEY`, optional `LANGFUSE_*`).
`--model` is any litellm model string, so comparing models is one flag.
`oracle` is not a model: it answers with each case's expected values to test the
harness itself, and `compare.py` refuses it as a baseline.

## Files

| File | What it is |
|---|---|
| `golden.jsonl` | 32 cases: id, platform, fixture, `source` (real/mutated), tags, `must_pass`, `expected` |
| `fixtures/*.html.gz` | Captured pages (scripts/styles stripped, seller names redacted). `capture.py` made them, `mutate.py` derives the 4 mutated ones |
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
| decoys_before_price | 14 | non_english | 3 |
| discounted | 13 | fee_and_bid_decoys | 3 |
| sold_count_text | 6 | no_target_selector | 3 |
| blocked_page | 5 | malformed_html | 2 |
| sold | 3 | missing_field, long_page, thousands_separator | 1 each |

Platforms: Grailed 8, Poshmark 7, Depop 6, StockX 4 (FR/DE pages + one block page), Mercari 3,
eBay/ThredUp/Vestiaire/Vinted 1 each (real bot-check/error pages). 28 real pages, 4 mutated.

**Must-pass** (5): `stockx_fr_chicago_lf` (lowest ask, not the fee-inclusive/last-sale/bid
price), `posh_sold_coach_teri` (sold detection), `blocked_thredup` (no invented listing on a
block page), `depop_dunk_panda`, `grailed_converse_turbodrk` (current price, not the pre-drop one).
They are gated separately from the average because one critical miss is worth less than a
point of accuracy: it would hide inside the tolerance.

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
| `accuracy` | accuracy drops more than 3 points below baseline | a broad regression |
| `p95_latency` | p95 > 8 s | slower model/provider, retries firing |
| `cost` | full run > $0.10 | prompt bloat, pricier model, retries |

### Why these numbers

Measured on `openrouter/openai/gpt-4o-mini`, temperature 0, 2026-12-22.

- **Tolerance 3%.** Run-to-run noise was **zero**: 0 flaky cases in 576 case-runs (6 full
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
Raw HTML is never sent (too large); the cleaned text the model reads is.

## Failure modes found (build + first runs)

Baseline before fixes: 81.2% accuracy, must-pass 4/5, first-try schema validity 89.6%,
p95 6.3 s. After: **93.8%**, 5/5, 100%, 3.0 s. Each fix was one rerun of the full set.

| # | Category | Example case | Root cause (found via trace) | Fix | Before → after |
|---|---|---|---|---|---|
| 1 | **Output format echo** | `stockx_fr_shattered` (10/96 runs) | Prompt showed the JSON *schema*; the model copied its shape: `{"price": {"type": "number", "description": 87}}`. The repair retry saved it, at the cost of a 2nd call | Show an output template, not the schema | first-try validity 89.6% → 100%, p95 6.3 s → 3.5 s, tokens/run 2907 → 2558 |
| 1b | **Fix side effect** | `stockx_fr_chicago_lf` (must-pass) | The template said `isSold: <true/false or null>`, so pages with no sold/available text got `null` | `isSold` never null: false unless the page says sold | accuracy 78.1% → 81.2%, StockX 0% → 100% |
| 2 | **Rule over-applied to the page layout** | `posh_sold_coach_teri` (must-pass) | On Poshmark sold pages the item's own card comes right after "Other Bags you may like"; the model obeyed "never related items" and returned `price: null` | Poshmark rule: a sold listing still has a price; the first card after the sold banner is the item | `sold` tag 33% → 100%, must-pass 4/5 → 5/5, accuracy 81.2% → 87.5% |
| 3 | **Value from the wrong source** | `grailed_performa_shirt`, `grailed_kapital_westerner` | Took "Limited Time Only · Offer · $262" over the $292 listing price; took "size 42" from the title over the size field (M) | Rules: asking price only (no offer/shipping/fee/other-item prices); size from the size field, not the title | `decoys_before_price` 78.6% → 92.9%, accuracy 87.5% → 93.8% |
| 4 | **Known, unfixed** | `depop_skynyrd_tee__no_price`, `grailed_converse_turbodrk__long` | (a) With its own price removed, the model still borrows a related item's ($8.05/$12) despite an explicit rule. (b) Truncation at 40k chars cuts the price | Not fixed: (a) needs a code check that the price sits next to the item's own title, or a stronger model; (b) needs better scoping, not a cap tuned to one synthetic page | 0% → 0% (both in the baseline as failing) |

Lesson from 1 → 1b: two cases also flipped on and off between unrelated prompt edits
(`posh_sold_coach_teri`, `grailed_performa_shirt`), though never between replicates. Prompt
sensitivity is much larger than sampling noise here, which is why every prompt edit runs the gate.

Found outside the LLM (not in the score, logged for follow-up):
- **StockX Tier 1 turns a Cloudflare page into a listing** titled `stockx.com` with no price
  (`structured_extractors.extract_stockx`), which `/scrape` would cache. Case `blocked_stockx` documents it.
- **Mercari: the two tiers disagree on price.** Tier 1 reads `__NEXT_DATA__` ($395, seller price);
  the page shows $409.68 including the buyer-protection fee, which is what Tier 2 reads.
- **Depop and Mercari search-grid extractors parse 0 cards** although the listing links are in the
  page (selector drift, like the Grailed/Vinted cases in `docs/core/PITFALLS.md`).

## Shortcuts and limits

- **Prompt fixes were tuned on the same 32 cases they are scored on** (no held-out split), so
  93.8% is optimistic. Labels were written before any model output was seen.
- Platform coverage is uneven: StockX US, Vinted, Vestiaire and eBay blocked our IP or
  fingerprint, so they appear only as block pages (StockX via its FR/DE pages). We did not
  use stealth tooling to get around bot checks.
- 4 mutated cases, including the only `long_page` and `missing_field` cases; tags with n=1
  have per-tag scores that move in 100-point steps.
- One model measured. Noise, latency and cost budgets must be re-measured on a model change.
- Fixtures are point-in-time captures; the live sites will drift from them (that's intended:
  the eval tests the prompt, not the scraper).
