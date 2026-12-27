"""Tests for cohort evaluation, spec validation, and flagged-count suppression."""

from __future__ import annotations

import csv
import tempfile
import unittest
from pathlib import Path

import duckdb

from clinical.cohort import (
    QuerySpecError,
    evaluate_spec_duckdb,
    format_flagged_comparison,
    validate_spec,
)
from clinical.ingest import ingest_folder
from clinical.normalize import normalize_staged
from clinical.privacy import DB_FILENAME, pseudonymise_id, write_clean_duckdb


def _write_csv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)


class TestCohort(unittest.TestCase):
    def test_research_spec_boundaries(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_csv(
                root / "patients.csv",
                ["Id", "BIRTHDATE", "DEATHDATE", "STATE"],
                [
                    ["p_match", "1990-01-01", "", "MA"],
                    ["p_same_day", "1990-01-01", "", "MA"],     # HbA1c on exact same day -> excluded
                    ["p_exact_57", "1990-01-01", "", "MA"],     # HbA1c == 5.7 -> excluded
                    ["p_under_18", "2002-01-02", "", "MA"],     # turned 18 day AFTER metformin -> excluded
                    ["p_no_dm", "1990-01-01", "", "MA"],        # no 44054006 -> excluded
                    ["p_mmol", "1990-01-01", "", "MA"],         # 39 mmol/mol ~= 5.72% -> included!
                    ["p_combo", "1990-01-01", "", "MA"],        # Janumet combo counts as metformin -> included!
                    ["p_late_dm", "1990-01-01", "", "MA"],      # DM diagnosed after HbA1c -> included (any date)
                ],
            )
            _write_csv(
                root / "conditions.csv",
                ["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"],
                [
                    ["2010-01-01", "", "p_match", "44054006", "Diabetes"],
                    ["2010-01-01", "", "p_same_day", "44054006", "Diabetes"],
                    ["2010-01-01", "", "p_exact_57", "44054006", "Diabetes"],
                    ["2010-01-01", "", "p_under_18", "44054006", "Diabetes"],
                    ["2010-01-01", "", "p_mmol", "44054006", "Diabetes"],
                    ["2010-01-01", "", "p_combo", "44054006", "Diabetes"],
                    ["2022-01-01", "", "p_late_dm", "44054006", "Diabetes"],
                ],
            )
            _write_csv(
                root / "medications.csv",
                ["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"],
                [
                    ["2020-01-01T23:59:59Z", "", "p_match", "860975", "Metformin hydrochloride 500 MG"],
                    ["2020-01-01T00:00:00Z", "", "p_same_day", "860975", "Metformin hydrochloride 500 MG"],
                    ["2020-01-01T00:00:00Z", "", "p_exact_57", "860975", "Metformin hydrochloride 500 MG"],
                    ["2020-01-01T00:00:00Z", "", "p_under_18", "860975", "Metformin hydrochloride 500 MG"],
                    ["2020-01-01T00:00:00Z", "", "p_no_dm", "860975", "Metformin hydrochloride 500 MG"],
                    ["2020-01-01T00:00:00Z", "", "p_mmol", "860975", "Metformin hydrochloride 500 MG"],
                    ["2020-01-01T00:00:00Z", "", "p_combo", "999999", "sitagliptin 50 MG / metformin 500 MG [Janumet]"],
                    ["2020-01-01T00:00:00Z", "", "p_late_dm", "860975", "Metformin hydrochloride 500 MG"],
                ],
            )
            _write_csv(
                root / "observations.csv",
                ["DATE", "PATIENT", "CODE", "DESCRIPTION", "VALUE", "UNITS"],
                [
                    ["2020-01-02T00:00:00Z", "p_match", "4548-4", "HbA1c", "5.8", "%"],
                    ["2020-01-01T23:59:59Z", "p_same_day", "4548-4", "HbA1c", "7.0", "%"],
                    ["2020-01-02T00:00:00Z", "p_exact_57", "4548-4", "HbA1c", "5.7", "%"],
                    ["2020-01-02T00:00:00Z", "p_under_18", "4548-4", "HbA1c", "7.0", "%"],
                    ["2020-01-02T00:00:00Z", "p_no_dm", "4548-4", "HbA1c", "7.0", "%"],
                    ["2020-01-02T00:00:00Z", "p_mmol", "4548-4", "HbA1c", "39", "mmol/mol"],
                    ["2020-01-02T00:00:00Z", "p_combo", "4548-4", "HbA1c", "6.0", "%"],
                    ["2020-01-02T00:00:00Z", "p_late_dm", "4548-4", "HbA1c", "6.0", "%"],
                ],
            )
            norm = normalize_staged(ingest_folder(root))
            salt = b"cohort-test-salt"
            db_path = root / DB_FILENAME
            write_clean_duckdb(norm, db_path, salt)
            spec = {
                "filters": [
                    {"type": "diagnosis", "code": "44054006"},
                    {"type": "min_age_at_first_drug", "drug": "metformin", "years": 18},
                    {"type": "lab", "loinc": "4548-4", "op": ">", "value": 5.7, "after_first_drug": "metformin"},
                ]
            }
            conn = duckdb.connect(str(db_path), read_only=True)
            try:
                hits = set(evaluate_spec_duckdb(conn, spec))
                hits_no_flags = set(evaluate_spec_duckdb(conn, spec, exclude_flagged=True))
            finally:
                conn.close()
            expected = {pseudonymise_id(pid, salt) for pid in ("p_match", "p_mmol", "p_combo", "p_late_dm")}
            self.assertEqual(hits, expected)
            self.assertEqual(hits_no_flags, expected)

    def test_reject_age_above_90(self) -> None:
        with self.assertRaises(QuerySpecError):
            validate_spec({"filters": [{"type": "min_age_at_first_drug", "drug": "metformin", "years": 91}]})

    def test_reject_unknown_keys_and_non_string_op(self) -> None:
        with self.assertRaises(QuerySpecError):
            validate_spec(
                {
                    "filters": [{"type": "diagnosis", "code": "44054006"}],
                    "extra_top": True,
                }
            )
        for bad_filter in (
            {"type": "diagnosis", "code": "44054006", "extra": 1},
            {"type": "drug", "ingredient": "metformin", "dose": 500},
            {"type": "min_age_at_first_drug", "drug": "metformin", "years": 18, "foo": "bar"},
            {"type": "lab", "loinc": "4548-4", "op": ">", "value": 5.7, "unit": "%"},
        ):
            with self.assertRaises(QuerySpecError):
                validate_spec({"filters": [bad_filter]})

        for bad_op in ([">"], {">": 1}, 123, None, True):
            with self.assertRaises(QuerySpecError):
                validate_spec(
                    {"filters": [{"type": "lab", "loinc": "4548-4", "op": bad_op, "value": 5.7}]}
                )

        # Valid optional top-level "name" remains accepted.
        self.assertEqual(
            len(validate_spec({"name": "ok", "filters": [{"type": "diagnosis", "code": "44054006"}]})),
            1,
        )

    def test_flagged_comparison_suppression(self) -> None:
        self.assertEqual(format_flagged_comparison(100, 100), {"with_flagged_rows": 100, "without_flagged_rows": 100})
        self.assertEqual(format_flagged_comparison(100, 97), {"with_flagged_rows": 100, "without_flagged_rows": "suppressed"})
        self.assertEqual(format_flagged_comparison(100, 88), {"with_flagged_rows": 100, "without_flagged_rows": 88})
        self.assertEqual(format_flagged_comparison(8, 8), {"with_flagged_rows": "suppressed", "without_flagged_rows": "suppressed"})


if __name__ == "__main__":
    unittest.main()
