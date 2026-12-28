"""End-to-end CLI tests covering run and query on the tracked fixture folder."""

from __future__ import annotations

import csv
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from clinical.audit import AUDIT_STATE_FILENAME
from clinical.cli import main as cli_main

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "bad_inputs"
RESEARCH_SPEC = Path(__file__).resolve().parent.parent / "specs" / "research_question.json"


class TestCLI(unittest.TestCase):
    def test_run_and_query_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "out"
            salt_file = Path(td) / "test.salt"
            rc = cli_main(
                [
                    "run",
                    "--data",
                    str(FIXTURE_DIR),
                    "--out",
                    str(out_dir),
                    "--salt-file",
                    str(salt_file),
                ]
            )
            self.assertEqual(rc, 0)
            self.assertTrue((out_dir / "clean.duckdb").is_file())
            self.assertTrue((out_dir / "rejects.csv").is_file())
            self.assertTrue((out_dir / "run_report.json").is_file())
            report = json.loads((out_dir / "run_report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["status"], "ok")
            for stats in report["files"].values():
                self.assertEqual(
                    stats["rows_read"],
                    stats["kept"] + stats["rejected"] + stats["deduplicated"],
                )

            rc_q = cli_main(
                [
                    "query",
                    "--db",
                    str(out_dir),
                    "--spec",
                    str(RESEARCH_SPEC),
                ]
            )
            self.assertEqual(rc_q, 0)

            with self.assertRaises(SystemExit) as ctx:
                cli_main(
                    [
                        "query",
                        "--db",
                        str(out_dir),
                        "--spec",
                        str(RESEARCH_SPEC),
                        "--audit",
                        "off",
                    ]
                )
            self.assertEqual(ctx.exception.code, 2)

    def test_default_audit_on_persists_state_and_blocks_pair_attack(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td) / "data"
            out_dir = Path(td) / "out"
            salt_file = Path(td) / "test.salt"
            data_dir.mkdir()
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
                w.writerow(["2016-01-01T00:00:00Z", "", "p-000", "860975", "Metformin 500 MG"])
            with (data_dir / "observations.csv").open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["DATE", "PATIENT", "CODE", "DESCRIPTION", "VALUE", "UNITS"])
                for i in range(40):
                    w.writerow(["2016-02-01T00:00:00Z", f"p-{i:03d}", "4548-4", "HbA1c", str(round(5.1 + 0.1 * i, 1)), "%"])

            spec_60 = Path(td) / "q60.json"
            spec_61 = Path(td) / "q61.json"
            spec_60.write_text(json.dumps({"filters": [{"type": "lab", "loinc": "4548-4", "op": ">", "value": 6.0}]}), encoding="utf-8")
            spec_61.write_text(json.dumps({"filters": [{"type": "lab", "loinc": "4548-4", "op": ">", "value": 6.1}]}), encoding="utf-8")

            self.assertEqual(
                cli_main(["run", "--data", str(data_dir), "--out", str(out_dir), "--salt-file", str(salt_file)]),
                0,
            )

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc1 = cli_main(["query", "--db", str(out_dir), "--spec", str(spec_60)])
            self.assertEqual(rc1, 0)
            self.assertEqual(json.loads(buf.getvalue())["count"], 30)
            self.assertTrue((out_dir / AUDIT_STATE_FILENAME).is_file())

            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = cli_main(["query", "--db", str(out_dir), "--spec", str(spec_61)])
            self.assertEqual(rc2, 2)
            out2 = json.loads(buf2.getvalue())
            self.assertEqual(out2["status"], "refused")
            self.assertIn("auditor", out2["reason"].lower())

            buf3 = io.StringIO()
            with redirect_stdout(buf3):
                rc3 = cli_main(["query", "--db", str(out_dir), "--spec", str(spec_60)])
            self.assertEqual(rc3, 0)
            self.assertEqual(json.loads(buf3.getvalue())["count"], 30)

    def test_unmapped_drug_description_never_written_to_report_or_stdout(self) -> None:
        fake_name = "AliceExampleName"
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td) / "data"
            out_dir = Path(td) / "out"
            salt_file = Path(td) / "test.salt"
            data_dir.mkdir()
            with (data_dir / "patients.csv").open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["Id", "BIRTHDATE", "DEATHDATE", "STATE"])
                w.writerow(["p-001", "1980-01-01", "", "MA"])
            with (data_dir / "conditions.csv").open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"])
                w.writerow(["2015-01-01", "", "p-001", "44054006", "Diabetes"])
            with (data_dir / "medications.csv").open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"])
                w.writerow(["2016-01-01T00:00:00Z", "", "p-001", "999999", f"{fake_name} Syrup 10 MG"])
            with (data_dir / "observations.csv").open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["DATE", "PATIENT", "CODE", "DESCRIPTION", "VALUE", "UNITS"])
                w.writerow(["2016-02-01T00:00:00Z", "p-001", "4548-4", "HbA1c", "6.2", "%"])

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli_main(
                    ["run", "--data", str(data_dir), "--out", str(out_dir), "--salt-file", str(salt_file)]
                )
            self.assertEqual(rc, 0)
            stdout_text = buf.getvalue()
            report_text = (out_dir / "run_report.json").read_text(encoding="utf-8")
            self.assertNotIn(fake_name, stdout_text)
            self.assertNotIn(fake_name, report_text)
            self.assertNotIn("unmapped_drug_descriptions", stdout_text)
            self.assertNotIn("unmapped_drug_descriptions", report_text)
            report = json.loads(report_text)
            self.assertEqual(report["unmapped_drug_description_count"], 1)


if __name__ == "__main__":
    unittest.main()
