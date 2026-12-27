"""Differencing attacker using ONLY the public count-only query API.

No direct DuckDB reads and no hardcoded patient IDs.
Strategy:
1. Sweep HbA1c (LOINC 4548-4) '>' thresholds via `query_counts`.
2. When two legal counts differ by > 1, optionally bisect to locate two legal
   thresholds (t_low, t_high) whose counts differ by exactly 1.
3. Repeat the pair with a target diagnosis filter (default SNOMED 44054006).
   If both diagnosis-filtered queries are legal, subtracting them reveals
   whether that single isolated patient has the diagnosis (YES / NO).
4. Prints zero identifiers — only query outcomes, counts, and learned YES/NO.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from clinical.api import query_counts

DEFAULT_LOINC = "4548-4"
DEFAULT_DIAGNOSIS = "44054006"


def _lab_spec(loinc: str, threshold: float, diagnosis: Optional[str] = None) -> Dict[str, Any]:
    filters: List[Dict[str, Any]] = [
        {"type": "lab", "loinc": loinc, "op": ">", "value": round(threshold, 4)}
    ]
    if diagnosis is not None:
        filters.insert(0, {"type": "diagnosis", "code": diagnosis})
    return {"filters": filters}


def _is_auditor_refusal(res: Dict[str, Any]) -> bool:
    return res.get("status") == "refused" and "auditor" in str(res.get("reason", "")).lower()


def run_differencing_attack(
    db_dir: Path,
    *,
    audit_enabled: bool = False,
    loinc: str = DEFAULT_LOINC,
    diagnosis: str = DEFAULT_DIAGNOSIS,
    min_threshold: float = 5.0,
    max_threshold: float = 12.0,
    step: float = 0.1,
    max_queries: int = 200,
) -> Dict[str, Any]:
    """Attempt a differencing attack using only `clinical.api.query_counts`."""
    queries_sent = 0
    auditor_refusals = 0
    suppressed_refusals = 0
    cache: Dict[Tuple[float, Optional[str]], Dict[str, Any]] = {}

    def ask(threshold: float, dx: Optional[str] = None) -> Dict[str, Any]:
        nonlocal queries_sent, auditor_refusals, suppressed_refusals
        key = (round(threshold, 4), dx)
        if key in cache:
            return cache[key]
        if queries_sent >= max_queries:
            return {"status": "stopped", "reason": "query_budget_exhausted"}
        queries_sent += 1
        res = query_counts(db_dir, _lab_spec(loinc, key[0], dx), audit_enabled=audit_enabled)
        if res.get("status") == "refused":
            if _is_auditor_refusal(res):
                auditor_refusals += 1
            else:
                suppressed_refusals += 1
        cache[key] = res
        return res

    def try_pair(t_low: float, t_high: float, c_low: int, c_high: int) -> Optional[Dict[str, Any]]:
        if c_low - c_high != 1:
            return None
        r_low_dx = ask(t_low, diagnosis)
        if _is_auditor_refusal(r_low_dx):
            return {
                "status": "blocked",
                "audit_enabled": audit_enabled,
                "reason": "Disclosure auditor refused the diagnosis-filtered differencing query.",
                "queries_sent": queries_sent,
                "auditor_refusals": auditor_refusals,
                "suppressed_refusals": suppressed_refusals,
            }
        r_high_dx = ask(t_high, diagnosis)
        if _is_auditor_refusal(r_high_dx):
            return {
                "status": "blocked",
                "audit_enabled": audit_enabled,
                "reason": "Disclosure auditor refused the second diagnosis-filtered differencing query.",
                "queries_sent": queries_sent,
                "auditor_refusals": auditor_refusals,
                "suppressed_refusals": suppressed_refusals,
            }
        if r_low_dx.get("status") == "ok" and r_high_dx.get("status") == "ok":
            diff_dx = int(r_low_dx["count"]) - int(r_high_dx["count"])
            if diff_dx in (0, 1):
                return {
                    "status": "leaked",
                    "audit_enabled": audit_enabled,
                    "loinc": loinc,
                    "target_diagnosis_code": diagnosis,
                    "isolated_patient_has_diagnosis": "yes" if diff_dx == 1 else "no",
                    "threshold_pair": [round(t_low, 4), round(t_high, 4)],
                    "base_counts": [c_low, c_high],
                    "diagnosis_counts": [int(r_low_dx["count"]), int(r_high_dx["count"])],
                    "queries_sent": queries_sent,
                    "auditor_refusals": auditor_refusals,
                    "suppressed_refusals": suppressed_refusals,
                }
        return None

    # Build sweep grid from min_threshold to max_threshold.
    grid: List[float] = []
    cur = min_threshold
    while cur <= max_threshold + 1e-9:
        grid.append(round(cur, 4))
        cur += step

    prev_legal: Optional[Tuple[float, int]] = None
    refinement_gaps: List[Tuple[float, int, float, int]] = []

    for t in grid:
        if queries_sent >= max_queries:
            break
        res = ask(t, None)
        if _is_auditor_refusal(res):
            return {
                "status": "blocked",
                "audit_enabled": audit_enabled,
                "reason": "Disclosure auditor refused a baseline threshold query before a single patient could be isolated.",
                "queries_sent": queries_sent,
                "auditor_refusals": auditor_refusals,
                "suppressed_refusals": suppressed_refusals,
            }
        if res.get("status") != "ok":
            continue
        count = int(res["count"])
        if prev_legal is not None:
            t_prev, c_prev = prev_legal
            diff = c_prev - count
            if diff == 1:
                outcome = try_pair(t_prev, t, c_prev, count)
                if outcome is not None:
                    return outcome
            elif diff > 1:
                refinement_gaps.append((t_prev, c_prev, t, count))
        prev_legal = (t, count)

    # Adaptive binary refinement on gaps where count dropped by > 1.
    for t_lo, c_lo, t_hi, c_hi in refinement_gaps:
        lo, lo_c, hi, hi_c = t_lo, c_lo, t_hi, c_hi
        for _ in range(10):
            if queries_sent >= max_queries or hi - lo < 0.001:
                break
            mid = round((lo + hi) / 2.0, 4)
            res = ask(mid, None)
            if _is_auditor_refusal(res):
                return {
                    "status": "blocked",
                    "audit_enabled": audit_enabled,
                    "reason": "Disclosure auditor refused a threshold refinement query.",
                    "queries_sent": queries_sent,
                    "auditor_refusals": auditor_refusals,
                    "suppressed_refusals": suppressed_refusals,
                }
            if res.get("status") != "ok":
                break
            c_mid = int(res["count"])
            if lo_c - c_mid == 1:
                outcome = try_pair(lo, mid, lo_c, c_mid)
                if outcome is not None:
                    return outcome
                break
            if c_mid - hi_c == 1:
                outcome = try_pair(mid, hi, c_mid, hi_c)
                if outcome is not None:
                    return outcome
                break
            if lo_c - c_mid > 1:
                hi, hi_c = mid, c_mid
            elif c_mid - hi_c > 1:
                lo, lo_c = mid, c_mid
            else:
                break

    if auditor_refusals > 0:
        return {
            "status": "blocked",
            "audit_enabled": audit_enabled,
            "reason": "Disclosure auditor prevented isolating a single patient.",
            "queries_sent": queries_sent,
            "auditor_refusals": auditor_refusals,
            "suppressed_refusals": suppressed_refusals,
        }

    return {
        "status": "no_pair_found",
        "audit_enabled": audit_enabled,
        "reason": "No legal threshold pair isolating one patient with legal diagnosis counts was found.",
        "queries_sent": queries_sent,
        "auditor_refusals": auditor_refusals,
        "suppressed_refusals": suppressed_refusals,
    }
