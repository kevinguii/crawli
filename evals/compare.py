"""Compare an eval run against the committed baseline and apply the gates.

  python evals/compare.py                     # results.json vs baseline.json, exit 1 if a gate fails
  python evals/compare.py --update-baseline   # accept results.json as the new baseline

Gates (thresholds in gates.toml):
  valid_run       no API errors and not an oracle run. A key/quota/outage
                  problem is reported as such, never as a model regression.
  schema_validity every run produced schema-valid JSON (after the repair retry).
  must_pass       no must-pass case flipped pass -> fail (and new must-pass
                  cases pass). Separate from the average: one critical miss
                  can hide inside a 1-point accuracy change.
  accuracy        overall accuracy did not drop more than accuracy_tolerance
                  below the baseline. The tolerance absorbs run-to-run noise.
  p95_latency     p95 extraction latency within budget.
  cost            total eval cost within budget.

Updating the baseline: run the eval on the branch, then --update-baseline, and
commit evals/baseline.json in the same PR as the change that moved the
numbers. The reviewer then approves the new numbers explicitly in the diff.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tomllib
from pathlib import Path

EVALS_DIR = Path(__file__).resolve().parent
RESULTS = EVALS_DIR / "results.json"
BASELINE = EVALS_DIR / "baseline.json"


def load(path: Path) -> dict:
    return json.loads(path.read_text())


def slim(results: dict) -> dict:
    """What the baseline keeps: everything gates and diffs need, no raw outputs."""
    return {
        "meta": results["meta"],
        "summary": results["summary"],
        "per_tag": results["per_tag"],
        "per_platform": results["per_platform"],
        "cases": {
            cid: {k: c[k] for k in ("pass", "pass_rate", "must_pass", "tags", "platform")}
            for cid, c in results["cases"].items()
        },
    }


def evaluate(baseline: dict, current: dict, gates: dict, *, allow_oracle: bool = False) -> dict:
    g = gates["gate"]
    s, b = current["summary"], baseline["summary"]
    base_cases, cur_cases = baseline["cases"], current["cases"]
    checks = []

    def check(name, ok, detail):
        checks.append({"gate": name, "ok": bool(ok), "detail": detail})

    invalid = []
    if s["api_errors"]:
        invalid.append(f"{s['api_errors']}/{s['runs']} runs hit API errors (key, quota or outage), not a model result")
    if current["meta"].get("oracle") and not allow_oracle:
        invalid.append("oracle run: no model was called")
    if current["meta"].get("set", "golden") != "golden":
        invalid.append(f"{current['meta']['set']} run: only the golden set is gated")
    check("valid_run", not invalid, "; ".join(invalid) or "all runs reached the model")

    check("schema_validity", s["schema_validity"] >= g["min_schema_validity"],
          f"{s['schema_validity']:.1%} (min {g['min_schema_validity']:.0%}; "
          f"first attempt {s['first_attempt_validity']:.1%})")

    flipped_must = [cid for cid, c in cur_cases.items()
                    if c["must_pass"] and not c["pass"] and base_cases.get(cid, {"pass": True})["pass"]]
    check("must_pass", not flipped_must,
          f"flipped to fail: {', '.join(flipped_must)}" if flipped_must
          else f"{s['must_pass']['passed']}/{s['must_pass']['total']} passing, none flipped")

    drop = b["accuracy"] - s["accuracy"]
    check("accuracy", drop <= g["accuracy_tolerance"] + 1e-9,
          f"{s['accuracy']:.1%} vs baseline {b['accuracy']:.1%} ({-drop:+.1%}; tolerance -{g['accuracy_tolerance']:.1%})")

    check("p95_latency", s["latency_s"]["p95"] <= g["max_p95_latency_s"],
          f"{s['latency_s']['p95']:.2f}s (budget {g['max_p95_latency_s']}s)")
    check("cost", s["cost_usd"] <= g["max_cost_usd"], f"${s['cost_usd']:.4f} (budget ${g['max_cost_usd']:.2f})")

    regressions = [cid for cid, c in cur_cases.items() if not c["pass"] and base_cases.get(cid, {}).get("pass")]
    fixes = [cid for cid, c in cur_cases.items() if c["pass"] and cid in base_cases and not base_cases[cid]["pass"]]
    tag_deltas = sorted(
        ((t, baseline["per_tag"].get(t, {}).get("accuracy"), v["accuracy"]) for t, v in current["per_tag"].items()),
        key=lambda x: (x[2] - x[1]) if x[1] is not None else 0,
    )

    warnings = []
    for key, label in (("golden_sha256", "golden set"), ("model", "model"), ("k", "k")):
        if baseline["meta"].get(key) != current["meta"].get(key):
            warnings.append(f"{label} differs from baseline ({baseline['meta'].get(key)} -> {current['meta'].get(key)})")
    if baseline["meta"]["prompt_versions"] != current["meta"]["prompt_versions"]:
        changed = [p for p, v in current["meta"]["prompt_versions"].items()
                   if baseline["meta"]["prompt_versions"].get(p) != v]
        warnings.append(f"prompt changed for: {', '.join(changed)}")

    return {"ok": all(c["ok"] for c in checks), "checks": checks, "regressions": regressions,
            "fixes": fixes, "tag_deltas": tag_deltas, "warnings": warnings}


def first_failure(case: dict) -> str:
    return next((r["failures"][0] for r in case.get("runs", []) if r.get("failures")), "")


def trace_ref(case: dict) -> str:
    """Trace link of the first failing run (Langfuse), if tracing was on."""
    run = next((r for r in case.get("runs", []) if not r.get("pass")), None)
    if not run:
        return ""
    return run.get("trace_url") or (f"trace {run['trace_id']}" if run.get("trace_id") else "")


def render(report: dict, current: dict) -> str:
    out = [f"## Eval gate: {'PASSED' if report['ok'] else 'FAILED'}  "
           f"(model {current['meta']['model']}, run {current['meta']['run_id']})", ""]
    out += ["| gate | result | detail |", "|---|---|---|"]
    out += [f"| {c['gate']} | {'pass' if c['ok'] else '**FAIL**'} | {c['detail']} |" for c in report["checks"]]
    cases = current["cases"]
    if report["regressions"]:
        out += ["", "### Cases that flipped pass -> fail", ""]
        for cid in report["regressions"]:
            c = cases[cid]
            star = " **(must-pass)**" if c["must_pass"] else ""
            ref = trace_ref(c)
            out.append(f"- `{cid}`{star} [{', '.join(c['tags'])}] {c['pass_rate']:.0%} of runs: "
                       f"{first_failure(c)}" + (f" ({ref})" if ref else ""))
    if report["fixes"]:
        out += ["", "### Cases that flipped fail -> pass", ""] + [f"- `{cid}`" for cid in report["fixes"]]
    moved = [(t, b, c) for t, b, c in report["tag_deltas"] if b is None or abs(c - b) > 1e-9]
    if moved:
        out += ["", "### Per-tag accuracy changes", "", "| tag | baseline | now | change |", "|---|---|---|---|"]
        out += [f"| {t} | {'new' if b is None else f'{b:.1%}'} | {c:.1%} | "
                f"{'' if b is None else f'{c - b:+.1%}'} |" for t, b, c in moved]
    if report["warnings"]:
        out += ["", "### Notes", ""] + [f"- {w}" for w in report["warnings"]]
    return "\n".join(out) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--results", default=str(RESULTS))
    ap.add_argument("--baseline", default=str(BASELINE))
    ap.add_argument("--update-baseline", action="store_true", help="accept --results as the new baseline")
    ap.add_argument("--allow-oracle", action="store_true", help="harness self-test only")
    args = ap.parse_args(argv)

    current = load(Path(args.results))
    if args.update_baseline:
        s = current["summary"]
        problems = []
        if current["meta"].get("oracle"):
            problems.append("it is an oracle run")
        if current["meta"].get("set", "golden") != "golden":
            # Never even with --allow-oracle: a held-out run in the baseline
            # puts the held-out set into the tuning loop.
            print(f"refusing to baseline a {current['meta']['set']} run", file=sys.stderr)
            return 1
        if s["api_errors"]:
            problems.append(f"{s['api_errors']} runs had API errors")
        if s["must_pass"]["failed"]:
            problems.append(f"must-pass cases fail: {s['must_pass']['failed']}")
        if problems and not args.allow_oracle:
            print(f"refusing to baseline {args.results}: {'; '.join(problems)}", file=sys.stderr)
            return 1
        Path(args.baseline).write_text(json.dumps(slim(current), indent=1, ensure_ascii=False) + "\n")
        print(f"baseline updated from run {current['meta']['run_id']}: accuracy {s['accuracy']:.1%}. "
              f"Commit {args.baseline} with the change that moved it.")
        return 0

    if not Path(args.baseline).exists():
        print(f"::error::no baseline at {args.baseline}; create one with --update-baseline", file=sys.stderr)
        return 1
    gates = tomllib.loads((EVALS_DIR / "gates.toml").read_text())
    report = evaluate(load(Path(args.baseline)), current, gates, allow_oracle=args.allow_oracle)
    text = render(report, current)
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):  # shows on the Actions run page
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(text)
    if not report["ok"]:
        failed = [c["gate"] for c in report["checks"] if not c["ok"]]
        print(f"::error::eval gate failed: {', '.join(failed)}", file=sys.stderr)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
