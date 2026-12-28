"""Command-line interface for the Mini Clinical Data Platform."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Sequence

import duckdb

from clinical.api import query_counts
from clinical.cohort import (
    QuerySpecError,
    evaluate_spec_duckdb,
    format_flagged_comparison,
    load_spec_file,
)
from clinical.ingest import SchemaError, ingest_folder, write_rejects_csv
from clinical.normalize import normalize_staged
from clinical.privacy import DB_FILENAME, load_or_create_salt, write_clean_duckdb

DEFAULT_RESEARCH_SPEC = Path(__file__).resolve().parent.parent / "specs" / "research_question.json"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="clinical",
        description="Mini Clinical Data Platform: ingest, normalize, pseudonymise, and safely query clinical CSVs.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    run_p = sub.add_parser(
        "run",
        help="Ingest, normalize, and pseudonymise a CSV folder into a clean DuckDB store.",
    )
    run_p.add_argument("--data", required=True, help="Path to input folder containing the four CSV files.")
    run_p.add_argument("--out", required=True, help="Path to output directory for clean database and reports.")
    run_p.add_argument(
        "--date-shift",
        action="store_true",
        help="Apply HMAC-derived per-patient date shifting (precomputes ages first).",
    )
    run_p.add_argument(
        "--salt-file",
        default=None,
        help="Optional path to local gitignored HMAC salt file (defaults to .clinical.salt).",
    )

    query_p = sub.add_parser(
        "query",
        help="Run a count-only JSON query spec against a clean DuckDB store (disclosure auditor always on).",
    )
    query_p.add_argument("--db", required=True, help="Path to output directory containing clean.duckdb.")
    query_p.add_argument("--spec", required=True, help="Path to JSON query specification file.")

    attack_p = sub.add_parser(
        "attack",
        help="Run the differencing attacker against the public query API.",
    )
    attack_p.add_argument("--db", required=True, help="Path to output directory containing clean.duckdb.")
    attack_p.add_argument(
        "--audit",
        choices=("on", "off"),
        required=True,
        help="Run the attack with the query auditor on or off.",
    )

    ui_p = sub.add_parser(
        "ui",
        help="Start the local-only CohortGuard web UI (bound to 127.0.0.1).",
    )
    ui_p.add_argument("--db", required=True, help="Path to output directory containing clean.duckdb.")
    ui_p.add_argument(
        "--port",
        type=int,
        default=8765,
        help="Loopback port to listen on (default: 8765).",
    )

    return parser


def _cmd_run(args: argparse.Namespace) -> int:
    data_dir = Path(args.data)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    salt_path = Path(args.salt_file) if args.salt_file else None

    try:
        staged = ingest_folder(data_dir)
    except SchemaError as exc:
        print(json.dumps({"status": "error", "reason": str(exc)}), file=sys.stderr)
        return 1

    norm = normalize_staged(staged)
    salt = load_or_create_salt(salt_path)
    db_meta = write_clean_duckdb(norm, out_dir / DB_FILENAME, salt, date_shift=bool(args.date_shift))
    write_rejects_csv(norm.rejects, out_dir / "rejects.csv")

    research_comparison: Dict[str, Any] = {}
    if DEFAULT_RESEARCH_SPEC.is_file():
        spec = load_spec_file(DEFAULT_RESEARCH_SPEC)
        conn = duckdb.connect(str(out_dir / DB_FILENAME), read_only=True)
        try:
            c_with = len(evaluate_spec_duckdb(conn, spec, exclude_flagged=False))
            c_without = len(evaluate_spec_duckdb(conn, spec, exclude_flagged=True))
        finally:
            conn.close()
        research_comparison = format_flagged_comparison(c_with, c_without)

    report = {
        "status": "ok",
        "dataset_hash": db_meta["dataset_hash"],
        "date_shifted": db_meta["date_shifted"],
        "files": {
            fname: {
                "rows_read": acc.rows_read,
                "kept": acc.kept,
                "rejected": acc.rejected,
                "deduplicated": acc.deduplicated,
                "rejected_by_reason": acc.rejected_by_reason,
                "flagged_by_reason": acc.flagged_by_reason,
            }
            for fname, acc in norm.accounting.items()
        },
        "unmapped_drug_description_count": len(norm.unmapped_drug_descriptions),
        "multi_unit_loinc_codes": norm.multi_unit_loinc_codes,
        "research_question_comparison": research_comparison,
    }
    (out_dir / "run_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0


def _cmd_query(args: argparse.Namespace) -> int:
    try:
        spec = load_spec_file(Path(args.spec))
    except QuerySpecError as exc:
        print(json.dumps({"status": "refused", "reason": str(exc)}))
        return 2

    res = query_counts(
        Path(args.db),
        spec,
        audit_enabled=True,
    )
    print(json.dumps(res, indent=2))
    if res["status"] == "ok":
        return 0
    if res["status"] == "refused":
        return 2
    return 1


def _cmd_attack(args: argparse.Namespace) -> int:
    try:
        from clinical.attack import run_differencing_attack
    except ImportError:
        print(json.dumps({"status": "error", "reason": "Attacker module not implemented yet."}), file=sys.stderr)
        return 2

    res = run_differencing_attack(Path(args.db), audit_enabled=(args.audit == "on"))
    print(json.dumps(res, indent=2))
    return 0


def _cmd_ui(args: argparse.Namespace) -> int:
    from clinical.ui import serve_ui

    try:
        return serve_ui(Path(args.db), port=args.port)
    except FileNotFoundError as exc:
        print(json.dumps({"status": "error", "reason": str(exc)}), file=sys.stderr)
        return 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "run":
        return _cmd_run(args)
    if args.command == "query":
        return _cmd_query(args)
    if args.command == "attack":
        return _cmd_attack(args)
    if args.command == "ui":
        return _cmd_ui(args)
    return 2
