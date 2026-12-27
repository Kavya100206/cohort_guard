"""Composable cohort query evaluation over clean DuckDB.

Filter types supported (AND semantics):
- {"type": "diagnosis", "code": "44054006"}
- {"type": "drug", "ingredient": "metformin"}
- {"type": "min_age_at_first_drug", "drug": "metformin", "years": 18}
- {"type": "lab", "loinc": "4548-4", "op": ">", "value": 5.7, "after_first_drug": "metformin"}
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Dict, List

import duckdb

VALID_OPS = {">", ">=", "<", "<=", "==", "="}
MAX_QUERY_AGE = 90
ALLOWED_TOP_LEVEL_KEYS = {"name", "filters"}
ALLOWED_FILTER_KEYS: Dict[str, set[str]] = {
    "diagnosis": {"type", "code"},
    "drug": {"type", "ingredient"},
    "min_age_at_first_drug": {"type", "drug", "years"},
    "lab": {"type", "loinc", "op", "value", "after_first_drug"},
}


class QuerySpecError(ValueError):
    """Raised when a query spec is invalid. Never echoes patient data."""


def validate_spec(spec: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Validate a JSON query specification without echoing data values."""
    if not isinstance(spec, dict):
        raise QuerySpecError("Query spec must be a JSON object.")
    if not set(spec.keys()).issubset(ALLOWED_TOP_LEVEL_KEYS):
        raise QuerySpecError("Query spec contains unknown top-level key.")
    filters = spec.get("filters")
    if not isinstance(filters, list) or len(filters) == 0:
        raise QuerySpecError("Query spec must include a non-empty 'filters' list.")

    cleaned: List[Dict[str, Any]] = []
    for idx, flt in enumerate(filters):
        if not isinstance(flt, dict):
            raise QuerySpecError(f"Filter at index {idx} must be a JSON object.")
        ftype = flt.get("type")
        if not isinstance(ftype, str) or ftype not in ALLOWED_FILTER_KEYS:
            raise QuerySpecError(f"Filter {idx} has unsupported type.")
        if not set(flt.keys()).issubset(ALLOWED_FILTER_KEYS[ftype]):
            raise QuerySpecError(f"Filter {idx} ('{ftype}') contains unknown key.")
        if ftype == "diagnosis":
            code = flt.get("code")
            if not isinstance(code, str) or not code.strip():
                raise QuerySpecError(f"Filter {idx} ('diagnosis') requires non-empty string 'code'.")
            cleaned.append({"type": "diagnosis", "code": code.strip()})
        elif ftype == "drug":
            ing = flt.get("ingredient")
            if not isinstance(ing, str) or not ing.strip():
                raise QuerySpecError(f"Filter {idx} ('drug') requires non-empty string 'ingredient'.")
            cleaned.append({"type": "drug", "ingredient": ing.strip().lower()})
        elif ftype == "min_age_at_first_drug":
            drug = flt.get("drug")
            years = flt.get("years")
            if not isinstance(drug, str) or not drug.strip():
                raise QuerySpecError(f"Filter {idx} ('min_age_at_first_drug') requires non-empty string 'drug'.")
            if isinstance(years, bool) or not isinstance(years, int) or years < 0 or years > MAX_QUERY_AGE:
                raise QuerySpecError(
                    f"Filter {idx} ('min_age_at_first_drug') requires integer 'years' in [0, {MAX_QUERY_AGE}]."
                )
            cleaned.append({"type": "min_age_at_first_drug", "drug": drug.strip().lower(), "years": years})
        elif ftype == "lab":
            loinc = flt.get("loinc")
            op = flt.get("op")
            value = flt.get("value")
            after_drug = flt.get("after_first_drug")
            if not isinstance(loinc, str) or not loinc.strip():
                raise QuerySpecError(f"Filter {idx} ('lab') requires non-empty string 'loinc'.")
            if not isinstance(op, str) or op not in VALID_OPS:
                raise QuerySpecError(f"Filter {idx} ('lab') has invalid operator.")
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
                raise QuerySpecError(f"Filter {idx} ('lab') requires finite numeric 'value'.")
            entry: Dict[str, Any] = {
                "type": "lab",
                "loinc": loinc.strip(),
                "op": "==" if op == "=" else op,
                "value": float(value),
            }
            if after_drug is not None:
                if not isinstance(after_drug, str) or not after_drug.strip():
                    raise QuerySpecError(f"Filter {idx} ('lab') 'after_first_drug' must be a non-empty string.")
                entry["after_first_drug"] = after_drug.strip().lower()
            cleaned.append(entry)

    return cleaned


def load_spec_file(path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise QuerySpecError("Failed to read or parse JSON query spec file.") from exc
    if not isinstance(data, dict):
        raise QuerySpecError("Query spec file must contain a JSON object.")
    return data


def evaluate_spec_duckdb(
    conn: duckdb.DuckDBPyConnection,
    spec: Dict[str, Any],
    *,
    exclude_flagged: bool = False,
) -> List[str]:
    """Evaluate a validated spec over clean DuckDB. Returns sorted matching pseudonymised patient IDs."""
    filters = validate_spec(spec)
    clauses: List[str] = []
    params: List[Any] = []

    for flt in filters:
        ftype = flt["type"]
        if ftype == "diagnosis":
            flag_sql = " AND NOT c.flag_stop_before_start AND NOT c.flag_after_death" if exclude_flagged else ""
            clauses.append(
                f"EXISTS (SELECT 1 FROM conditions c WHERE c.patient_id = p.patient_id AND c.code = ?{flag_sql})"
            )
            params.append(flt["code"])
        elif ftype == "drug":
            med_flag_sql = (
                " AND EXISTS ("
                "SELECT 1 FROM medications m "
                "WHERE m.patient_id = f.patient_id "
                "AND list_contains(string_split(COALESCE(m.ingredients, ''), '|'), f.ingredient) "
                "AND NOT m.flag_stop_before_start AND NOT m.flag_after_death"
                ")"
                if exclude_flagged
                else ""
            )
            clauses.append(
                f"EXISTS (SELECT 1 FROM first_drug_use f WHERE f.patient_id = p.patient_id AND f.ingredient = ?{med_flag_sql})"
            )
            params.append(flt["ingredient"])
        elif ftype == "min_age_at_first_drug":
            med_flag_sql = (
                " AND EXISTS ("
                "SELECT 1 FROM medications m "
                "WHERE m.patient_id = f.patient_id "
                "AND list_contains(string_split(COALESCE(m.ingredients, ''), '|'), f.ingredient) "
                "AND NOT m.flag_stop_before_start AND NOT m.flag_after_death"
                ")"
                if exclude_flagged
                else ""
            )
            clauses.append(
                "EXISTS (SELECT 1 FROM first_drug_use f WHERE f.patient_id = p.patient_id "
                f"AND f.ingredient = ? AND f.age_at_first_use >= ?{med_flag_sql})"
            )
            params.extend([flt["drug"], flt["years"]])
        elif ftype == "lab":
            op_sql = "=" if flt["op"] == "==" else flt["op"]
            if op_sql not in {">", ">=", "<", "<=", "="}:
                raise QuerySpecError("Unsupported comparison operator.")
            flag_sql = " AND NOT o.flag_after_death AND NOT o.flag_implausible" if exclude_flagged else ""
            after_drug = flt.get("after_first_drug")
            if after_drug is not None:
                med_flag_sql = (
                    " AND EXISTS ("
                    "SELECT 1 FROM medications m "
                    "WHERE m.patient_id = f.patient_id "
                    "AND list_contains(string_split(COALESCE(m.ingredients, ''), '|'), f.ingredient) "
                    "AND NOT m.flag_stop_before_start AND NOT m.flag_after_death"
                    ")"
                    if exclude_flagged
                    else ""
                )
                clauses.append(
                    "EXISTS ("
                    "SELECT 1 FROM observations o "
                    "JOIN first_drug_use f ON f.patient_id = o.patient_id AND f.ingredient = ? "
                    f"WHERE o.patient_id = p.patient_id AND o.code = ? AND o.value_num IS NOT NULL "
                    f"AND o.value_num {op_sql} ? AND o.obs_date > f.first_start_date{flag_sql}{med_flag_sql}"
                    ")"
                )
                params.extend([after_drug, flt["loinc"], flt["value"]])
            else:
                clauses.append(
                    "EXISTS ("
                    "SELECT 1 FROM observations o "
                    f"WHERE o.patient_id = p.patient_id AND o.code = ? AND o.value_num IS NOT NULL "
                    f"AND o.value_num {op_sql} ?{flag_sql}"
                    ")"
                )
                params.extend([flt["loinc"], flt["value"]])

    where_sql = " AND ".join(clauses)
    sql = f"SELECT p.patient_id FROM patients p WHERE {where_sql} ORDER BY p.patient_id"
    rows = conn.execute(sql, params).fetchall()
    return [r[0] for r in rows]


def format_flagged_comparison(count_with_flags: int, count_without_flags: int) -> Dict[str, Any]:
    """Format research count with/without flagged rows per strict suppression rules.

    - Suppress any count < 10.
    - If the two counts differ by 1..9, suppress the second count and omit any difference.
    """
    out: Dict[str, Any] = {
        "with_flagged_rows": "suppressed" if count_with_flags < 10 else count_with_flags,
    }
    diff = abs(count_with_flags - count_without_flags)
    if count_without_flags < 10 or (1 <= diff <= 9):
        out["without_flagged_rows"] = "suppressed"
    else:
        out["without_flagged_rows"] = count_without_flags
    return out
