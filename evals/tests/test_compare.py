import copy
import json

import pytest

from compare import evaluate, main, render, slim

GATES = {"gate": {"min_schema_validity": 1.0, "accuracy_tolerance": 0.05,
                  "max_p95_latency_s": 20.0, "max_cost_usd": 0.5}}


def make_results(pass_map: dict, must=("critical",), **summary_overrides) -> dict:
    """Minimal results.json: pass_map = {case_id: pass_rate}."""
    cases = {
        cid: {"pass": rate * 2 > 1, "pass_rate": rate, "must_pass": cid in must, "tags": ["t"],
              "platform": "p", "runs": [{"pass": rate == 1, "failures": [] if rate == 1 else ["price: wrong"]}]}
        for cid, rate in pass_map.items()
    }
    acc = sum(pass_map.values()) / len(pass_map)
    summary = {
        "accuracy": acc, "schema_validity": 1.0, "first_attempt_validity": 1.0,
        "must_pass": {"passed": sum(cases[m]["pass"] for m in must if m in cases), "total": len(must),
                      "failed": [m for m in must if m in cases and not cases[m]["pass"]]},
        "latency_s": {"p50": 1.0, "p95": 2.0, "max": 3.0}, "cost_usd": 0.01, "runs": 3 * len(cases), "api_errors": 0,
    }
    summary.update(summary_overrides)
    return {"meta": {"model": "m", "k": 3, "golden_sha256": "g", "run_id": "r", "oracle": False,
                     "prompt_versions": {"p": "aaaa"}},
            "summary": summary, "per_tag": {"t": {"accuracy": acc, "n_cases": len(cases)}},
            "per_platform": {}, "cases": cases}


BASE = make_results({f"c{i}": 1.0 for i in range(19)} | {"critical": 1.0})


def gate(report, name):
    return next(c for c in report["checks"] if c["gate"] == name)


def test_identical_run_passes():
    assert evaluate(BASE, copy.deepcopy(BASE), GATES)["ok"]


def test_must_pass_flip_fails_even_when_average_barely_moves():
    cur = make_results({f"c{i}": 1.0 for i in range(19)} | {"critical": 0.0})  # accuracy -5%, inside tolerance
    report = evaluate(BASE, cur, GATES)
    assert gate(report, "accuracy")["ok"]
    assert not gate(report, "must_pass")["ok"]
    assert not report["ok"] and report["regressions"] == ["critical"]


def test_accuracy_drop_beyond_tolerance_fails_and_at_tolerance_passes():
    at_limit = make_results({f"c{i}": 1.0 for i in range(19)} | {"critical": 1.0})
    at_limit["summary"]["accuracy"] = BASE["summary"]["accuracy"] - 0.05
    assert gate(evaluate(BASE, at_limit, GATES), "accuracy")["ok"]
    at_limit["summary"]["accuracy"] -= 0.001
    assert not gate(evaluate(BASE, at_limit, GATES), "accuracy")["ok"]


def test_api_errors_invalidate_the_run_instead_of_reading_as_regressions():
    cur = make_results({c: 1.0 for c in BASE["cases"]}, api_errors=12)
    report = evaluate(BASE, cur, GATES)
    assert not gate(report, "valid_run")["ok"]
    assert "API errors" in gate(report, "valid_run")["detail"]


def test_oracle_run_is_not_a_valid_gate_run():
    cur = copy.deepcopy(BASE)
    cur["meta"]["oracle"] = True
    assert not evaluate(BASE, cur, GATES)["ok"]
    assert evaluate(BASE, cur, GATES, allow_oracle=True)["ok"]


@pytest.mark.parametrize("field, value, gate_name", [
    ("schema_validity", 0.99, "schema_validity"),
    ("cost_usd", 0.75, "cost"),
    ("latency_s", {"p50": 1, "p95": 25.0, "max": 30}, "p95_latency"),
])
def test_budget_gates(field, value, gate_name):
    cur = copy.deepcopy(BASE)
    cur["summary"][field] = value
    report = evaluate(BASE, cur, GATES)
    assert not gate(report, gate_name)["ok"] and not report["ok"]


def test_prompt_change_is_noted_and_report_renders():
    cur = make_results({f"c{i}": 1.0 for i in range(18)} | {"c18": 0.0, "critical": 1.0})
    cur["meta"]["prompt_versions"] = {"p": "bbbb"}
    report = evaluate(BASE, cur, GATES)
    assert any("prompt changed for: p" in w for w in report["warnings"])
    text = render(report, cur)
    assert "Cases that flipped pass -> fail" in text and "`c18`" in text


def test_slim_baseline_drops_raw_runs():
    assert "runs" not in slim(BASE)["cases"]["c0"]


def test_holdout_run_is_never_gated_or_baselined(tmp_path):
    # The held-out set must stay out of the tuning loop: no gate verdict, no baseline.
    cur = copy.deepcopy(BASE)
    cur["meta"]["set"] = "holdout"
    assert not gate(evaluate(BASE, cur, GATES, allow_oracle=True), "valid_run")["ok"]

    results, baseline = tmp_path / "results.json", tmp_path / "baseline.json"
    results.write_text(json.dumps(cur))
    assert main(["--results", str(results), "--baseline", str(baseline), "--update-baseline",
                 "--allow-oracle"]) == 1
    assert not baseline.exists()
