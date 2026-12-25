"""Run the golden set through the production extraction pipeline.

  python evals/run.py --model openrouter/openai/gpt-4o-mini-2024-07-18          # all cases, k=3
  python evals/run.py --model ollama/qwen2.5:3b --concurrency 1
  python evals/run.py --model oracle                                # no LLM: harness self-test
  python evals/run.py --model <m> --only stockx_fr_chicago_lf --k 1 # one case

Each case is run k times (default 3) because the model is not deterministic,
even at temperature 0. The spread between the k replicates is what the
accuracy tolerance in gates.toml is set from.

Model and key: --model is any litellm model string. litellm reads the
provider's usual key variable (OPENROUTER_API_KEY, OPENAI_API_KEY, ...) from the
environment, the repo-root .env or crawl4ai-service/.env; --api-key-env names a different variable
(CI uses EVAL_LLM_API_KEY).

"oracle" is not a model: it answers every case with its expected values
(plus optional noise), to exercise everything except the LLM. compare.py
refuses an oracle run as a baseline.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import random
import statistics
import subprocess
import sys
import time
import tomllib
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

EVALS_DIR = Path(__file__).resolve().parent
REPO = EVALS_DIR.parent
sys.path.insert(0, str(REPO / "crawl4ai-service"))
sys.path.insert(0, str(EVALS_DIR))

import listing_extraction as le  # noqa: E402  (production code under test)
import tracing  # noqa: E402
from golden import SETS, load_cases  # noqa: E402
from graders import grade_run  # noqa: E402

RATE_LIMIT_BACKOFF_S = (10, 30, 60)


def load_gates() -> dict:
    return tomllib.loads((EVALS_DIR / "gates.toml").read_text())


def git_sha() -> str:
    try:
        sha = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=REPO, text=True).strip()
        dirty = subprocess.check_output(["git", "status", "--porcelain", "--", "crawl4ai-service", "evals/golden.jsonl"],
                                        cwd=REPO, text=True).strip()
        return sha + ("-dirty" if dirty else "")
    except Exception:  # noqa: BLE001
        return os.environ.get("GITHUB_SHA", "unknown")[:12]


def percentile(values: list[float], q: float) -> float:
    """Nearest-rank percentile: the smallest value with at least q% of values <= it."""
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[max(0, math.ceil(q / 100 * len(ordered)) - 1)]


# ── oracle (no-LLM self-test) ────────────────────────────────────────────────


def install_oracle(cases_by_platform_text: dict, noise: float, seed: int) -> None:
    """Replace call_llm with one that returns each case's expected values."""
    rng = random.Random(seed)

    async def fake_call_llm(messages, *, model, api_key, **_):
        page = messages[1]["content"]
        case = cases_by_platform_text[page]
        out = {}
        for name, exp in case.graded_fields.items():
            out[name] = exp[0] if isinstance(exp, list) else exp
        if noise and out.get("price") is not None and rng.random() < noise:
            out["price"] = round(out["price"] * 1.1, 2)  # a plausible wrong answer
        await asyncio.sleep(rng.uniform(0.01, 0.05))
        return {"content": json.dumps(out), "prompt_tokens": len(page) // 4,
                "completion_tokens": 40, "cost_usd": 0.0}

    le.call_llm = fake_call_llm


# ── running ──────────────────────────────────────────────────────────────────


def is_api_error(result) -> bool:
    return result.listing is None and (result.error or "").startswith("llm call failed")


@tracing.observe("fetch", capture_input=False, capture_output=False)
def fetch_fixture(case) -> str:
    """The eval's 'fetch' step: load the saved page instead of rendering it."""
    html = case.html()
    tracing.update_span(input={"fixture": case.fixture, "source_url": case.source_url},
                        output={"html_chars": len(html)})
    return html


@tracing.observe("eval_case", capture_input=False, capture_output=False)
async def eval_case(case, model: str, api_key):
    """Root span of one eval run of one case: fetch (fixture) -> extract_listing."""
    tracing.update_span(input={"case_id": case.id, "platform": case.platform, "tags": case.tags,
                               "expected": case.graded_fields})
    html = fetch_fixture(case)
    for backoff in (*RATE_LIMIT_BACKOFF_S, None):
        result = await le.extract_listing(html, case.platform, model=model, api_key=api_key)
        rate_limited = is_api_error(result) and ("RateLimit" in result.error or "429" in result.error)
        if not rate_limited or backoff is None:
            break
        print(f"  rate limited on {case.id}; retrying in {backoff}s", file=sys.stderr)
        await asyncio.sleep(backoff)
    tracing.update_span(output={"listing": result.listing, "error": result.error})
    result.trace_id = tracing.current_trace_id()
    return result


async def run_once(case, replicate: int, model: str, api_key, sem: asyncio.Semaphore, ctx: dict):
    """One run, tagged so eval traces are separable from prod and linkable from results.json."""
    async with sem:
        with tracing.trace_attributes(
            environment="eval",
            session_id=ctx["run_id"],
            trace_name=f"eval:{case.id}",
            version=le.prompt_version(case.platform),
            tags=["eval", f"run:{ctx['run_id']}", f"case:{case.id}", f"model:{model}"],
            metadata={"run_id": ctx["run_id"], "case_id": case.id, "git_sha": ctx["git_sha"],
                      "prompt_version": le.prompt_version(case.platform), "replicate": str(replicate)},
        ):
            return await eval_case(case, model, api_key)


async def run_all(cases, *, model, api_key, k, concurrency, ctx):
    sem = asyncio.Semaphore(concurrency)
    jobs = [(case, i) for i in range(k) for case in cases]  # replicate-major: spreads each case over time
    done = 0

    async def job(case, i):
        nonlocal done
        res = await run_once(case, i, model, api_key, sem, ctx)
        done += 1
        if done % 10 == 0 or done == len(jobs):  # plain lines: readable in CI logs too
            print(f"  {done}/{len(jobs)} runs", file=sys.stderr, flush=True)
        return case.id, i, res

    return await asyncio.gather(*(job(c, i) for c, i in jobs))


# ── aggregation ──────────────────────────────────────────────────────────────


def summarize(cases, raw, *, gates, k, model, run_id, oracle, sha, case_set="golden") -> dict:
    per_case_budget = gates["per_case"]
    case_by_id = {c.id: c for c in cases}
    runs = defaultdict(lambda: [None] * k)
    for case_id, i, res in raw:
        case = case_by_id[case_id]
        budget = {**per_case_budget, **case.budget}
        grade = grade_run(case, res, budget)
        runs[case_id][i] = {
            "pass": grade["pass"],
            "failures": grade["failures"],
            "schema_valid": res.schema_valid,
            "first_attempt_valid": res.first_attempt_valid,
            "required_present": grade["required_present"],
            "api_error": is_api_error(res),
            "output": res.listing,
            "raw_reply": (res.raw_reply or "")[:2000] if not grade["pass"] else None,
            "error": res.error,
            "attempts": res.attempts,
            "retry_reasons": res.retry_reasons,
            "latency_s": round(res.latency_s, 3),
            "prompt_tokens": res.prompt_tokens,
            "completion_tokens": res.completion_tokens,
            "cost_usd": res.cost_usd,
            "clean_chars": res.clean.raw_chars if res.clean else 0,
            "clean_truncated": res.clean.truncated if res.clean else False,
            "scope": res.clean.scope if res.clean else None,
            "prompt_version": res.prompt_version,
            "price_check": res.price_check,
            "dropped_price": res.dropped_price,
            "replaced_fields": res.replaced_fields,
            "trace_id": res.trace_id,
            "trace_url": tracing.trace_url(res.trace_id),
        }
        # Score the trace with the grader's verdict: filter failing traces in Langfuse.
        tracing.score(res.trace_id, "eval_pass", 1.0 if grade["pass"] else 0.0,
                      comment="; ".join(grade["failures"])[:500] or None)

    case_results = {}
    for case in cases:
        rs = runs[case.id]
        passes = sum(r["pass"] for r in rs)
        case_results[case.id] = {
            "pass": passes * 2 > k,          # majority of k runs
            "pass_rate": round(passes / k, 4),
            "flaky": 0 < passes < k,
            "must_pass": case.must_pass,
            "platform": case.platform,
            "tags": case.tags,
            "runs": rs,
        }

    all_runs = [r for c in case_results.values() for r in c["runs"]]
    valid_runs = [r for r in all_runs if not r["api_error"]]

    def accuracy(ids):
        return round(statistics.fmean(case_results[i]["pass_rate"] for i in ids), 4) if ids else None

    per_tag, per_platform = defaultdict(list), defaultdict(list)
    for case in cases:
        for t in case.tags:
            per_tag[t].append(case.id)
        per_platform[case.platform].append(case.id)

    replicate_scores = [
        round(statistics.fmean(case_results[c.id]["runs"][i]["pass"] for c in cases), 4) for i in range(k)
    ]
    latencies = [r["latency_s"] for r in valid_runs]
    must = [c for c in cases if c.must_pass]
    prompt_tokens = sum(r["prompt_tokens"] for r in all_runs)
    completion_tokens = sum(r["completion_tokens"] for r in all_runs)

    return {
        "meta": {
            "run_id": run_id,
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "git_sha": sha,
            "tracing": tracing.enabled(),
            "model": model,
            "oracle": oracle,
            "k": k,
            "set": case_set,
            "n_cases": len(cases),
            "golden_sha256": hashlib.sha256(SETS[case_set].read_bytes()).hexdigest()[:12],
            "prompt_versions": {c.platform: le.prompt_version(c.platform) for c in cases},
        },
        "summary": {
            "accuracy": accuracy([c.id for c in cases]),
            "accuracy_majority": round(statistics.fmean(r["pass"] for r in case_results.values()), 4),
            # Informational, not gated. accuracy = expected pass@1 (production makes one call per page).
            # pass^k: case passes all k runs (reliability). pass@k: at least one of k (optimistic).
            "pass_pow_k": round(statistics.fmean(r["pass_rate"] == 1 for r in case_results.values()), 4),
            "pass_at_k": round(statistics.fmean(r["pass_rate"] > 0 for r in case_results.values()), 4),
            "schema_validity": round(statistics.fmean(r["schema_valid"] for r in valid_runs), 4) if valid_runs else 0.0,
            "first_attempt_validity": round(statistics.fmean(r["first_attempt_valid"] for r in valid_runs), 4)
            if valid_runs else 0.0,
            "must_pass": {
                "passed": sum(case_results[c.id]["pass"] for c in must),
                "total": len(must),
                "failed": [c.id for c in must if not case_results[c.id]["pass"]],
            },
            "latency_s": {"p50": percentile(latencies, 50), "p95": percentile(latencies, 95),
                          "max": max(latencies, default=0.0)},
            "tokens": {"prompt": prompt_tokens, "completion": completion_tokens,
                       "mean_per_run": round((prompt_tokens + completion_tokens) / max(1, len(all_runs)))},
            "cost_usd": round(sum(r["cost_usd"] for r in all_runs), 6),
            # Prices check_price dropped to null, by verdict (model said X, page doesn't support X).
            "prices_dropped": {v: sum(r["price_check"] == v for r in all_runs) for v in ("only_in_links", "not_on_page")},
            "runs": len(all_runs),
            "api_errors": len(all_runs) - len(valid_runs),
            "noise": {
                # Standard deviation of `accuracy` itself if we reran the whole eval:
                # each case's pass rate p is a mean of k coin flips with variance
                # p(1-p)/k; accuracy averages N of them. Basis for accuracy_tolerance.
                "accuracy_std": round(
                    math.sqrt(sum(r["pass_rate"] * (1 - r["pass_rate"]) / k for r in case_results.values()))
                    / len(case_results), 4),
                "replicate_scores": replicate_scores,
                "spread": round(max(replicate_scores) - min(replicate_scores), 4),
                "flaky_cases": [cid for cid, r in case_results.items() if r["flaky"]],
            },
        },
        "per_tag": {t: {"accuracy": accuracy(ids), "n_cases": len(ids)} for t, ids in sorted(per_tag.items())},
        "per_platform": {p: {"accuracy": accuracy(ids), "n_cases": len(ids)} for p, ids in sorted(per_platform.items())},
        "cases": case_results,
    }


def print_report(res: dict) -> None:
    s, m = res["summary"], res["meta"]
    print(f"\nset={m['set']} model={m['model']} k={m['k']} cases={m['n_cases']} git={m['git_sha']} run_id={m['run_id']}")
    print(f"accuracy {s['accuracy']:.1%} (majority {s['accuracy_majority']:.1%}, "
          f"pass^{m['k']} {s['pass_pow_k']:.1%}, pass@{m['k']} {s['pass_at_k']:.1%})   "
          f"schema valid {s['schema_validity']:.1%} (first try {s['first_attempt_validity']:.1%})   "
          f"must-pass {s['must_pass']['passed']}/{s['must_pass']['total']}")
    print(f"latency p50 {s['latency_s']['p50']:.2f}s p95 {s['latency_s']['p95']:.2f}s   "
          f"tokens {s['tokens']['prompt']}+{s['tokens']['completion']} (~{s['tokens']['mean_per_run']}/run)   "
          f"cost ${s['cost_usd']:.4f}   api errors {s['api_errors']}/{s['runs']}")
    n = s["noise"]
    print(f"noise: replicate scores {n['replicate_scores']} spread {n['spread']:.1%}   "
          f"accuracy std {n['accuracy_std']:.1%}   flaky {len(n['flaky_cases'])}")
    d = s.get("prices_dropped", {})
    print(f"check_price dropped: {d.get('only_in_links', 0)} only-in-links, {d.get('not_on_page', 0)} not-on-page")
    print("\nper tag:")
    for t, v in res["per_tag"].items():
        print(f"  {t:<22} {v['accuracy']:>7.1%}  (n={v['n_cases']})")
    failing = [(cid, c) for cid, c in res["cases"].items() if c["pass_rate"] < 1]
    if failing:
        print("\nnot passing every run:")
        for cid, c in failing:
            first = next((r["failures"][0] for r in c["runs"] if r["failures"]), "")
            flag = " MUST-PASS" if c["must_pass"] else ""
            print(f"  {cid:<34} {c['pass_rate']:.0%}{flag}  {first[:90]}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", required=True, help="litellm model string, or 'oracle'")
    ap.add_argument("--k", type=int, default=3, help="runs per case (default 3)")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--set", dest="case_set", choices=sorted(SETS), default="golden",
                    help="golden (gated, default) or holdout (never tuned on, never gated)")
    ap.add_argument("--only", nargs="*", help="case ids or tags to run")
    ap.add_argument("--api-key-env", help="env var holding the API key (default: litellm's provider default)")
    ap.add_argument("--oracle-noise", type=float, default=0.0, help="oracle only: chance a price is wrong")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", default=str(EVALS_DIR / "results.json"))
    args = ap.parse_args(argv)

    try:
        from dotenv import load_dotenv
        load_dotenv(REPO / ".env")                          # keys (OPENROUTER_API_KEY, LANGFUSE_*)
        load_dotenv(REPO / "crawl4ai-service" / ".env")     # sidecar's own; never overrides the above
    except ImportError:
        pass

    cases = load_cases(SETS[args.case_set])
    if args.only:
        cases = [c for c in cases if c.id in args.only or set(c.tags) & set(args.only)]
        if not cases:
            print(f"no cases match {args.only}", file=sys.stderr)
            return 2

    oracle = args.model == "oracle"
    api_key = None
    if oracle:
        by_text = {le.build_messages(le.clean(c.html(), c.platform).text, c.platform)[1]["content"]: c for c in cases}
        install_oracle(by_text, args.oracle_noise, args.seed)
    elif args.api_key_env:
        api_key = os.environ.get(args.api_key_env, "").strip()
        if not api_key:
            print(f"::error::{args.api_key_env} is empty: no API key, cannot run the eval", file=sys.stderr)
            return 2

    run_id = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:6]}"
    sha = git_sha()
    print(f"running {len(cases)} cases x k={args.k} on {args.model} (run_id {run_id}, "
          f"tracing {'on' if tracing.enabled() else 'off'})", file=sys.stderr)
    started = time.perf_counter()
    raw = asyncio.run(run_all(cases, model=args.model, api_key=api_key, k=args.k, concurrency=args.concurrency,
                              ctx={"run_id": run_id, "git_sha": sha}))
    res = summarize(cases, raw, gates=load_gates(), k=args.k, model=args.model, run_id=run_id, oracle=oracle,
                    sha=sha, case_set=args.case_set)
    tracing.flush()  # short-lived process: send buffered spans before exit
    res["meta"]["wall_time_s"] = round(time.perf_counter() - started, 1)

    Path(args.out).write_text(json.dumps(res, indent=1, ensure_ascii=False) + "\n")
    print_report(res)
    print(f"\nwrote {args.out} ({res['meta']['wall_time_s']}s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
