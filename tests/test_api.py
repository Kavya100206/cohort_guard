"""Tests for the count-only query API and small-cell / complement suppression."""

from __future__ import annotations

import csv
import tempfile
import unittest
from pathlib import Path

from clinical.api import query_counts
from clinical.ingest import ingest_folder
from clinical.normalize import normalize_staged
from clinical.privacy import DB_FILENAME, write_clean_duckdb


def _build_fixture_db(out_dir: Path, n_total: int, n_dm: int) -> None:
    data_dir = out_dir / "_raw_tmp"
    data_dir.mkdir(parents=True, exist_ok=True)
    with (data_dir / "patients.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["Id", "BIRTHDATE", "DEATHDATE", "STATE"])
        for i in range(n_total):
            w.writerow([f"p-{i:04d}", "1980-01-01", "", "MA"])
    with (data_dir / "conditions.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"])
        for i in range(n_dm):
            w.writerow(["2015-01-01", "", f"p-{i:04d}", "44054006", "Diabetes"])
    with (data_dir / "medications.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"])
        for i in range(n_total):
            w.writerow(["2016-01-01T00:00:00Z", "", f"p-{i:04d}", "860975", "Metformin hydrochloride 500 MG"])
    with (data_dir / "observations.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["DATE", "PATIENT", "CODE", "DESCRIPTION", "VALUE", "UNITS"])
        for i in range(n_total):
            w.writerow(["2016-02-01T00:00:00Z", f"p-{i:04d}", "4548-4", "HbA1c", "6.2", "%"])
    norm = normalize_staged(ingest_folder(data_dir))
    write_clean_duckdb(norm, out_dir / DB_FILENAME, b"test-salt")


class TestQueryAPI(unittest.TestCase):
    def test_suppression_rules(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)
            # 20 total, 5 diabetes -> count=5 (<10 refused)
            _build_fixture_db(out_dir, 20, 5)
            dm_spec = {"filters": [{"type": "diagnosis", "code": "44054006"}]}
            res = query_counts(out_dir, dm_spec, audit_enabled=False)
            self.assertEqual(res["status"], "refused")
            self.assertNotIn("5", res["reason"])

            # 0 matches -> refused
            zero_spec = {"filters": [{"type": "diagnosis", "code": "99999999"}]}
            res_zero = query_counts(out_dir, zero_spec, audit_enabled=False)
            self.assertEqual(res_zero["status"], "refused")

            # 20 total, 17 diabetes -> complement=3 (refused)
            out_dir2 = Path(td) / "db2"
            out_dir2.mkdir()
            _build_fixture_db(out_dir2, 20, 17)
            res_comp = query_counts(out_dir2, dm_spec, audit_enabled=False)
            self.assertEqual(res_comp["status"], "refused")
            self.assertNotIn("3", res_comp["reason"])
            self.assertNotIn("17", res_comp["reason"])

            # 20 total, 10 diabetes -> allowed, count=10
            out_dir3 = Path(td) / "db3"
            out_dir3.mkdir()
            _build_fixture_db(out_dir3, 20, 10)
            res_ok = query_counts(out_dir3, dm_spec, audit_enabled=False)
            self.assertEqual(res_ok, {"status": "ok", "count": 10})

            # 20 total, 20 diabetes -> complement=0 (allowed)
            out_dir4 = Path(td) / "db4"
            out_dir4.mkdir()
            _build_fixture_db(out_dir4, 20, 20)
            res_all = query_counts(out_dir4, dm_spec, audit_enabled=False)
            self.assertEqual(res_all, {"status": "ok", "count": 20})

    def test_invalid_spec_does_not_echo_data(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)
            _build_fixture_db(out_dir, 20, 10)
            res = query_counts(
                out_dir,
                {"filters": [{"type": "lab", "loinc": "4548-4", "op": "!=", "value": "SECRET_VAL"}]},
                audit_enabled=False,
            )
            self.assertEqual(res["status"], "refused")
            self.assertNotIn("SECRET_VAL", res["reason"])


if __name__ == "__main__":
    unittest.main()
