# CohortGuard — Design One-Pager

## Architecture & Rules

`CSV folder -> in-memory staging -> normalize -> HMAC pseudonymise -> clean DuckDB -> count-only API + auditor`

- **Ingest (`clinical/ingest.py`):** Validates required files and columns, reads cells as text, deduplicates exact raw rows first (`EXACT_DUPLICATE`), and writes only `(file, line_number, reason_code)` to `rejects.csv`. Enforces `rows_read = kept + rejected + deduplicated`.
- **Normalize (`clinical/normalize.py`):** Validates full ISO dates or timestamps (rejects trailing garbage; no timezone conversion). Computes age with `(s.year - b.year) - ((s.month, s.day) < (b.month, b.day))` (Feb 29 rolls over on Mar 1), capped at `90` (`90+`). Rejects blank required fields, unknown patients, impossible dates, before-birth dates, and `NaN`/`inf` lab values (`NON_FINITE_VALUE`). Flags (keeps) `STOP < START`, `AFTER_DEATH`, and implausible numerics (`HbA1c` outside `[3.5, 20.0]%`). Maps drugs (brands, tall-man case, `/` combos) using `KNOWN_INGREDIENTS`; unrecognised text is flagged unmapped while any description containing `metformin` still counts. Case-insensitive unit rules convert `4548-4` (`mmol/mol` -> `%` via `0.09148 * value + 2.152`), `10834-0`, `6768-6`, `1742-6`, `1920-8`; unknown units reject. Untabled multi-unit codes are kept and reported (`eGFR 33914-3` is not guessed).
- **Privacy & Date Shift (`clinical/privacy.py`):** HMAC-SHA256 pseudonymises IDs using `CLINICAL_SALT` or a gitignored `.clinical.salt` (`0600`). Drops names, SSNs, licenses, passports, addresses, fine geography, `BIRTHDATE`, and `DEATHDATE` (raw PII stays in memory; `COPY` bulk-loads only already-pseudonymised rows via an ephemeral temp CSV). Optional `--date-shift` shifts all four files uniformly by HMAC offsets (`±30..365` days, clamped to avoid date overflow) with `age_at_first_use` precomputed before shifting.

## Results (Coherent Dataset)

- **Accounting:** `patients` 3,539 kept; `conditions` 35,874 kept; `medications` 371,210 kept (70 `STOP < START`, 141 `AFTER_DEATH`, `0` unmapped drugs); `observations` 1,480,409 read, 1,249 `EXACT_DUPLICATE`, 1,479,160 kept (2,081 `AFTER_DEATH`, 6,668 `IMPLAUSIBLE_VALUE`). Multi-unit remaining: `33914-3`.
- **Research answer (`specs/research_question.json`):** **66 patients** (`SNOMED 44054006` any date, age `>= 18` at first metformin `START`, HbA1c `> 5.7%` on a strictly later day). Evaluated by one shared DuckDB evaluator (`evaluate_spec_duckdb`) for both `run` and `query`. Unchanged with/without flags, matched by independent `pandas` verifier `tools/verify.py` (own metformin brand list), and identical under `--date-shift` (`23,557/23,557` dates shifted, ages equal).
- **Bad inputs (`tests/fixtures/bad_inputs/`):** Wrong HbA1c unit (`UNKNOWN_UNIT`), impossible date (`INVALID_DATE`), unknown patient (`UNKNOWN_PATIENT`), exact duplicate (`EXACT_DUPLICATE`), single-patient query (`refused`).

## Attack & Auditor (Original Feature)

- **Attack & Auditor (`clinical/audit.py`):** Using **only** `clinical.api.query_counts`, `--audit off` (`attack` only) isolates one patient in **18 queries** (`[85, 84]` at HbA1c `(6.4, 6.5]`, `diagnosis: "yes"`); `--audit on` blocks at **query #16**. Implements **Audit Expert** (Chin & Ozsoyoglu, 1982; Dwork & Roth): a file-locked persistent orthonormal basis `Q` (double Gram-Schmidt, `numpy`) over answered 0/1 vectors bound to `dataset_hash`. Dependent queries (`||r|| <= 1e-9`) pass without growing `Q`; `< 10` refusals never enter `Q`. `query` always audits.
- **Local Web UI (`clinical/ui.py`):** Stdlib server bound to `127.0.0.1` (`python -m clinical ui --db ./out`) serving Home, Ask, Attack, and How it works with strict CSP, Host/cross-site checks, JSON-only POST, always-on auditing, and isolated temp copies for Attack.

## Limits, Left Out & AI Log

- **Limits:** Stops exact linear reconstruction only — not boolean 0/1 inference, outside knowledge, or groups of 2–9. Data-dependent refusals can leak (simulatable auditing, Kenthapadi et al., 2005). Shared history can exhaust budget. Event dates, coarse demographics, and `audit_state.npz` are accessible to anyone with direct filesystem access.
- **Left out:** Auth, differential privacy, cloud deploy, FHIR/DICOM, LLMs in the pipeline.
- **AI log:** See [AI_LOG.md](AI_LOG.md). Key fixes from review: rejecting `NaN`/`inf`, strict full-timestamp parsing, overflow-safe date shifting, case-insensitive units, honest unmapped drug flagging, removing `--audit off` from `query`, locking `audit_state.npz`, brand-aware `verify.py`, single DuckDB evaluator, and broader leak scanning.
