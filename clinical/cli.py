"""Command-line interface for the Mini Clinical Data Platform."""

from __future__ import annotations

import argparse
import sys
from typing import Sequence


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="clinical",
        description="Mini Clinical Data Platform: ingest, normalize, pseudonymise, and safely query clinical CSVs.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    run_p = sub.add_parser("run", help="Ingest, normalize, and pseudonymise a CSV folder into a clean DuckDB store.")
    run_p.add_argument("--data", required=True, help="Path to input folder containing the four CSV files.")
    run_p.add_argument("--out", required=True, help="Path to output directory for clean database and reports.")
    run_p.add_argument(
        "--date-shift",
        action="store_true",
        help="Apply HMAC-derived per-patient date shifting (bonus feature; precomputes ages first).",
    )

    query_p = sub.add_parser("query", help="Run a count-only JSON query spec against a clean DuckDB store.")
    query_p.add_argument("--db", required=True, help="Path to output directory containing clean.duckdb.")
    query_p.add_argument("--spec", required=True, help="Path to JSON query specification file.")
    query_p.add_argument(
        "--audit",
        choices=("on", "off"),
        default="on",
        help="Enable or disable the persistent linear-algebra query auditor.",
    )

    attack_p = sub.add_parser("attack", help="Run the differencing attacker against the public query API.")
    attack_p.add_argument("--db", required=True, help="Path to output directory containing clean.duckdb.")
    attack_p.add_argument(
        "--audit",
        choices=("on", "off"),
        required=True,
        help="Run the attack with the query auditor on or off.",
    )

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    print(f"Command '{args.command}' is not implemented yet.", file=sys.stderr)
    return 2
