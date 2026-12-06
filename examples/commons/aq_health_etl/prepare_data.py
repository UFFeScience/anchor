"""Generate the public AQ-Health ETL inputs and private evaluation truth."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .runner import export_catalog
from .data import generate_case


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parent / "data",
        help="Directory containing input/ and ground_truth_private/.",
    )
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--days", type=int, default=120)
    args = parser.parse_args()
    if args.days < 16:
        parser.error("--days must be at least 16 for the synthetic anomaly windows")
    info = generate_case(args.root, seed=args.seed, n_days=args.days)
    export_catalog(args.root)
    print(json.dumps({"root": str(args.root), **info}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
