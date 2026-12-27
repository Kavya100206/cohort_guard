"""Tests for pseudonymisation, clean DuckDB schema privacy, and leak scanning."""

from __future__ import annotations

import csv
import json
import tempfile
import unittest
from pathlib import Path

import duckdb

from clinical.cohort import evaluate_spec_duckdb
from clinical.ingest import ingest_folder, write_rejects_csv
from clinical.normalize import normalize_staged
from clinical.privacy import (
    load_or_create_salt,
    pseudonymise_id,
    scan_outputs_for_leaks,
    write_clean_duckdb,
)


def _write_csv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)


class TestPrivacy(unittest.TestCase):
    def test_hmac_stability_and_salt_generation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            salt_file = Path(td) / "test.salt"
            s1 = load_or_create_salt(salt_file)
            s2 = load_or_create_salt(salt_file)
            self.assertEqual(s1, s2)
            self.assertEqual(pseudonymise_id("raw-uuid-1234", s1), pseudonymise_id("raw-uuid-1234", s2))
            self.assertNotEqual(pseudonymise_id("raw-uuid-1234", s1), pseudonymise_id("raw-uuid-1234", b"other-salt"))

    def test_clean_db_drops_pii_and_passes_leak_scan(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td) / "data"
            out_dir = Path(td) / "out"
            data_dir.mkdir()
            out_dir.mkdir()
            raw_uuid = "11111111-2222-3333-4444-555555555555"
            _write_csv(
                data_dir / "patients.csv",
                ["Id", "BIRTHDATE", "DEATHDATE", "SSN", "FIRST", "LAST", "ADDRESS", "CITY", "ZIP", "STATE", "LAT", "LON"],
                [
                    [raw_uuid, "1920-01-01", "2020-05-05", "999-88-7777", "Zaphod", "Beeblebrox", "42 Galaxy Way", "Boston", "02101", "MA", "42.3", "-71.0"],
                ],
            )
            _write_csv(
                data_dir / "conditions.csv",
                ["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"],
                [["2015-01-01", "", raw_uuid, "44054006", "Diabetes"]],
            )
            _write_csv(
                data_dir / "medications.csv",
                ["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"],
                [["2016-01-01T00:00:00Z", "", raw_uuid, "860975", "Metformin hydrochloride 500 MG"]],
            )
            _write_csv(
                data_dir / "observations.csv",
                ["DATE", "PATIENT", "CODE", "DESCRIPTION", "VALUE", "UNITS"],
                [
                    ["2016-02-01T00:00:00Z", raw_uuid, "4548-4", "HbA1c", "6.4", "%"],
                    ["2016-02-01T00:00:00Z", "unknown-id-9999", "4548-4", "HbA1c", "6.4", "%"],
                ],
            )

            norm = normalize_staged(ingest_folder(data_dir))
            db_path = out_dir / "clean.duckdb"
            salt = b"unit-test-secret-salt"
            write_clean_duckdb(norm, db_path, salt)
            write_rejects_csv(norm.rejects, out_dir / "rejects.csv")
            (out_dir / "run_report.json").write_text(json.dumps({"ok": True}), encoding="utf-8")

            # Verify no birth/death date or fine geo columns exist in patients.
            conn = duckdb.connect(str(db_path), read_only=True)
            try:
                cols = {r[0].lower() for r in conn.execute("DESCRIBE patients").fetchall()}
                for forbidden in ("birth_date", "birthdate", "death_date", "deathdate", "ssn", "first", "last", "address", "city", "county", "zip", "lat", "lon", "display_token"):
                    self.assertNotIn(forbidden, cols)
                age = conn.execute("SELECT age_at_first_use FROM first_drug_use").fetchone()[0]
                self.assertEqual(age, 90)  # 96 capped to 90+
                spec = {
                    "filters": [
                        {"type": "diagnosis", "code": "44054006"},
                        {"type": "min_age_at_first_drug", "drug": "metformin", "years": 18},
                        {"type": "lab", "loinc": "4548-4", "op": ">", "value": 5.7, "after_first_drug": "metformin"},
                    ]
                }
                self.assertEqual(len(evaluate_spec_duckdb(conn, spec)), 1)
            finally:
                conn.close()

            leaks = scan_outputs_for_leaks(out_dir, norm.raw_identifiers)
            self.assertEqual(leaks, {})

            # Verify scanner actually catches a planted leak.
            (out_dir / "bad.txt").write_text(f"leaked {raw_uuid}", encoding="utf-8")
            self.assertIn("bad.txt", scan_outputs_for_leaks(out_dir, norm.raw_identifiers))

    def test_leak_scan_all_pii_and_text_cols_without_clinical_false_positives(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td) / "data"
            out_dir = Path(td) / "out"
            data_dir.mkdir()
            out_dir.mkdir()
            _write_csv(
                data_dir / "patients.csv",
                ["Id", "BIRTHDATE", "DEATHDATE", "SSN", "DRIVERS", "PASSPORT", "FIRST", "LAST", "BIRTHPLACE", "ADDRESS", "CITY", "COUNTY", "ZIP", "STATE", "LAT", "LON"],
                [
                    ["p-uuid-1111", "1980-01-01", "", "123-45-6789", "S99999", "X88888", "White", "Wu", "Metropolis", "77 Secret Rd", "Gotham", "ExampleCounty", "02199", "MA", "42.36", "-71.05"],
                ],
            )
            _write_csv(
                data_dir / "conditions.csv",
                ["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"],
                [["2015-01-01", "", "p-uuid-1111", "44054006", "Diabetes"]],
            )
            _write_csv(
                data_dir / "medications.csv",
                ["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"],
                [["2016-01-01T00:00:00Z", "", "p-uuid-1111", "860975", "Metformin hydrochloride 500 MG"]],
            )
            _write_csv(
                data_dir / "observations.csv",
                ["DATE", "PATIENT", "CODE", "DESCRIPTION", "VALUE", "UNITS"],
                [
                    ["2016-02-01T00:00:00Z", "p-uuid-1111", "6690-2", "White blood cell count", "Positive", ""],
                ],
            )

            norm = normalize_staged(ingest_folder(data_dir))
            db_path = out_dir / "clean.duckdb"
            write_clean_duckdb(norm, db_path, b"salt-2")

            # Normal clinical phrase "White blood cell count" must NOT trigger false positive for LAST/FIRST "White".
            self.assertEqual(scan_outputs_for_leaks(out_dir, norm.raw_identifiers), {})

            # Short 2-char name "Wu" planted in rejects.csv MUST be caught.
            (out_dir / "rejects.csv").write_text("file,line_number,reason_code\nobs,2,Wu\n", encoding="utf-8")
            self.assertIn("rejects.csv", scan_outputs_for_leaks(out_dir, norm.raw_identifiers))
            (out_dir / "rejects.csv").unlink()

            # Full name planted in observations.value_text MUST be caught.
            conn = duckdb.connect(str(db_path))
            try:
                conn.execute("UPDATE observations SET value_text = 'note about White Wu'")
            finally:
                conn.close()
            self.assertIn("clean.duckdb", scan_outputs_for_leaks(out_dir, norm.raw_identifiers))

            # Raw ZIP planted in observations.value_text MUST be caught.
            conn = duckdb.connect(str(db_path))
            try:
                conn.execute("UPDATE observations SET value_text = '02199'")
            finally:
                conn.close()
            self.assertIn("clean.duckdb", scan_outputs_for_leaks(out_dir, norm.raw_identifiers))


if __name__ == "__main__":
    unittest.main()
