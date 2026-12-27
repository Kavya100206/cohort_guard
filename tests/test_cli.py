"""End-to-end CLI tests covering run and query on the tracked fixture folder."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
