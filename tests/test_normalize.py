"""Tests for normalization rules."""

from __future__ import annotations

import csv
import tempfile
import unittest
from datetime import date
from pathlib import Path

from clinical.ingest import ingest_folder
from clinical.normalize import (
    compute_age_years,
    normalize_drug_description,
    normalize_staged,
    normalize_unit_and_value,
    parse_calendar_date,
)


def _write_csv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)


class TestNormalizeHelpers(unittest.TestCase):
    def test_calendar_date_no_tz_conversion(self) -> None:
        self.assertEqual(parse_calendar_date("2020-05-01T23:59:59Z"), date(2020, 5, 1))
        self.assertEqual(parse_calendar_date("2020-05-01T23:59:59-05:00"), date(2020, 5, 1))
        self.assertEqual(parse_calendar_date("2020-05-01 08:15:30"), date(2020, 5, 1))
        self.assertEqual(parse_calendar_date("2020-05-01T08:15:30.123Z"), date(2020, 5, 1))
        self.assertEqual(parse_calendar_date("2020-05-01"), date(2020, 5, 1))
        self.assertIsNone(parse_calendar_date("2020-02-30"))
        self.assertIsNone(parse_calendar_date("2020-13-01"))
        self.assertIsNone(parse_calendar_date("2020-05-01GARBAGE"))
        self.assertIsNone(parse_calendar_date("2020-05-01T99:00:00Z"))
        self.assertIsNone(parse_calendar_date("2020-05-01T12:00:00Zextra"))
        self.assertIsNone(parse_calendar_date("2020-05-01T12:00:00+25:00"))
        self.assertIsNone(parse_calendar_date("not-a-date"))

    def test_age_years_leap_day(self) -> None:
        self.assertEqual(compute_age_years(date(2000, 2, 29), date(2018, 2, 28)), 17)
        self.assertEqual(compute_age_years(date(2000, 2, 29), date(2018, 3, 1)), 18)
        self.assertEqual(compute_age_years(date(1990, 6, 15), date(2008, 6, 14)), 17)
        self.assertEqual(compute_age_years(date(1990, 6, 15), date(2008, 6, 15)), 18)

    def test_drug_normalization_brands_combos_case(self) -> None:
        ings, ok = normalize_drug_description(
            "24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet"
        )
        self.assertTrue(ok)
        self.assertEqual(ings, ("metformin",))

        ings, ok = normalize_drug_description(
            "sitagliptin 50 MG / metformin hydrochloride 500 MG Oral Tablet [Janumet]"
        )
        self.assertTrue(ok)
        self.assertIn("metformin", ings)
        self.assertIn("sitagliptin", ings)

        ings, ok = normalize_drug_description("Glucophage XR 500 MG Oral Tablet")
        self.assertTrue(ok)
        self.assertEqual(ings, ("metformin",))

        ings, ok = normalize_drug_description("Carbamazepine[Tegretol]")
        self.assertTrue(ok)
        self.assertEqual(ings, ("carbamazepine",))

        ings, ok = normalize_drug_description("amLODIPine 2.5 MG Oral Tablet")
        self.assertTrue(ok)
        self.assertEqual(ings, ("amlodipine",))

        ings, ok = normalize_drug_description("Yaz 28 Day Pack")
        self.assertTrue(ok)
        self.assertIn("drospirenone", ings)

        ings, ok = normalize_drug_description("10 ML Furosemide 10 MG/ML Injection")
        self.assertTrue(ok)
        self.assertEqual(ings, ("furosemide",))

        ings, ok = normalize_drug_description("Sodium Chloride 9 MG/ML Injectable Solution")
        self.assertTrue(ok)
        self.assertEqual(ings, ("sodium chloride",))

    def test_unrecognised_drug_flagged_but_metformin_still_counts(self) -> None:
        ings, ok = normalize_drug_description("MysteryPill 123")
        self.assertFalse(ok)
        self.assertNotIn("metformin", ings)

        ings, ok = normalize_drug_description("UnknownCombo 50 MG / metformin hydrochloride 500 MG Oral Tablet")
        self.assertFalse(ok)
        self.assertIn("metformin", ings)

        ings, ok = normalize_drug_description("SuperMetforminSpecial 500 MG")
        self.assertFalse(ok)
        self.assertIn("metformin", ings)

    def test_unit_normalization_and_reject(self) -> None:
        u, v, txt, err = normalize_unit_and_value("4548-4", "mmol/mol", "39")
        self.assertIsNone(err)
        self.assertEqual(u, "%")
        self.assertAlmostEqual(v or 0.0, 0.09148 * 39 + 2.152, places=6)
        self.assertIsNone(txt)

        _, _, _, err = normalize_unit_and_value("4548-4", "mg/dL", "6.2")
        self.assertEqual(err, "UNKNOWN_UNIT")

        _, _, _, err = normalize_unit_and_value("4548-4", "", "6.2")
        self.assertEqual(err, "UNKNOWN_UNIT")

        u, v, _, err = normalize_unit_and_value("10834-0", "g/dL", "3.2")
        self.assertIsNone(err)
        self.assertEqual(u, "g/L")
        self.assertAlmostEqual(v or 0.0, 32.0, places=6)

        u, v, txt, err = normalize_unit_and_value("99999-9", "", "Positive")
        self.assertIsNone(err)
        self.assertIsNone(v)
        self.assertEqual(txt, "Positive")

    def test_unit_matching_case_insensitive(self) -> None:
        u, v, _, err = normalize_unit_and_value("4548-4", "MMOL/MOL", "39")
        self.assertIsNone(err)
        self.assertEqual(u, "%")
        self.assertAlmostEqual(v or 0.0, 0.09148 * 39 + 2.152, places=6)

        u, v, _, err = normalize_unit_and_value("10834-0", "g/dl", "3.2")
        self.assertIsNone(err)
        self.assertEqual(u, "g/L")
        self.assertAlmostEqual(v or 0.0, 32.0, places=6)

        u, v, _, err = normalize_unit_and_value("6768-6", "[iu]/l", "75")
        self.assertIsNone(err)
        self.assertEqual(u, "U/L")
        self.assertAlmostEqual(v or 0.0, 75.0, places=6)

        u, v, _, err = normalize_unit_and_value("1742-6", "u/l", "40")
        self.assertIsNone(err)
        self.assertEqual(u, "U/L")
        self.assertAlmostEqual(v or 0.0, 40.0, places=6)

    def test_reject_non_finite_lab_values(self) -> None:
        for bad in ("NaN", "nan", "inf", "-inf", "Infinity", "1e500"):
            for loinc, unit in (("4548-4", "%"), ("4548-4", "mmol/mol"), ("99999-9", "mg/dL")):
                u, v, txt, err = normalize_unit_and_value(loinc, unit, bad)
                self.assertEqual(err, "NON_FINITE_VALUE")
                self.assertEqual(u, "")
                self.assertIsNone(v)
                self.assertIsNone(txt)

    def test_pipeline_rejects_non_finite_observation_and_balances(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_csv(
                root / "patients.csv",
                ["Id", "BIRTHDATE", "DEATHDATE", "STATE"],
                [["p1", "1990-01-01", "", "MA"]],
            )
            _write_csv(
                root / "conditions.csv",
                ["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"],
                [],
            )
            _write_csv(
                root / "medications.csv",
                ["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"],
                [],
            )
            _write_csv(
                root / "observations.csv",
                ["DATE", "PATIENT", "CODE", "DESCRIPTION", "VALUE", "UNITS"],
                [
                    ["2020-01-01T00:00:00Z", "p1", "4548-4", "HbA1c", "NaN", "%"],
                    ["2020-01-02T00:00:00Z", "p1", "4548-4", "HbA1c", "inf", "%"],
                    ["2020-01-03T00:00:00Z", "p1", "4548-4", "HbA1c", "-inf", "mmol/mol"],
                    ["2020-01-04T00:00:00Z", "p1", "4548-4", "HbA1c", "6.2", "%"],
                ],
            )
            norm = normalize_staged(ingest_folder(root))
            acc = norm.accounting["observations.csv"]
            acc.assert_balanced()
            self.assertEqual(acc.rows_read, 4)
            self.assertEqual(acc.kept, 1)
            self.assertEqual(acc.rejected, 3)
            self.assertEqual(acc.rejected_by_reason.get("NON_FINITE_VALUE"), 3)


class TestNormalizePipeline(unittest.TestCase):
    def test_all_rules_and_flags_and_accounting(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_csv(
                root / "patients.csv",
                ["Id", "BIRTHDATE", "DEATHDATE", "FIRST", "LAST", "STATE"],
                [
                    ["p1", "1920-01-01", "2020-01-01", "Alice", "One", "MA"],
                    ["p2", "2000-02-29", "", "Bob", "Two", "MA"],
                    ["p3", "bad-date", "", "Eve", "Bad", "MA"],
                ],
            )
            _write_csv(
                root / "conditions.csv",
                ["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"],
                [
                    ["2015-01-01", "", "p1", "44054006", "Diabetes"],
                    ["2015-01-01", "", "unknown-pt", "44054006", "Diabetes"],
                    ["1919-12-31", "", "p1", "44054006", "Diabetes"],
                ],
            )
            _write_csv(
                root / "medications.csv",
                ["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"],
                [
                    ["2016-01-01T00:00:00Z", "2015-12-01T00:00:00Z", "p1", "860975", "Metformin hydrochloride 500 MG"],
                    ["2021-01-01T00:00:00Z", "", "p1", "860975", "Metformin hydrochloride 500 MG"],
                    ["2018-03-01T00:00:00Z", "", "p2", "860975", "sitagliptin 50 MG / metformin 500 MG Oral Tablet"],
                    ["2018-03-01T00:00:00Z", "", "p2", "", "No code"],
                ],
            )
            _write_csv(
                root / "observations.csv",
                ["DATE", "PATIENT", "CODE", "DESCRIPTION", "VALUE", "UNITS"],
                [
                    ["2016-02-01T00:00:00Z", "p1", "4548-4", "HbA1c", "6.1", "%"],
                    ["2016-02-01T00:00:00Z", "p1", "4548-4", "HbA1c", "6.5", "%"],  # same day diff value: keep!
                    ["2016-02-02T00:00:00Z", "p1", "4548-4", "HbA1c", "39", "mmol/mol"],
                    ["2016-02-03T00:00:00Z", "p1", "4548-4", "HbA1c", "6.0", "mg/dL"],  # wrong unit: reject!
                    ["2016-02-04T00:00:00Z", "p1", "4548-4", "HbA1c", "2.5", "%"],  # implausible: flag, keep!
                    ["2016-02-30T00:00:00Z", "p1", "4548-4", "HbA1c", "6.0", "%"],  # impossible date: reject!
                    ["2016-02-05T00:00:00Z", "p1", "33914-3", "eGFR", "60", "mL/min"],
                    ["2016-02-06T00:00:00Z", "p1", "33914-3", "eGFR", "60", "mL/min/{1.73_m2}"],
                ],
            )
            norm = normalize_staged(ingest_folder(root))
            self.assertEqual(len(norm.patients), 2)
            self.assertEqual(len(norm.conditions), 1)
            self.assertEqual(len(norm.medications), 3)
            self.assertEqual(norm.accounting["medications.csv"].flagged_by_reason["STOP_BEFORE_START"], 1)
            self.assertEqual(norm.accounting["medications.csv"].flagged_by_reason["AFTER_DEATH"], 1)
            # p1 was 96 at first metformin -> capped to 90!
            self.assertEqual(norm.first_drug_use[("p1", "metformin")][1], 90)
            # p2 born 2000-02-29, started 2018-03-01 -> age 18!
            self.assertEqual(norm.first_drug_use[("p2", "metformin")][1], 18)

            # Observations: 6 kept (2 same-day %, 1 converted mmol/mol, 1 implausible %, 2 eGFR), 2 rejected.
            self.assertEqual(len(norm.observations), 6)
            self.assertEqual(norm.accounting["observations.csv"].rejected, 2)
            self.assertEqual(norm.accounting["observations.csv"].flagged_by_reason["IMPLAUSIBLE_VALUE"], 1)
            self.assertIn("33914-3", norm.multi_unit_loinc_codes)
            for acc in norm.accounting.values():
                acc.assert_balanced()


if __name__ == "__main__":
    unittest.main()
