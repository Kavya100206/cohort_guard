"""Count-only query API with small-cell suppression and optional query auditor.

Privacy guarantees:
- Returns aggregate counts only — never individual rows, patient IDs, or event dates.
- Refuses count < 10 (including 0) without revealing the suppressed value.
- Refuses complement disclosure when 1 <= (total_patients - count) <= 9.
- Validates filter specs strictly and never echoes patient data in errors.
- Supports optional Audit Expert linear-algebra query auditing (Step 9).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import duckdb

from clinical.cohort import QuerySpecError, evaluate_spec_duckdb, validate_spec
from clinical.privacy import DB_FILENAME

MIN_CELL_SIZE = 10

AuditorCheck = Callable[[Path, str, List[str], List[str]], Tuple[bool, Optional[str]]]


def get_db_metadata(conn: duckdb.DuckDBPyConnection) -> Tuple[str, int]:
    rows = dict(conn.execute("SELECT key, value FROM metadata").fetchall())
    ds_hash = rows.get("dataset_hash", "")
    patient_count = int(rows.get("patient_count", "0"))
    return ds_hash, patient_count


def query_counts(
    db_dir: Path,
    spec: Dict[str, Any],
    *,
    audit_enabled: bool = True,
    auditor_check: Optional[AuditorCheck] = None,
) -> Dict[str, Any]:
    """Execute a validated JSON query spec against clean.duckdb and return a privacy-safe dict.

    If `audit_enabled` is True and `auditor_check` is provided (or the default persistent
    auditor is installed), checks exact-disclosure safety before returning the count.
    Queries refused by the <10 or complement rule are NOT added to the audit history.
    """
    try:
        validate_spec(spec)
    except QuerySpecError as exc:
        return {"status": "refused", "reason": str(exc)}

    db_path = db_dir / DB_FILENAME
    if not db_path.is_file():
        return {"status": "error", "reason": "Clean database not found."}

    conn = duckdb.connect(str(db_path), read_only=True)
    try:
        ds_hash, total_patients = get_db_metadata(conn)
        matched_ids = evaluate_spec_duckdb(conn, spec)
        count = len(matched_ids)
        if count < MIN_CELL_SIZE:
            return {
                "status": "refused",
                "reason": "Count suppressed (below minimum cell size).",
            }
        complement = total_patients - count
        if 1 <= complement < MIN_CELL_SIZE:
            return {
                "status": "refused",
                "reason": "Complement count suppressed (would isolate a small group).",
            }

        if audit_enabled:
            check_fn = auditor_check
            if check_fn is None:
                try:
                    from clinical.audit import check_and_record_query

                    check_fn = check_and_record_query
                except ImportError:
                    check_fn = None
            if check_fn is not None:
                all_patient_ids = [
                    r[0]
                    for r in conn.execute(
                        "SELECT patient_id FROM patients ORDER BY patient_id"
                    ).fetchall()
                ]
                allowed, refuse_reason = check_fn(db_dir, ds_hash, all_patient_ids, matched_ids)
                if not allowed:
                    return {
                        "status": "refused",
                        "reason": refuse_reason or "Query refused by disclosure auditor.",
                    }

        return {"status": "ok", "count": count}
    finally:
        conn.close()
