"""Paired descriptive comparison; never mixes datasets, judges or missing scores."""

import argparse
import json
from pathlib import Path

from workbench.evaluation.files import read_rows, unique, write
from workbench.evaluation.ragas_runner import METRICS


def compare(left, right):
    lm = json.loads((left / "manifest.json").read_text())
    rm = json.loads((right / "manifest.json").read_text())
    for field in ["dataset_id", "reference_fingerprint", "protocol_hash", "scope"]:
        if lm[field] != rm[field]:
            raise ValueError("comparison_mismatch:" + field)
    if set(lm["case_ids"]) != set(rm["case_ids"]):
        raise ValueError("comparison_case_set_mismatch")
    if lm["rag_config"].get("providers") != rm["rag_config"].get("providers"):
        raise ValueError("comparison_generation_or_embedding_changed")
    budget_keys = [
        "top_k",
        "rrf_k",
        "context_tokens",
        "max_model_calls",
        "max_tool_calls",
        "max_rounds",
        "deadline_seconds",
    ]
    for key in budget_keys:
        if lm["rag_config"]["retrieval"][key] != rm["rag_config"]["retrieval"][key]:
            raise ValueError("comparison_budget_changed:" + key)
    lrows = unique(read_rows(left / "scores.jsonl"), "case_id")
    rrows = unique(read_rows(right / "scores.jsonl"), "case_id")
    if set(lrows) != set(lm["case_ids"]) or set(rrows) != set(rm["case_ids"]):
        raise ValueError("incomplete_score_files")
    metrics = {}
    for name in METRICS:
        paired = [
            (lrows[k]["metrics"][name]["value"], rrows[k]["metrics"][name]["value"])
            for k in sorted(lrows)
            if lrows[k]["metrics"][name]["state"]
            == rrows[k]["metrics"][name]["state"]
            == "scored"
        ]
        metrics[name] = {
            "paired_valid": len(paired),
            "total_cases": len(lrows),
            "left_valid": sum(
                r["metrics"][name]["state"] == "scored" for r in lrows.values()
            ),
            "right_valid": sum(
                r["metrics"][name]["state"] == "scored" for r in rrows.values()
            ),
            "mean_right_minus_left": sum(b - a for a, b in paired) / len(paired)
            if paired
            else None,
        }
    return {
        "left": lm["strategy"],
        "right": rm["strategy"],
        "metrics": metrics,
        "interpretation": "paired descriptive differences only; no significance or causal claim",
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--left", type=Path, required=True)
    p.add_argument("--right", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    write(args.output, compare(args.left, args.right))


if __name__ == "__main__":
    main()
