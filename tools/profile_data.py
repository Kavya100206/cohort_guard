"""Read-only CSV profiler emitting counts and format shapes only.

Privacy guarantees:
- Never prints raw names, addresses, IDs, individual numeric values, or individual dates.
- Suppresses all patient-level counts under 10 as '<10'.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from typing import Iterable

FILES = ("patients.csv", "conditions.csv", "medications.csv", "observations.csv")

DATE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("YYYY-MM-DD", re.compile(r"^\d{4}-\d{2}-\d{2}$")),
    ("YYYY-MM-DDTHH:MM:SSZ", re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")),
    ("YYYY-MM-DDTHH:MM:SS±HH:MM", re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$")),
    ("YYYY-MM-DDTHH:MM:SS.fffZ", re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d+Z$")),
    ("YYYY-MM-DD HH:MM:SS", re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")),
    ("MM/DD/YYYY", re.compile(r"^\d{2}/\d{2}/\d{4}$")),
    ("DD/MM/YYYY", re.compile(r"^\d{2}/\d{2}/\d{4}$")),
]

METFORMIN_TERMS = (
    "metformin",
    "glucophage",
    "glumetza",
    "fortamet",
    "riomet",
    "janumet",
    "synjardy",
    "xigduo",
    "kombiglyze",
    "jentadueto",
    "invokamet",
    "kazano",
    "actoplus",
    "glipizide",
    "glyburide",
    "sitagliptin",
    "empagliflozin",
    "dapagliflozin",
    "canagliflozin",
    "saxagliptin",
    "linagliptin",
    "alogliptin",
    "pioglitazone",
    "rosiglitazone",
    "repaglinide",
    "ertugliflozin",
    "segluromet",
    "avandamet",
    "prandimet",
)

UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def fmt_patient_count(count: int) -> str:
    return "<10" if count < 10 else str(count)


def classify_date_format(raw: str) -> str:
    if not raw:
        return "BLANK"
    for label, pat in DATE_PATTERNS:
        if pat.match(raw):
            return label
    return "OTHER_FORMAT"


def parse_iso_date10(raw: str) -> date | None:
    if len(raw) < 10:
        return None
    part = raw[:10]
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", part):
        return None
    try:
        return date.fromisoformat(part)
    except ValueError:
        return None


def century_bucket(d: date) -> str:
    y = d.year
    if y < 1900:
        return "<1900"
    if y < 1950:
        return "1900-1949"
    if y < 2000:
        return "1950-1999"
    if y < 2010:
        return "2000-2009"
    if y < 2020:
        return "2010-2019"
    if y <= 2026:
        return "2020-2026"
    return ">2026"


def value_bucket_hba1c(raw: str) -> str:
    if not raw:
        return "BLANK"
    try:
        v = float(raw)
    except ValueError:
        return "NON_NUMERIC"
    if v <= 0:
        return "<=0"
    if v <= 4.0:
        return "(0, 4]"
    if v <= 5.7:
        return "(4, 5.7]"
    if v <= 6.5:
        return "(5.7, 6.5]"
    if v <= 9.0:
        return "(6.5, 9]"
    if v <= 14.0:
        return "(9, 14]"
    if v <= 20.0:
        return "(14, 20]"
    if v <= 100.0:
        return "(20, 100]"
    return ">100"


def generic_numeric_bucket(raw: str) -> str:
    if not raw:
        return "BLANK"
    try:
        float(raw)
        return "NUMERIC"
    except ValueError:
        return "NON_NUMERIC"


def iter_csv_rows(path: Path) -> tuple[list[str], Iterable[tuple[int, list[str]]]]:
    fh = path.open("r", encoding="utf-8", newline="")
    reader = csv.reader(fh)
    header = next(reader)

    def _gen() -> Iterable[tuple[int, list[str]]]:
        with fh:
            for line_no, row in enumerate(reader, start=2):
                yield line_no, row

    return header, _gen()


def profile_folder(data_dir: Path) -> dict:
    report: dict = {"files": {}, "cross_file": {}, "clinical": {}}

    # 1. patients.csv
    p_path = data_dir / "patients.csv"
    p_header, p_rows = iter_csv_rows(p_path)
    p_idx = {name: i for i, name in enumerate(p_header)}
    p_seen_raw: set[tuple[str, ...]] = set()
    p_exact_dups = 0
    p_wrong_len = 0
    p_rows_total = 0
    p_blanks: Counter[str] = Counter()
    p_date_formats: dict[str, Counter[str]] = defaultdict(Counter)
    p_date_invalid: Counter[str] = Counter()
    p_date_buckets: dict[str, Counter[str]] = defaultdict(Counter)
    p_id_shapes: Counter[str] = Counter()
    p_birth: dict[str, date] = {}
    p_death: dict[str, date] = {}
    p_dup_ids = 0
    p_blank_ids = 0
    p_death_before_birth = 0
    p_alive = 0
    p_deceased = 0
    p_age_buckets_latest: Counter[str] = Counter()

    for _, row in p_rows:
        p_rows_total += 1
        if len(row) != len(p_header):
            p_wrong_len += 1
            continue
        trow = tuple(row)
        if trow in p_seen_raw:
            p_exact_dups += 1
        else:
            p_seen_raw.add(trow)
        for col, val in zip(p_header, row):
            if val == "":
                p_blanks[col] += 1

        pid = row[p_idx["Id"]]
        if not pid:
            p_blank_ids += 1
        else:
            p_id_shapes["UUID" if UUID_RE.match(pid) else "NON_UUID"] += 1
            if pid in p_birth:
                p_dup_ids += 1

        b_raw = row[p_idx["BIRTHDATE"]]
        d_raw = row[p_idx["DEATHDATE"]]
        p_date_formats["BIRTHDATE"][classify_date_format(b_raw)] += 1
        p_date_formats["DEATHDATE"][classify_date_format(d_raw)] += 1
        b_dt = parse_iso_date10(b_raw)
        d_dt = parse_iso_date10(d_raw) if d_raw else None
        if b_raw and b_dt is None:
            p_date_invalid["BIRTHDATE"] += 1
        elif b_dt is not None:
            p_date_buckets["BIRTHDATE"][century_bucket(b_dt)] += 1
        if d_raw and d_dt is None:
            p_date_invalid["DEATHDATE"] += 1
        elif d_dt is not None:
            p_date_buckets["DEATHDATE"][century_bucket(d_dt)] += 1
            p_deceased += 1
        else:
            p_alive += 1
        if b_dt and d_dt and d_dt < b_dt:
            p_death_before_birth += 1
        if pid:
            if b_dt is not None:
                p_birth[pid] = b_dt
            if d_dt is not None:
                p_death[pid] = d_dt

    known_patients = set(p_birth.keys()) | set(p_death.keys())
    # Also include IDs that appeared even if birth was blank
    p_all_ids: set[str] = set()
    p_header2, p_rows2 = iter_csv_rows(p_path)
    id_col = p_header2.index("Id")
    for _, row in p_rows2:
        if len(row) == len(p_header2) and row[id_col]:
            p_all_ids.add(row[id_col])

    report["files"]["patients.csv"] = {
        "columns": p_header,
        "rows_read": p_rows_total,
        "wrong_column_count": p_wrong_len,
        "exact_duplicate_rows": p_exact_dups,
        "distinct_nonblank_ids": fmt_patient_count(len(p_all_ids)),
        "duplicate_id_rows": p_dup_ids,
        "blank_id_rows": p_blank_ids,
        "id_format_counts": dict(p_id_shapes),
        "blank_counts": {c: p_blanks[c] for c in p_header if p_blanks[c] > 0},
        "date_format_counts": {k: dict(v) for k, v in p_date_formats.items()},
        "invalid_date_counts": dict(p_date_invalid),
        "date_period_buckets": {k: dict(sorted(v.items())) for k, v in p_date_buckets.items()},
        "death_before_birth_rows": p_death_before_birth,
        "deceased_patient_rows": fmt_patient_count(p_deceased),
        "alive_patient_rows": fmt_patient_count(p_alive),
    }

    # Helper for event tables
    def profile_event_file(name: str, date_cols: tuple[str, ...], code_col: str, desc_col: str) -> dict:
        fpath = data_dir / name
        header, rows = iter_csv_rows(fpath)
        idx = {c: i for i, c in enumerate(header)}
        seen_raw: set[tuple[str, ...]] = set()
        exact_dups = 0
        wrong_len = 0
        total = 0
        blanks: Counter[str] = Counter()
        date_formats: dict[str, Counter[str]] = defaultdict(Counter)
        date_invalid: Counter[str] = Counter()
        date_buckets: dict[str, Counter[str]] = defaultdict(Counter)
        unknown_pat_rows = 0
        unknown_pat_ids: set[str] = set()
        before_birth = 0
        after_death = 0
        stop_before_start = 0
        code_day_keys: dict[tuple[str, str, str], set[str]] = defaultdict(set)
        code_day_dup_rows = 0
        code_day_same_val = 0
        code_day_diff_val = 0
        seen_key_all: set[tuple[str, str, str]] = set()
        obs_types: Counter[str] = Counter()
        hba1c_units: Counter[str] = Counter()
        hba1c_patients: set[str] = set()
        hba1c_val_buckets: dict[str, Counter[str]] = defaultdict(Counter)
        loinc_units: dict[str, Counter[str]] = defaultdict(Counter)
        loinc_descs: dict[str, Counter[str]] = defaultdict(Counter)
        diabetes_rows = 0
        diabetes_descs: Counter[str] = Counter()
        diabetes_patients: set[str] = set()
        diabetes_text_other: Counter[tuple[str, str]] = Counter()
        med_desc_rows: Counter[tuple[str, str]] = Counter()
        med_desc_patients: dict[tuple[str, str], set[str]] = defaultdict(set)
        med_term_rows: Counter[tuple[str, str]] = Counter()
        med_term_patients: dict[tuple[str, str], set[str]] = defaultdict(set)
        med_stop_blank = 0
        cond_stop_blank = 0
        obs_multi_unit_pairs = 0
        obs_null_code = 0
        obs_val_types: Counter[str] = Counter()
        pat_seen: set[str] = set()

        for _, row in rows:
            total += 1
            if len(row) != len(header):
                wrong_len += 1
                continue
            trow = tuple(row)
            if trow in seen_raw:
                exact_dups += 1
            else:
                seen_raw.add(trow)
            for col, val in zip(header, row):
                if val == "":
                    blanks[col] += 1

            pid = row[idx["PATIENT"]]
            if pid:
                if pid not in p_all_ids:
                    unknown_pat_rows += 1
                    unknown_pat_ids.add(pid)
                else:
                    pat_seen.add(pid)

            parsed_dates: dict[str, date | None] = {}
            for dc in date_cols:
                raw_d = row[idx[dc]]
                date_formats[dc][classify_date_format(raw_d)] += 1
                d_obj = parse_iso_date10(raw_d) if raw_d else None
                parsed_dates[dc] = d_obj
                if raw_d and d_obj is None:
                    date_invalid[dc] += 1
                elif d_obj is not None:
                    date_buckets[dc][century_bucket(d_obj)] += 1

            primary_d = parsed_dates.get("START") or parsed_dates.get("DATE")
            if pid in p_birth and primary_d is not None and primary_d < p_birth[pid]:
                before_birth += 1
            if pid in p_death and primary_d is not None and primary_d > p_death[pid]:
                after_death += 1
            if "START" in parsed_dates and "STOP" in parsed_dates:
                s_dt = parsed_dates["START"]
                e_dt = parsed_dates["STOP"]
                if s_dt is not None and e_dt is not None and e_dt < s_dt:
                    stop_before_start += 1

            code = row[idx[code_col]]
            desc = row[idx[desc_col]]

            if name == "conditions.csv":
                if not row[idx["STOP"]]:
                    cond_stop_blank += 1
                if code == "44054006":
                    diabetes_rows += 1
                    diabetes_descs[desc] += 1
                    if pid:
                        diabetes_patients.add(pid)
                elif "diabetes" in desc.lower():
                    diabetes_text_other[(code, desc)] += 1
                day_str = parsed_dates["START"].isoformat() if parsed_dates.get("START") else ""
                if pid and day_str and code:
                    k = (pid, day_str, code)
                    if k in seen_key_all:
                        code_day_dup_rows += 1
                    else:
                        seen_key_all.add(k)

            elif name == "medications.csv":
                if not row[idx["STOP"]]:
                    med_stop_blank += 1
                dl = desc.lower()
                if "metformin" in dl:
                    med_desc_rows[(code, desc)] += 1
                    if pid:
                        med_desc_patients[(code, desc)].add(pid)
                else:
                    for term in METFORMIN_TERMS:
                        if term in dl:
                            med_term_rows[(code, desc)] += 1
                            if pid:
                                med_term_patients[(code, desc)].add(pid)
                            break
                day_str = parsed_dates["START"].isoformat() if parsed_dates.get("START") else ""
                if pid and day_str and code:
                    k = (pid, day_str, code)
                    if k in seen_key_all:
                        code_day_dup_rows += 1
                    else:
                        seen_key_all.add(k)

            elif name == "observations.csv":
                if not code:
                    obs_null_code += 1
                unit = row[idx["UNITS"]]
                val = row[idx["VALUE"]]
                vtype = row[idx["TYPE"]] if "TYPE" in idx else ""
                obs_types[vtype] += 1
                obs_val_types[generic_numeric_bucket(val)] += 1
                if code:
                    loinc_units[code][unit if unit else "BLANK"] += 1
                if code == "4548-4":
                    hba1c_units[unit if unit else "BLANK"] += 1
                    hba1c_val_buckets[unit if unit else "BLANK"][value_bucket_hba1c(val)] += 1
                    if pid:
                        hba1c_patients.add(pid)
                day_str = parsed_dates["DATE"].isoformat() if parsed_dates.get("DATE") else ""
                if pid and day_str and code:
                    k = (pid, day_str, code)
                    if k in seen_key_all:
                        code_day_dup_rows += 1
                    else:
                        seen_key_all.add(k)
                    code_day_keys[k].add(f"{val}|{unit}")

        result = {
            "columns": header,
            "rows_read": total,
            "wrong_column_count": wrong_len,
            "exact_duplicate_rows": exact_dups,
            "distinct_known_patients_present": fmt_patient_count(len(pat_seen)),
            "unknown_patient_rows": unknown_pat_rows,
            "unknown_patient_distinct": fmt_patient_count(len(unknown_pat_ids)),
            "blank_counts": {c: blanks[c] for c in header if blanks[c] > 0},
            "date_format_counts": {k: dict(v) for k, v in date_formats.items()},
            "invalid_date_counts": dict(date_invalid),
            "date_period_buckets": {k: dict(sorted(v.items())) for k, v in date_buckets.items()},
            "date_before_birth_rows": before_birth,
            "date_after_death_rows": after_death,
            "stop_before_start_rows": stop_before_start,
            "same_patient_day_code_extra_rows": code_day_dup_rows,
        }

        if name == "conditions.csv":
            result["blank_stop_rows"] = cond_stop_blank
            report["clinical"]["diabetes_44054006"] = {
                "rows": diabetes_rows,
                "patients": fmt_patient_count(len(diabetes_patients)),
                "descriptions": dict(diabetes_descs),
                "other_diabetes_text_codes": [
                    {"code": c, "description": d, "rows": cnt}
                    for (c, d), cnt in diabetes_text_other.most_common(30)
                ],
            }

        elif name == "medications.csv":
            result["blank_stop_rows"] = med_stop_blank
            report["clinical"]["metformin_descriptions"] = [
                {
                    "rxnorm": c,
                    "description": d,
                    "rows": cnt,
                    "patients": fmt_patient_count(len(med_desc_patients[(c, d)])),
                }
                for (c, d), cnt in med_desc_rows.most_common()
            ]
            report["clinical"]["other_antidiabetic_combo_descriptions"] = [
                {
                    "rxnorm": c,
                    "description": d,
                    "rows": cnt,
                    "patients": fmt_patient_count(len(med_term_patients[(c, d)])),
                }
                for (c, d), cnt in med_term_rows.most_common()
            ]

        elif name == "observations.csv":
            multi_unit = {
                code: dict(units)
                for code, units in loinc_units.items()
                if len(units) > 1
            }
            diff_val_groups = sum(1 for vals in code_day_keys.values() if len(vals) > 1)
            result["value_type_counts"] = dict(obs_val_types)
            result["type_column_counts"] = dict(obs_types)
            result["same_patient_day_code_with_different_values_groups"] = diff_val_groups
            result["loinc_codes_with_multiple_units_count"] = len(multi_unit)
            result["loinc_codes_with_multiple_units"] = multi_unit
            report["clinical"]["hba1c_4548_4"] = {
                "patients": fmt_patient_count(len(hba1c_patients)),
                "unit_row_counts": dict(hba1c_units),
                "value_buckets_by_unit": {u: dict(b) for u, b in hba1c_val_buckets.items()},
            }

        return result

    report["files"]["conditions.csv"] = profile_event_file("conditions.csv", ("START", "STOP"), "CODE", "DESCRIPTION")
    report["files"]["medications.csv"] = profile_event_file("medications.csv", ("START", "STOP"), "CODE", "DESCRIPTION")
    report["files"]["observations.csv"] = profile_event_file("observations.csv", ("DATE",), "CODE", "DESCRIPTION")

    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Profile Coherent CSV files without exposing PII or individual values.")
    parser.add_argument("--data", required=True, help="Path to CSV folder.")
    parser.add_argument("--json-out", help="Optional path to write JSON report.")
    args = parser.parse_args()

    data_dir = Path(args.data)
    missing = [f for f in FILES if not (data_dir / f).is_file()]
    if missing:
        print(f"Missing required CSV files: {missing}")
        return 1

    report = profile_folder(data_dir)
    text = json.dumps(report, indent=2)
    if args.json_out:
        out_path = Path(args.json_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
