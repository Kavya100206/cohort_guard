"""Tests verifying HMAC per-patient date shifting preserves ages and query answers."""

from __future__ import annotations

import csv
import tempfile
import unittest
from pathlib import Path

import duckdb

from clinical.api import query_counts
from clinical.ingest import ingest_folder
from clinical.normalize import normalize_staged
from clinical.privacy import DB_FILENAME, write_clean_duckdb


class TestDateShift(unittest.TestCase):
    def test_date_shift_preserves_leap_day_age_and_research_count(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td) / "data"
            out_off = Path(td) / "off"
            out_on = Path(td) / "on"
            data_dir.mkdir()
            out_off.mkdir()
            out_on.mkdir()

            # 22 patients: first 12 match research question including leap-day 18th birthday;
            # next 5 have HbA1c on the exact same day (must stay excluded after shifting);
            # last 5 turned 18 the day after metformin (must stay excluded after shifting).
            # Complement is 22 - 12 = 10 (legal).
            with (data_dir / "patients.csv").open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["Id", "BIRTHDATE", "DEATHDATE", "STATE"])
                for i in range(12):
                    w.writerow([f"m-{i:02d}", "2000-02-29", "", "MA"])
                for i in range(5):
                    w.writerow([f"s-{i:02d}", "1990-01-01", "", "MA"])
                for i in range(5):
                    w.writerow([f"u-{i:02d}", "2000-03-02", "", "MA"])

            with (data_dir / "conditions.csv").open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"])
                for prefix, n in [("m", 12), ("s", 5), ("u", 5)]:
                    for i in range(n):
                        w.writerow(["2015-01-01", "", f"{prefix}-{i:02d}", "44054006", "Diabetes"])

            with (data_dir / "medications.csv").open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"])
                for prefix, n in [("m", 12), ("s", 5), ("u", 5)]:
                    for i in range(n):
                        w.writerow(["2018-03-01T00:00:00Z", "", f"{prefix}-{i:02d}", "860975", "Metformin hydrochloride 500 MG"])

            with (data_dir / "observations.csv").open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["DATE", "PATIENT", "CODE", "DESCRIPTION", "VALUE", "UNITS"])
                for i in range(12):
                    w.writerow(["2018-03-02T00:00:00Z", f"m-{i:02d}", "4548-4", "HbA1c", "6.2", "%"])
                for i in range(5):
                    w.writerow(["2018-03-01T23:59:59Z", f"s-{i:02d}", "4548-4", "HbA1c", "6.8", "%"])
                for i in range(5):
                    w.writerow(["2018-03-02T00:00:00Z", f"u-{i:02d}", "4548-4", "HbA1c", "6.8", "%"])

            norm = normalize_staged(ingest_folder(data_dir))
            salt = b"shift-test-salt"
            write_clean_duckdb(norm, out_off / DB_FILENAME, salt, date_shift=False)
            write_clean_duckdb(norm, out_on / DB_FILENAME, salt, date_shift=True)

            spec = {
                "filters": [
                    {"type": "diagnosis", "code": "44054006"},
                    {"type": "min_age_at_first_drug", "drug": "metformin", "years": 18},
                    {"type": "lab", "loinc": "4548-4", "op": ">", "value": 5.7, "after_first_drug": "metformin"},
                ]
            }
            res_off = query_counts(out_off, spec, audit_enabled=False)
            res_on = query_counts(out_on, spec, audit_enabled=False)
            self.assertEqual(res_off, {"status": "ok", "count": 12})
            self.assertEqual(res_on, res_off)

            # Verify dates actually changed while age_at_first_use and day deltas stayed identical.
            c_off = duckdb.connect(str(out_off / DB_FILENAME), read_only=True)
            c_on = duckdb.connect(str(out_on / DB_FILENAME), read_only=True)
            try:
                rows_off = c_off.execute(
                    "SELECT patient_id, first_start_date, age_at_first_use FROM first_drug_use ORDER BY patient_id"
                ).fetchall()
                rows_on = c_on.execute(
                    "SELECT patient_id, first_start_date, age_at_first_use FROM first_drug_use ORDER BY patient_id"
                ).fetchall()
                self.assertEqual(len(rows_off), len(rows_on))
                changed_dates = 0
                for (pid1, d1, a1), (pid2, d2, a2) in zip(rows_off, rows_on):
                    self.assertEqual(pid1, pid2)
                    self.assertEqual(a1, a2)  # exact age preserved!
                    if d1 != d2:
                        changed_dates += 1
                self.assertEqual(changed_dates, len(rows_off))
            finally:
                c_off.close()
                c_on.close()

    def test_date_shift_extreme_dates_do_not_overflow(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td) / "data"
            out_on = Path(td) / "on"
            data_dir.mkdir()
            out_on.mkdir()
            with (data_dir / "patients.csv").open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["Id", "BIRTHDATE", "DEATHDATE", "STATE"])
                w.writerow(["hi-pt", "2000-01-01", "", "MA"])
                w.writerow(["lo-pt", "0001-01-01", "", "MA"])
                w.writerow(["span-pt", "0001-01-01", "", "MA"])
            with (data_dir / "conditions.csv").open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"])
                w.writerow(["9999-12-30", "", "hi-pt", "44054006", "Diabetes"])
                w.writerow(["0001-01-01", "", "lo-pt", "44054006", "Diabetes"])
                w.writerow(["0001-01-01", "9999-12-31", "span-pt", "44054006", "Diabetes"])
            with (data_dir / "medications.csv").open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"])
                w.writerow(["9999-12-30T00:00:00Z", "", "hi-pt", "860975", "Metformin 500 MG"])
            with (data_dir / "observations.csv").open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["DATE", "PATIENT", "CODE", "DESCRIPTION", "VALUE", "UNITS"])
                w.writerow(["9999-12-31T00:00:00Z", "hi-pt", "4548-4", "HbA1c", "6.5", "%"])
                w.writerow(["0001-01-02T00:00:00Z", "lo-pt", "4548-4", "HbA1c", "6.5", "%"])

            norm = normalize_staged(ingest_folder(data_dir))
            write_clean_duckdb(norm, out_on / DB_FILENAME, b"edge-salt", date_shift=True)
            conn = duckdb.connect(str(out_on / DB_FILENAME), read_only=True)
            try:
                self.assertEqual(conn.execute("SELECT count(*) FROM observations").fetchone()[0], 2)
                self.assertEqual(conn.execute("SELECT count(*) FROM conditions").fetchone()[0], 3)
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
