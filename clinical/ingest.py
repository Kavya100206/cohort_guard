"""In-memory CSV ingestion with strict schema checks, raw dedup, and reject logging.

Privacy guarantees:
- All values are read as raw text and staged in memory only (never written to disk).
- Reject log entries record only (file, line_number, reason_code) — never raw values.
- Exact raw-row deduplication runs first so every input row lands in exactly one bucket:
  rows_read == kept + rejected + deduplicated.
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Tuple

_SURROGATE_ESCAPE_RE = re.compile(r"[\udc80-\udcff]")


def _has_invalid_utf8(values: List[str] | Tuple[str, ...]) -> bool:
    return any(_SURROGATE_ESCAPE_RE.search(v) is not None for v in values)

REQUIRED_COLUMNS: Dict[str, Tuple[str, ...]] = {
    "patients.csv": ("Id", "BIRTHDATE", "DEATHDATE"),
    "conditions.csv": ("START", "STOP", "PATIENT", "CODE", "DESCRIPTION"),
    "medications.csv": ("START", "STOP", "PATIENT", "CODE", "DESCRIPTION"),
    "observations.csv": ("DATE", "PATIENT", "CODE", "DESCRIPTION", "VALUE", "UNITS"),
}

FILE_ORDER: Tuple[str, ...] = (
    "patients.csv",
    "conditions.csv",
    "medications.csv",
    "observations.csv",
)


class SchemaError(ValueError):
    """Raised when a required CSV file or required column is missing."""


@dataclass
class RejectEntry:
    file: str
    line_number: int
    reason_code: str


@dataclass
class RawTable:
    name: str
    header: List[str]
    rows: List[Tuple[int, Tuple[str, ...]]]  # (line_number, row_values)
    rows_read: int = 0
    deduplicated: int = 0
    rejected_ingest: int = 0
    rejects: List[RejectEntry] = field(default_factory=list)


@dataclass
class StagedData:
    tables: Dict[str, RawTable]

    def all_rejects(self) -> List[RejectEntry]:
        out: List[RejectEntry] = []
        for fname in FILE_ORDER:
            if fname in self.tables:
                out.extend(self.tables[fname].rejects)
        return out


def _read_single_csv(path: Path, name: str) -> RawTable:
    if not path.is_file():
        raise SchemaError(f"Missing required CSV file: {name}")

    required = REQUIRED_COLUMNS[name]
    rows: List[Tuple[int, Tuple[str, ...]]] = []
    rejects: List[RejectEntry] = []
    seen_raw: set[Tuple[str, ...]] = set()
    rows_read = 0
    deduplicated = 0
    rejected_ingest = 0

    with path.open("r", encoding="utf-8-sig", errors="surrogateescape", newline="") as fh:
        reader = csv.reader(fh)
        try:
            header = next(reader)
        except StopIteration as exc:
            raise SchemaError(f"Empty CSV file (missing header): {name}") from exc
        except UnicodeDecodeError as exc:
            raise SchemaError(f"Invalid UTF-8 encoding in file: {name}") from exc
        except csv.Error as exc:
            raise SchemaError(f"Malformed CSV header in {name}") from exc

        if _has_invalid_utf8(header):
            raise SchemaError(f"Invalid UTF-8 encoding in header of {name}")

        header = [h.strip() for h in header]
        if len(header) != len(set(header)):
            raise SchemaError(f"Duplicate column names in {name}")

        missing = [col for col in required if col not in header]
        if missing:
            raise SchemaError(f"Missing required columns in {name}: {', '.join(missing)}")

        expected_len = len(header)
        while True:
            start_line = reader.line_num + 1
            try:
                raw_row = next(reader)
            except StopIteration:
                break
            except csv.Error:
                rows_read += 1
                rejected_ingest += 1
                rejects.append(RejectEntry(name, start_line, "MALFORMED_CSV_ROW"))
                continue

            rows_read += 1
            if _has_invalid_utf8(raw_row):
                rejected_ingest += 1
                rejects.append(RejectEntry(name, start_line, "INVALID_ENCODING"))
                continue
            if len(raw_row) != expected_len:
                rejected_ingest += 1
                rejects.append(RejectEntry(name, start_line, "WRONG_COLUMN_COUNT"))
                continue

            row_tuple = tuple(raw_row)
            if row_tuple in seen_raw:
                deduplicated += 1
                rejects.append(RejectEntry(name, start_line, "EXACT_DUPLICATE"))
                continue

            seen_raw.add(row_tuple)
            rows.append((start_line, row_tuple))

    return RawTable(
        name=name,
        header=header,
        rows=rows,
        rows_read=rows_read,
        deduplicated=deduplicated,
        rejected_ingest=rejected_ingest,
        rejects=rejects,
    )


def ingest_folder(data_dir: Path) -> StagedData:
    """Read all four required CSV files into memory, checking schema and deduplicating exact rows."""
    if not data_dir.is_dir():
        raise SchemaError(f"Input data path is not a directory: {data_dir}")

    missing_files = [f for f in FILE_ORDER if not (data_dir / f).is_file()]
    if missing_files:
        raise SchemaError(f"Missing required CSV files: {', '.join(missing_files)}")

    tables: Dict[str, RawTable] = {}
    for fname in FILE_ORDER:
        tables[fname] = _read_single_csv(data_dir / fname, fname)

    return StagedData(tables=tables)


def write_rejects_csv(rejects: List[RejectEntry], out_path: Path) -> None:
    """Write rejects.csv containing only (file, line_number, reason_code) — zero raw PII."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["file", "line_number", "reason_code"])
        for entry in rejects:
            writer.writerow([entry.file, entry.line_number, entry.reason_code])
