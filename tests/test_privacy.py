"""Tests for pseudonymisation, clean DuckDB schema privacy, and leak scanning."""

from __future__ import annotations

import csv
import json
import tempfile
import unittest
from pathlib import Path

import duckdb

from clinical.cohort import evaluate_spec_duckdb, evaluate_spec_in_memory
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
                for forbidden in ("birth_date", "birthdate", "death_date", "deathdate", "ssn", "first", "last", "address", "city", "county", "zip", "lat", "lon"):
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
                self.assertEqual(len(evaluate_spec_duckdb(conn, spec)), len(evaluate_spec_in_memory(norm, spec)))
            finally:
                conn.close()

            leaks = scan_outputs_for_leaks(out_dir, norm.raw_identifiers)
            self.assertEqual(leaks, {})

            # Verify scanner actually catches a planted leak.
            (out_dir / "bad.txt").write_text(f"leaked {raw_uuid}", encoding="utf-8")
            self.assertIn("bad.txt", scan_outputs_for_leaks(out_dir, norm.raw_identifiers))


if __name__ == "__main__":
    unittest.main()
