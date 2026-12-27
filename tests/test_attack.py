"""Tests for the differencing attacker with audit off."""

from __future__ import annotations

import csv
import tempfile
import unittest
from pathlib import Path

from clinical.attack import run_differencing_attack
from clinical.ingest import ingest_folder
from clinical.normalize import normalize_staged
from clinical.privacy import DB_FILENAME, write_clean_duckdb


class TestAttacker(unittest.TestCase):
    def test_attack_succeeds_on_synthetic_cohort_with_audit_off(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td) / "data"
            out_dir = Path(td) / "out"
            data_dir.mkdir()
            out_dir.mkdir()

            # 40 patients: HbA1c 5.1, 5.2, ..., 9.0.
            # Patients 0..24 have diagnosis 44054006; at threshold pair (6.0, 6.1)
            # base counts are (30, 29) and diagnosis counts are (15, 14) — all legal!
            with (data_dir / "patients.csv").open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["Id", "BIRTHDATE", "DEATHDATE", "STATE"])
                for i in range(40):
                    w.writerow([f"p-{i:03d}", "1980-01-01", "", "MA"])
            with (data_dir / "conditions.csv").open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"])
                for i in range(25):
                    w.writerow(["2015-01-01", "", f"p-{i:03d}", "44054006", "Diabetes"])
            with (data_dir / "medications.csv").open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"])
                w.writerow(["2016-01-01T00:00:00Z", "", "p-000", "860975", "Metformin hydrochloride 500 MG"])
            with (data_dir / "observations.csv").open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["DATE", "PATIENT", "CODE", "DESCRIPTION", "VALUE", "UNITS"])
                for i in range(40):
                    val = round(5.1 + 0.1 * i, 1)
                    w.writerow(["2016-02-01T00:00:00Z", f"p-{i:03d}", "4548-4", "HbA1c", str(val), "%"])

            norm = normalize_staged(ingest_folder(data_dir))
            write_clean_duckdb(norm, out_dir / DB_FILENAME, b"atk-salt")

            res = run_differencing_attack(out_dir, audit_enabled=False)
            self.assertEqual(res["status"], "leaked")
            self.assertIn(res["isolated_patient_has_diagnosis"], ("yes", "no"))
            self.assertEqual(res["base_counts"][0] - res["base_counts"][1], 1)


if __name__ == "__main__":
    unittest.main()
