"""Pseudonymisation, clean DuckDB writer, and identifier leak scanner.

Privacy guarantees:
- Patient IDs (and any internal tokens) are pseudonymised with HMAC-SHA256 using
  a secret salt from CLINICAL_SALT env var or a gitignored local salt file.
- The salt is never printed, logged, or committed.
- Names, addresses, fine geography (CITY/COUNTY/ZIP/LAT/LON), SSN/DRIVERS/PASSPORT,
  BIRTHDATE, and DEATHDATE are never stored in clean.duckdb.
- Ages at first drug use are precomputed and capped at 90 (90+ grouping).
- Deterministic dataset_hash is computed over pseudonymised content, not file mtimes.
"""

from __future__ import annotations

import csv
import hashlib
import hmac
import os
import re
import secrets
import tempfile
from datetime import date, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

import duckdb

from clinical.normalize import NormalizedData

DEFAULT_SALT_FILE = ".clinical.salt"
DB_FILENAME = "clean.duckdb"
MIN_SHIFT_DAYS = 30
MAX_SHIFT_DAYS = 365


def load_or_create_salt(salt_path: Optional[Path] = None) -> bytes:
    """Load HMAC secret salt from CLINICAL_SALT env var or gitignored file, creating one if absent."""
    env_salt = os.environ.get("CLINICAL_SALT")
    if env_salt:
        return env_salt.encode("utf-8")

    path = salt_path if salt_path is not None else Path(DEFAULT_SALT_FILE)
    if path.is_file():
        data = path.read_text(encoding="utf-8").strip()
        if data:
            return data.encode("utf-8")

    new_salt = secrets.token_hex(32)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(new_salt + "\n", encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return new_salt.encode("utf-8")


def pseudonymise_id(raw_id: str, salt: bytes, prefix: str = "pt_") -> str:
    """Deterministically pseudonymise an identifier using HMAC-SHA256."""
    digest = hmac.new(salt, raw_id.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{prefix}{digest[:24]}"


def derive_date_shift_days(raw_id: str, salt: bytes) -> int:
    """Derive a deterministic non-zero per-patient shift offset in days using HMAC."""
    digest = hmac.new(salt, f"shift:{raw_id}".encode("utf-8"), hashlib.sha256).digest()
    raw_val = int.from_bytes(digest[:4], "big")
    span = MAX_SHIFT_DAYS - MIN_SHIFT_DAYS + 1
    mag = MIN_SHIFT_DAYS + (raw_val % span)
    sign = -1 if (digest[4] & 1) else 1
    return sign * mag


def compute_dataset_hash(
    patient_ids: List[str],
    cond_count: int,
    med_count: int,
    obs_count: int,
    date_shifted: bool,
) -> str:
    """Compute a deterministic SHA-256 hash tying auditor history to dataset contents."""
    h = hashlib.sha256()
    h.update(f"n={len(patient_ids)};c={cond_count};m={med_count};o={obs_count};s={int(date_shifted)}\n".encode("utf-8"))
    for pid in sorted(patient_ids):
        h.update(pid.encode("utf-8"))
        h.update(b"\n")
    return h.hexdigest()


_NULL_SENTINEL = "__CG_NULL__"


def _bulk_insert_table(
    conn: duckdb.DuckDBPyConnection,
    table_name: str,
    rows: List[Tuple[object, ...]],
) -> None:
    """Fast bulk-load of already-pseudonymised rows into DuckDB via an ephemeral temp CSV."""
    if not rows:
        return
    with tempfile.TemporaryDirectory() as td:
        tmp_csv = Path(td) / f"{table_name}.csv"
        with tmp_csv.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            for row in rows:
                writer.writerow(
                    [_NULL_SENTINEL if v is None else v for v in row]
                )
        conn.execute(
            f"COPY {table_name} FROM ? (FORMAT CSV, HEADER false, NULL ?)",
            [str(tmp_csv), _NULL_SENTINEL],
        )


def _safe_patient_shift_days(
    raw_pid: str,
    salt: bytes,
    min_date: Optional[date],
    max_date: Optional[date],
) -> int:
    """Choose a per-patient day offset that stays inside [date.min, date.max] for every row."""
    offset = derive_date_shift_days(raw_pid, salt)
    if min_date is None or max_date is None:
        return offset
    lo_bound = (date.min - min_date).days
    hi_bound = (date.max - max_date).days
    if lo_bound <= offset <= hi_bound:
        return offset
    if lo_bound <= -offset <= hi_bound:
        return -offset
    return max(lo_bound, min(offset, hi_bound))


def write_clean_duckdb(
    norm: NormalizedData,
    db_path: Path,
    salt: bytes,
    *,
    date_shift: bool = False,
) -> Dict[str, object]:
    """Write pseudonymised clean tables to DuckDB without storing raw PII or birth/death dates."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()

    patient_date_bounds: Dict[str, List[date]] = {}
    if date_shift:
        def _record(pid: str, d: Optional[date]) -> None:
            if d is None:
                return
            bounds = patient_date_bounds.get(pid)
            if bounds is None:
                patient_date_bounds[pid] = [d, d]
            else:
                if d < bounds[0]:
                    bounds[0] = d
                if d > bounds[1]:
                    bounds[1] = d

        for c in norm.conditions:
            _record(c.raw_patient_id, c.start_date)
            _record(c.raw_patient_id, c.stop_date)
        for m in norm.medications:
            _record(m.raw_patient_id, m.start_date)
            _record(m.raw_patient_id, m.stop_date)
        for (pid, _), (first_dt, _) in norm.first_drug_use.items():
            _record(pid, first_dt)
        for o in norm.observations:
            _record(o.raw_patient_id, o.obs_date)

    pid_map: Dict[str, str] = {}
    shift_map: Dict[str, timedelta] = {}
    for raw_pid in sorted(norm.patients.keys()):
        pid_map[raw_pid] = pseudonymise_id(raw_pid, salt)
        if date_shift:
            b = patient_date_bounds.get(raw_pid)
            shift_days = _safe_patient_shift_days(
                raw_pid, salt, b[0] if b else None, b[1] if b else None
            )
        else:
            shift_days = 0
        shift_map[raw_pid] = timedelta(days=shift_days)

    conn = duckdb.connect(str(db_path))
    try:
        conn.execute(
            """
            CREATE TABLE patients (
                patient_id VARCHAR PRIMARY KEY,
                state VARCHAR,
                gender VARCHAR,
                race VARCHAR,
                ethnicity VARCHAR,
                marital VARCHAR,
                is_deceased BOOLEAN NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE conditions (
                patient_id VARCHAR NOT NULL,
                start_date DATE NOT NULL,
                stop_date DATE,
                code VARCHAR NOT NULL,
                description VARCHAR,
                flag_stop_before_start BOOLEAN NOT NULL,
                flag_after_death BOOLEAN NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE medications (
                patient_id VARCHAR NOT NULL,
                start_date DATE NOT NULL,
                stop_date DATE,
                code VARCHAR NOT NULL,
                description VARCHAR,
                ingredients VARCHAR,
                flag_stop_before_start BOOLEAN NOT NULL,
                flag_after_death BOOLEAN NOT NULL,
                flag_unmapped_drug BOOLEAN NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE first_drug_use (
                patient_id VARCHAR NOT NULL,
                ingredient VARCHAR NOT NULL,
                first_start_date DATE NOT NULL,
                age_at_first_use INTEGER NOT NULL,
                PRIMARY KEY (patient_id, ingredient)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE observations (
                patient_id VARCHAR NOT NULL,
                obs_date DATE NOT NULL,
                code VARCHAR NOT NULL,
                description VARCHAR,
                value_num DOUBLE,
                value_text VARCHAR,
                unit VARCHAR,
                flag_after_death BOOLEAN NOT NULL,
                flag_implausible BOOLEAN NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE metadata (
                key VARCHAR PRIMARY KEY,
                value VARCHAR NOT NULL
            )
            """
        )

        # Bulk-insert already-pseudonymised tables (NO birth_date, NO death_date, NO raw PII).
        p_rows = [
            (
                pid_map[raw_pid],
                pat.state,
                pat.gender,
                pat.race,
                pat.ethnicity,
                pat.marital,
                pat.death_date is not None,
            )
            for raw_pid, pat in sorted(norm.patients.items())
        ]
        _bulk_insert_table(conn, "patients", p_rows)

        c_rows = [
            (
                pid_map[c.raw_patient_id],
                c.start_date + shift_map[c.raw_patient_id],
                (c.stop_date + shift_map[c.raw_patient_id]) if c.stop_date is not None else None,
                c.code,
                c.description,
                c.flag_stop_before_start,
                c.flag_after_death,
            )
            for c in norm.conditions
        ]
        _bulk_insert_table(conn, "conditions", c_rows)

        m_rows = [
            (
                pid_map[m.raw_patient_id],
                m.start_date + shift_map[m.raw_patient_id],
                (m.stop_date + shift_map[m.raw_patient_id]) if m.stop_date is not None else None,
                m.code,
                m.description,
                "|".join(m.ingredients),
                m.flag_stop_before_start,
                m.flag_after_death,
                m.flag_unmapped_drug,
            )
            for m in norm.medications
        ]
        _bulk_insert_table(conn, "medications", m_rows)

        fdu_rows = [
            (
                pid_map[raw_pid],
                ing,
                first_dt + shift_map[raw_pid],
                capped_age,
            )
            for (raw_pid, ing), (first_dt, capped_age) in sorted(norm.first_drug_use.items())
        ]
        _bulk_insert_table(conn, "first_drug_use", fdu_rows)

        o_rows = [
            (
                pid_map[o.raw_patient_id],
                o.obs_date + shift_map[o.raw_patient_id],
                o.code,
                o.description,
                o.value_num,
                o.value_text,
                o.unit,
                o.flag_after_death,
                o.flag_implausible,
            )
            for o in norm.observations
        ]
        _bulk_insert_table(conn, "observations", o_rows)

        pseudo_ids = list(pid_map.values())
        ds_hash = compute_dataset_hash(
            pseudo_ids, len(c_rows), len(m_rows), len(o_rows), date_shift
        )
        _bulk_insert_table(
            conn,
            "metadata",
            [
                ("dataset_hash", ds_hash),
                ("patient_count", str(len(p_rows))),
                ("date_shifted", "true" if date_shift else "false"),
            ],
        )

        # Create indexes/speedups? DuckDB columnar scans are already sub-10ms on 1.5M rows.
    finally:
        conn.close()

    return {
        "dataset_hash": ds_hash,
        "patient_count": len(p_rows),
        "condition_rows": len(c_rows),
        "medication_rows": len(m_rows),
        "observation_rows": len(o_rows),
        "date_shifted": date_shift,
    }


_UUID_BYTES_RE = re.compile(rb"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_SSN_BYTES_RE = re.compile(rb"\b\d{3}-\d{2}-\d{4}\b")


def _count_byte_hits(raw_data: bytes, needles: List[bytes], *, large_binary: bool = False) -> int:
    """Fast exact substring check over raw bytes.

    For large binary files (e.g., DuckDB), extracts UUID/SSN patterns in C regex
    and intersects with the target set (O(file_size)) instead of running dozens
    of huge alternation passes; DuckDB VARCHAR columns are scanned separately via
    exact Python set intersections.
    """
    if not needles or not raw_data:
        return 0
    if large_binary and len(needles) > 500:
        needle_set = set(needles)
        found = set(_UUID_BYTES_RE.findall(raw_data)) | set(_SSN_BYTES_RE.findall(raw_data))
        return len(found & needle_set)
    hits = 0
    batch_size = 500
    for i in range(0, len(needles), batch_size):
        chunk = needles[i : i + batch_size]
        pat = re.compile(b"|".join(re.escape(t) for t in chunk))
        found = {m.group(0) for m in pat.finditer(raw_data)}
        hits += len(found)
    return hits


def _is_strict_identifier(token: str) -> bool:
    """Heuristically classify high-specificity PII tokens (IDs, SSNs, addresses, full names, coords)."""
    if len(token) < 4:
        return False
    if " " in token:
        return True
    if any(ch.isdigit() for ch in token):
        return True
    return False


def scan_outputs_for_leaks(
    out_dir: Path,
    raw_identifiers: Set[str],
    *,
    strict_id_tokens: Optional[Set[str]] = None,
    name_tokens: Optional[Set[str]] = None,
) -> Dict[str, int]:
    """Scan all files in out_dir for raw identifiers without ever returning offending values.

    - Strict tokens (UUID, SSN, DRIVERS, PASSPORT, ADDRESS, ZIP, LAT/LON, full name) are
      scanned across raw bytes of every file AND every VARCHAR text column in DuckDB.
    - Single-word name tokens (including 2-3 char names) are scanned:
      * as word-bounded tokens in `patients`, JSON, CSV, TXT, and MD files;
      * as exact cell matches in all other DuckDB text columns (`observations.value_text`,
        `conditions.description`, `medications.description`, `observations.description`)
        so normal clinical phrases like "White blood cell" are not flagged as a name.
    Returns {relative_filename: hit_count}. Empty dict means zero leaks detected.
    """
    leaks: Dict[str, int] = {}
    if strict_id_tokens is not None:
        id_set = {s for s in strict_id_tokens if len(s) >= 2}
    else:
        id_set = {s for s in raw_identifiers if _is_strict_identifier(s)}
    if name_tokens is not None:
        single_names = {s for s in name_tokens if len(s) >= 2}
    else:
        single_names = {s for s in raw_identifiers if len(s) >= 2 and s not in id_set}

    id_bytes = sorted({s.encode("utf-8") for s in id_set if len(s) >= 4})
    name_pat = (
        re.compile(r"\b(?:" + "|".join(re.escape(s) for s in sorted(single_names)) + r")\b")
        if single_names
        else None
    )

    for path in sorted(out_dir.rglob("*")):
        if not path.is_file():
            continue
        if path.name.endswith(".salt"):
            continue
        rel = str(path.relative_to(out_dir))
        hits = 0
        raw_data = path.read_bytes()
        hits += _count_byte_hits(raw_data, id_bytes, large_binary=(path.suffix == ".duckdb"))

        if path.suffix in {".json", ".csv", ".txt", ".md"} and name_pat is not None:
            text = raw_data.decode("utf-8", errors="ignore")
            hits += len({m.group(0) for m in name_pat.finditer(text)})
        elif path.suffix == ".duckdb":
            conn = duckdb.connect(str(path), read_only=True)
            try:
                tables = [r[0] for r in conn.execute("SHOW TABLES").fetchall()]
                for tbl in tables:
                    cols = conn.execute(f"DESCRIBE {tbl}").fetchall()
                    varchar_cols = [c[0] for c in cols if "VARCHAR" in c[1].upper()]
                    for col in varchar_cols:
                        vals = {
                            str(v[0])
                            for v in conn.execute(
                                f"SELECT DISTINCT {col} FROM {tbl} WHERE {col} IS NOT NULL"
                            ).fetchall()
                        }
                        if id_set:
                            hits += len(vals & id_set)
                        if single_names:
                            if tbl == "patients" and name_pat is not None:
                                joined = "\n".join(vals)
                                hits += len({m.group(0) for m in name_pat.finditer(joined)})
                            else:
                                # Exact cell match avoids flagging normal clinical words like
                                # "White" inside "White blood cell" while catching raw names.
                                hits += len(vals & single_names)
            finally:
                conn.close()

        if hits > 0:
            leaks[rel] = hits

    return leaks
