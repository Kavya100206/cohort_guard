"""Bad-input tests over the tracked synthetic fixture tests/fixtures/bad_inputs/."""

from __future__ import annotations

import csv
import tempfile
import unittest
from pathlib import Path

from clinical.api import query_counts
from clinical.ingest import ingest_folder, write_rejects_csv
from clinical.normalize import normalize_staged
from clinical.privacy import DB_FILENAME, scan_outputs_for_leaks, write_clean_duckdb

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "bad_inputs"


class TestBadInputs(unittest.TestCase):
    def test_bad_inputs_fixture_responses(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)
            norm = normalize_staged(ingest_folder(FIXTURE_DIR))
            write_clean_duckdb(norm, out_dir / DB_FILENAME, b"fixture-salt")
            write_rejects_csv(norm.rejects, out_dir / "rejects.csv")

            # Verify row accounting balances across all four files.
            for acc in norm.accounting.values():
                acc.assert_balanced()

            # Read rejects.csv and verify exact expected reject reasons (no raw PII!).
            with (out_dir / "rejects.csv").open(encoding="utf-8", newline="") as fh:
                rows = list(csv.DictReader(fh))
            reason_pairs = {(r["file"], r["reason_code"]) for r in rows}
            self.assertEqual(
                reason_pairs,
                {
                    ("conditions.csv", "UNKNOWN_PATIENT"),
                    ("observations.csv", "EXACT_DUPLICATE"),
                    ("observations.csv", "UNKNOWN_UNIT"),
                    ("observations.csv", "INVALID_DATE"),
                    ("observations.csv", "UNKNOWN_PATIENT"),
                },
            )

            # Verify single-patient query (RareTestCondition affects only 1 patient) is refused.
            single_res = query_counts(
                out_dir,
                {"filters": [{"type": "diagnosis", "code": "99999999"}]},
                audit_enabled=False,
            )
            self.assertEqual(single_res["status"], "refused")

            # Verify valid research question returns 12 (includes Glucophage brand, Janumet combo, and mmol/mol!).
            ok_res = query_counts(
                out_dir,
                {
                    "filters": [
                        {"type": "diagnosis", "code": "44054006"},
                        {"type": "min_age_at_first_drug", "drug": "metformin", "years": 18},
                        {"type": "lab", "loinc": "4548-4", "op": ">", "value": 5.7, "after_first_drug": "metformin"},
                    ]
                },
                audit_enabled=False,
            )
            self.assertEqual(ok_res, {"status": "ok", "count": 12})

            # Verify zero raw identifier leaks in DuckDB or rejects.csv.
            leaks = scan_outputs_for_leaks(out_dir, norm.raw_identifiers)
            self.assertEqual(leaks, {})


if __name__ == "__main__":
    unittest.main()
