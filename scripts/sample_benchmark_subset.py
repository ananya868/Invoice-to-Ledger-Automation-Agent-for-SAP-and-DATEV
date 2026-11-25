"""Picks a proportional stratified sample from the full labels.jsonl - same
scenario mix as the full corpus, just smaller, so a quick provider comparison
run doesn't have to process all 10,000 invoices. Note: vendor-history-dependent
checks (amount_outlier_vs_history accuracy, GL-coding's LLM-few-shot path) see
less history within a subset than the full run, since most other invoices for
the same vendor are skipped - expected, not a bug, and called out in results."""

import argparse
import json
import random
from collections import defaultdict
from pathlib import Path

DEFAULT_LABELS = Path(__file__).resolve().parent.parent / "data" / "benchmark" / "labels.jsonl"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--labels", default=str(DEFAULT_LABELS))
    parser.add_argument("--size", type=int, default=300)
    parser.add_argument("--output", default=None)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    random.seed(args.seed)
    rows = [json.loads(l) for l in open(args.labels, encoding="utf-8")]

    by_scenario: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        by_scenario[row["scenario"]].append(row)

    total = len(rows)
    sample: list[dict] = []
    for scenario, group in by_scenario.items():
        n = max(1, round(len(group) * args.size / total))
        sample.extend(random.sample(group, min(n, len(group))))

    sample.sort(key=lambda r: r["invoice_number"])

    output_path = args.output or str(Path(args.labels).with_name(f"subset_{args.size}.jsonl"))
    with open(output_path, "w", encoding="utf-8") as f:
        for row in sample:
            f.write(json.dumps(row) + "\n")

    print(f"Sampled {len(sample)} invoices across {len(by_scenario)} scenarios -> {output_path}")


if __name__ == "__main__":
    main()
