"""Tests for the independent pandas verifier tools/verify.py."""

from __future__ import annotations

import ast
import csv
import importlib.util
import tempfile
import unittest
from pathlib import Path

VERIFY_PATH = Path(__file__).resolve().parent.parent / "tools" / "verify.py"


def _load_verify():
    spec = importlib.util.spec_from_file_location("tools_verify_under_test", VERIFY_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestVerifyScript(unittest.TestCase):
    def test_imports_nothing_from_clinical(self) -> None:
        tree = ast.parse(VERIFY_PATH.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertFalse(alias.name.startswith("clinical"))
            elif isinstance(node, ast.ImportFrom):
                self.assertFalse((node.module or "").startswith("clinical"))

    def test_detects_metformin_brands_without_literal_metformin(self) -> None:
        verify = _load_verify()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with (root / "patients.csv").open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["Id", "BIRTHDATE", "DEATHDATE"])
                w.writerow(["p1", "1980-01-01", ""])
                w.writerow(["p2", "1980-01-01", ""])
                w.writerow(["p3", "1980-01-01", ""])
            with (root / "conditions.csv").open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"])
                for pid in ("p1", "p2", "p3"):
                    w.writerow(["2015-01-01", "", pid, "44054006", "Diabetes"])
            with (root / "medications.csv").open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"])
                w.writerow(["2018-01-01T00:00:00Z", "", "p1", "111", "Glucophage XR 500 MG Oral Tablet"])
                w.writerow(["2018-01-01T00:00:00Z", "", "p2", "222", "Janumet 50/500 MG Oral Tablet"])
                w.writerow(["2018-01-01T00:00:00Z", "", "p3", "333", "Atorvastatin 20 MG Oral Tablet"])
            with (root / "observations.csv").open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["DATE", "PATIENT", "CODE", "DESCRIPTION", "VALUE", "UNITS"])
                for pid in ("p1", "p2", "p3"):
                    w.writerow(["2018-02-01T00:00:00Z", pid, "4548-4", "HbA1c", "6.2", "%"])

            res = verify.compute_research_count(root)
            self.assertEqual(res["adult_metformin_patients"], 2)
            self.assertEqual(res["research_count"], 2)


if __name__ == "__main__":
    unittest.main()

