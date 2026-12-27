# CohortGuard — Design One-Pager

## Architecture & Rules

`CSV folder -> in-memory staging -> normalize -> HMAC pseudonymise -> clean DuckDB -> count-only API + auditor`

- **Ingest (`clinical/ingest.py`):** Validates required files and columns, reads every cell as text, runs exact raw-row deduplication first (`EXACT_DUPLICATE`), and logs only `(file, line_number, reason_code)` to `rejects.csv` (zero raw PII). Enforces `rows_read = kept + rejected + deduplicated`.
- **Normalize (`clinical/normalize.py`):** Uses first 10 characters as ISO `YYYY-MM-DD` (no timezone conversion). Computes age with `(s.year - b.year) - ((s.month, s.day) < (b.month, b.day))` (Feb 29 rolls over on Mar 1) and caps stored ages at `90` (`90+`). Blank `STOP` means ongoing; blank patient/code/required date, unknown patient, impossible date, and before-birth dates reject. `STOP < START`, `AFTER_DEATH`, and implausible numerics (`HbA1c` outside `[3.5, 20.0]%`) are kept, flagged, and counted. Same `(patient, day, code)` rows with differing values are kept. Drug mapping strips strengths before splitting `/`, handles `[brands]`, tall-man case, and combinations (including metformin combos), keeps RxNorm codes, and reports unmapped descriptions. Explicit unit rules convert `HbA1c 4548-4` (`mmol/mol` -> `%` via `0.09148 * value + 2.152`), `10834-0`, `6768-6`, `1742-6`, `1920-8`; unknown units reject. Untabled multi-unit codes are kept and reported (`eGFR 33914-3` is not guessed).
- **Privacy & Date Shift (`clinical/privacy.py`):** HMAC-SHA256 pseudonymises IDs using `CLINICAL_SALT` or a gitignored `.clinical.salt` (`0600`). Drops names, SSNs, licenses, passports, addresses, fine geography, `BIRTHDATE`, and `DEATHDATE`. Bulk loads only already-pseudonymised rows via an ephemeral temp CSV (`COPY`). Leak scan found `0` hits across `clean.duckdb` bytes, string columns, and `rejects.csv`. Optional `--date-shift` shifts all four files uniformly by HMAC offsets (`±30..365` days) while keeping precomputed `age_at_first_use` intact.

## Results (Coherent Dataset, `< 8s` end-to-end)

- **Accounting:** `patients` 3,539 kept; `conditions` 35,874 kept; `medications` 371,210 kept (70 `STOP < START`, 141 `AFTER_DEATH`, `0` unmapped drugs); `observations` 1,480,409 read, 1,249 `EXACT_DUPLICATE`, 1,479,160 kept (2,081 `AFTER_DEATH`, 6,668 `IMPLAUSIBLE_VALUE`). Multi-unit remaining: `33914-3`.
- **Research answer (`specs/research_question.json`):** **66 patients** with `SNOMED 44054006` (any date), age `>= 18` at first metformin `START`, and HbA1c `> 5.7%` on a strictly later day. Unchanged with/without flagged rows, verified identically by independent `pandas` script (`tools/verify.py`), and identical under `--date-shift` (`23,557/23,557` dates shifted, ages equal).
- **Bad inputs (`tests/fixtures/bad_inputs/`):** Wrong HbA1c unit (`UNKNOWN_UNIT`), impossible date (`INVALID_DATE`), unknown patient (`UNKNOWN_PATIENT`), exact duplicate (`EXACT_DUPLICATE`), rare single-patient query (`refused`).

## Attack & Auditor (Original Feature)

Legal `>= 10` queries still leak via differencing. Using **only** `clinical.api.query_counts`:
- **`--audit off`:** Isolates one patient in **18 legal queries** (`[85, 84]` at HbA1c `(6.4, 6.5]`, `diagnosis: "yes"`).
- **`--audit on` (default for `query`):** Blocked at **query #16** before isolation.

`clinical/audit.py` applies **Audit Expert** (Chin & Ozsoyoglu, 1982) and differencing-attack literature (Dwork & Roth): a persistent orthonormal basis `Q` (double Gram-Schmidt, `numpy`) over answered 0/1 patient vectors bound to `dataset_hash`. Repeated/dependent queries (`||r|| <= 1e-9`) pass without growing `Q`; `< 10` refusals never enter `Q`. Any query pushing a row's squared norm `>= 1 - 1e-9` is refused.

## Limits, Left Out & AI Log

- **Limits:** Stops exact linear reconstruction only — not boolean 0/1 inference, outside knowledge, or groups of 2–9. Refusals depend on data (simulatable auditing, Kenthapadi et al., 2005). Shared history can exhaust budget.
- **Left out:** UI, auth, differential privacy, cloud deploy, FHIR/DICOM, LLMs in the pipeline.
- **AI log:** See [AI_LOG.md](AI_LOG.md). Key fixes: drug regex splitting `MG/ML` and stripping `sodium chloride`; replacing slow leak-scan and `executemany` loops; fixing two test fixtures blocked by our own complement rule; installing/pinning `pandas` and `pytest` once PyPI stabilized.
