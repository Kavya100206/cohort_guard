"""Tests for in-memory CSV ingestion and reject logging."""

from __future__ import annotations

import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from clinical.ingest import SchemaError, ingest_folder, write_rejects_csv


def _write_csv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)


def _make_minimal_folder(root: Path) -> None:
    _write_csv(
        root / "patients.csv",
        ["Id", "BIRTHDATE", "DEATHDATE", "FIRST", "LAST", "STATE"],
        [
            ["p-1", "1980-01-10", "", "Alice", "Synthetic", "MA"],
            ["p-2", "1990-05-20", "", "Bob", "Synthetic", "MA"],
        ],
    )
    _write_csv(
        root / "conditions.csv",
        ["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"],
        [
            ["2015-01-01", "", "p-1", "44054006", "Diabetes"],
        ],
    )
    _write_csv(
        root / "medications.csv",
        ["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"],
        [
            ["2016-01-01T00:00:00Z", "", "p-1", "860975", "24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet"],
        ],
    )
    _write_csv(
        root / "observations.csv",
        ["DATE", "PATIENT", "CODE", "DESCRIPTION", "VALUE", "UNITS"],
        [
            ["2016-02-01T00:00:00Z", "p-1", "4548-4", "Hemoglobin A1c", "6.2", "%"],
            ["2016-02-01T00:00:00Z", "p-1", "4548-4", "Hemoglobin A1c", "6.2", "%"],
            ["2016-02-02T00:00:00Z", "p-1", "4548-4", "Hemoglobin A1c"],
        ],
    )


class TestIngest(unittest.TestCase):
    def test_accounting_and_dedup_and_wrong_len(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _make_minimal_folder(root)
            staged = ingest_folder(root)

            obs = staged.tables["observations.csv"]
            self.assertEqual(obs.rows_read, 3)
            self.assertEqual(len(obs.rows), 1)
            self.assertEqual(obs.deduplicated, 1)
            self.assertEqual(obs.rejected_ingest, 1)
            self.assertEqual(obs.rows_read, len(obs.rows) + obs.rejected_ingest + obs.deduplicated)

            reasons = {(r.file, r.line_number, r.reason_code) for r in obs.rejects}
            self.assertEqual(
                reasons,
                {
                    ("observations.csv", 3, "EXACT_DUPLICATE"),
                    ("observations.csv", 4, "WRONG_COLUMN_COUNT"),
                },
            )

            out_rejects = root / "out" / "rejects.csv"
            write_rejects_csv(staged.all_rejects(), out_rejects)
            text = out_rejects.read_text(encoding="utf-8")
            self.assertNotIn("Alice", text)
            self.assertNotIn("p-1", text)
            self.assertIn("EXACT_DUPLICATE", text)
            self.assertIn("WRONG_COLUMN_COUNT", text)

    def test_missing_required_file_fails_loudly(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _make_minimal_folder(root)
            (root / "medications.csv").unlink()
            with self.assertRaises(SchemaError):
                ingest_folder(root)

    def test_missing_required_column_fails_loudly(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _make_minimal_folder(root)
            _write_csv(
                root / "observations.csv",
                ["DATE", "PATIENT", "CODE", "DESCRIPTION", "VALUE"],
                [["2016-02-01T00:00:00Z", "p-1", "4548-4", "Hemoglobin A1c", "6.2"]],
            )
            with self.assertRaises(SchemaError) as ctx:
                ingest_folder(root)
            self.assertIn("UNITS", str(ctx.exception))

    def test_non_utf8_file_gives_clean_error_without_traceback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "bad_header"
            out_dir = Path(td) / "out_header"
            root.mkdir()
            _make_minimal_folder(root)
            (root / "patients.csv").write_bytes(b"Id,BIRTHDATE,DEATHDATE\xff\xfe\np-1,1980-01-01,\n")

            proc = subprocess.run(
                [sys.executable, "-m", "clinical", "run", "--data", str(root), "--out", str(out_dir)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 1)
            combined = proc.stdout + proc.stderr
            self.assertNotIn("Traceback", combined)
            err = json.loads(proc.stderr)
            self.assertEqual(err["status"], "error")
            self.assertIn("UTF-8", err["reason"])

            root_body = Path(td) / "bad_body"
            out_body = Path(td) / "out_body"
            salt_file = Path(td) / "test.salt"
            root_body.mkdir()
            _make_minimal_folder(root_body)
            (root_body / "observations.csv").write_bytes(
                b"DATE,PATIENT,CODE,DESCRIPTION,VALUE,UNITS\n"
                b"2016-02-01T00:00:00Z,p-1,4548-4,\xffBadRow,6.2,%\n"
            )
            proc_body = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "clinical",
                    "run",
                    "--data",
                    str(root_body),
                    "--out",
                    str(out_body),
                    "--salt-file",
                    str(salt_file),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_body.returncode, 0)
            self.assertNotIn("Traceback", proc_body.stdout + proc_body.stderr)
            report = json.loads(proc_body.stdout)
            self.assertEqual(report["files"]["observations.csv"]["rejected_by_reason"]["INVALID_ENCODING"], 1)

    def test_large_file_single_bad_utf8_row_keeps_all_good_rows(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "data"
            out_dir = Path(td) / "out"
            salt_file = Path(td) / "test.salt"
            root.mkdir()
            _make_minimal_folder(root)

            lines = [b"DATE,PATIENT,CODE,DESCRIPTION,VALUE,UNITS\n"]
            for i in range(3000):
                val = f"{5.0 + (i % 40) * 0.1:.1f}".encode("ascii")
                lines.append(f"2016-02-01T00:00:00Z,p-1,4548-4,Row{i},".encode("ascii") + val + b",%\n")
            lines.append(b"2016-02-01T00:00:00Z,p-1,4548-4,\xffBadMiddleRow,6.2,%\n")
            for i in range(3000):
                val = f"{5.0 + (i % 40) * 0.1:.1f}".encode("ascii")
                lines.append(f"2016-02-02T00:00:00Z,p-1,4548-4,After{i},".encode("ascii") + val + b",%\n")
            (root / "observations.csv").write_bytes(b"".join(lines))

            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "clinical",
                    "run",
                    "--data",
                    str(root),
                    "--out",
                    str(out_dir),
                    "--salt-file",
                    str(salt_file),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0)
            self.assertNotIn("Traceback", proc.stdout + proc.stderr)
            report = json.loads(proc.stdout)
            obs = report["files"]["observations.csv"]
            self.assertEqual(obs["rows_read"], 6001)
            self.assertEqual(obs["kept"], 6000)
            self.assertEqual(obs["rejected"], 1)
            self.assertEqual(obs["deduplicated"], 0)
            self.assertEqual(obs["rejected_by_reason"], {"INVALID_ENCODING": 1})


if __name__ == "__main__":
    unittest.main()
