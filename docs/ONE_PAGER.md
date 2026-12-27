# CohortGuard — Design One-Pager (Draft)

## 1. Architecture & Pipeline

`CSV folder -> in-memory staging -> normalize -> HMAC pseudonymise -> clean DuckDB -> count-only API`

- **Ingest (`clinical/ingest.py`):** Validates required files and columns, reads every value as text, runs exact raw-row deduplication first (`EXACT_DUPLICATE`), and logs every dropped/rejected row as `(file, line_number, reason_code)` only — never raw values. Enforces `rows_read = kept + rejected + deduplicated`.
- **Normalize (`clinical/normalize.py`):** Uses first 10 characters as ISO calendar dates (no timezone shift). Keeps `STOP < START`, `AFTER_DEATH`, and implausible numeric rows while flagging and counting them. Rejects unknown patients, blank required fields, impossible dates, and dates before birth. Maps drug descriptions (including `[brands]`, tall-man casing, and `/` combinations) to generic ingredients while keeping RxNorm codes. Uses an explicit unit conversion table (`HbA1c 4548-4` to `%`, converting `mmol/mol` via `0.09148 * value + 2.152`, rejecting unknown units for tabled LOINCs). Reports untabled multi-unit codes without guessing conversions (`eGFR 33914-3`).
- **Privacy (`clinical/privacy.py`):** Replaces patient IDs via HMAC-SHA256 using a gitignored secret salt (or `CLINICAL_SALT`). Drops names, SSNs, driver's license, passport, addresses, fine geography (`CITY`/`COUNTY`/`ZIP`/`LAT`/`LON`), `BIRTHDATE`, and `DEATHDATE`. Precomputes `age_at_first_use` capped at `90` (`90+`).
- **Query API (`clinical/api.py`, `clinical/cohort.py`):** Accepts structured JSON AND-filter specs (`diagnosis`, `drug`, `min_age_at_first_drug`, `lab` with optional `after_first_drug`). Refuses counts `< 10` (including `0`) and complements `total - count` in `1..9`.

## 2. Research Question & Verification

- Cohort: Type 2 diabetes (`SNOMED 44054006`, any date), age `>= 18` at earliest metformin `START` calendar date, and at least one HbA1c (`LOINC 4548-4`) strictly `> 5.7%` on a strictly later calendar day.
- Result on `./coherent-clinical-data-csv`: **66 patients** (same with and without flagged rows; matches independent raw-CSV check).

## 3. Bad Input Defenses

Tracked synthetic fixture (`tests/fixtures/bad_inputs/`):
- Wrong HbA1c unit (`mg/dL`) -> rejected (`UNKNOWN_UNIT`).
- Impossible date (`2018-02-30`) -> rejected (`INVALID_DATE`).
- Unknown patient (`ghost-9999`) -> rejected (`UNKNOWN_PATIENT`).
- Exact duplicate row -> removed once (`EXACT_DUPLICATE`).
- Single-patient rare query (`99999999`) -> refused without echoing count.

## 4. Multi-Query Disclosure Risk & Auditor (Original Feature — In Progress)

Even when every individual query satisfies `count >= 10` and complement checks, subtracting two legal counts (e.g., `HbA1c > t` and `HbA1c > t + 0.1`) can isolate one patient and reveal whether they carry a sensitive diagnosis. Following **Audit Expert** (Chin & Ozsoyoglu, 1982) and differencing-attack literature (Dwork & Roth), Steps 8–9 demonstrate this attack end-to-end and block it using a persistent orthonormal basis `Q` over answered 0/1 patient vectors (re-orthogonalized Gram-Schmidt). Any query making `||Q[i]||^2 = 1` (tol `1e-9`) is refused without being added to `Q`.

## 5. Known Limits & What Was Left Out

- **Limits:** Linear-algebra auditing stops exact reconstruction by linear combinations only — not boolean 0/1 inference, auxiliary outside knowledge, or groups of 2–9. Refusals depend on data and can leak slightly (simulatable auditing, Kenthapadi et al., 2005). Shared history means one analyst can exhaust what others may query.
- **Left out on purpose:** Web UI, authentication, differential privacy noise, cloud deployment, FHIR/DICOM ingestion, and LLMs inside the pipeline.

## 6. AI Log Summary

See [AI_LOG.md](AI_LOG.md) for the full step-by-step record of what AI drafted, what it got wrong (regex splitting `MG/ML`, salt stripping `sodium chloride`, slow leak-scan/bulk-load implementations, pip stall), and what was changed or rejected.
