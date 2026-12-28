# CohortGuard — Design One-Pager

## Architecture & Rules

`CSV folder -> in-memory staging -> normalize -> HMAC pseudonymise -> clean DuckDB -> count-only API + auditor`

- **Ingest (`clinical/ingest.py`):** Validates required files and columns, reads cells as text, catches non-UTF-8 files cleanly (`SchemaError`, no traceback), deduplicates exact raw rows (`EXACT_DUPLICATE`), and writes only `(file, line_number, reason_code)` to `rejects.csv`. Enforces `rows_read = kept + rejected + deduplicated`.
- **Normalize (`clinical/normalize.py`):** Validates full ISO dates/timestamps (rejects trailing garbage; no TZ conversion). Age uses calendar years (Feb 29 rolls over Mar 1), capped at `90` (`90+`). Rejects blank required fields, unknown patients, impossible/before-birth dates, and `NaN`/`inf` lab values. Flags (keeps) `STOP < START`, `AFTER_DEATH`, unmapped drugs (any `metformin` text still counts), and implausible numerics (`HbA1c` outside `[3.5, 20.0]%`). Case-insensitive unit rules convert `4548-4` (`mmol/mol` -> `%` via `0.09148 * v + 2.152`), `10834-0`, `6768-6`, `1742-6`, `1920-8`; unknown units reject. Untabled multi-unit codes (`eGFR 33914-3`) are kept unguessed and reported.
- **Privacy & Date Shift (`clinical/privacy.py`):** HMAC-SHA256 replaces IDs using `CLINICAL_SALT` or gitignored `.clinical.salt` (`0600`). Drops names, SSNs, licenses, passports, addresses, fine geography, `BIRTHDATE`, and `DEATHDATE` (raw PII stays in memory; `COPY` loads pseudonymised rows only). Optional `--date-shift` shifts all files uniformly (`±30..365` days, overflow-safe) after precomputing `age_at_first_use`. `run_report.json` and the UI report only `unmapped_drug_description_count` (never raw drug text).

## Results (Coherent Dataset)

- **Accounting:** `patients` 3,539; `conditions` 35,874; `medications` 371,210 (70 `STOP < START`, 141 `AFTER_DEATH`, `0` unmapped); `observations` 1,480,409 read, 1,249 `EXACT_DUPLICATE`, 1,479,160 kept (2,081 `AFTER_DEATH`, 6,668 `IMPLAUSIBLE_VALUE`). Multi-unit: `33914-3`.
- **Research answer (`specs/research_question.json`):** **66 patients** (`SNOMED 44054006` any date, age `>= 18` at first metformin `START`, HbA1c `> 5.7%` on a strictly later day). One shared DuckDB evaluator serves `run` and `query`; unchanged with/without flags, matched by independent `pandas` verifier `tools/verify.py`, and identical under `--date-shift`.
- **Bad inputs (`tests/fixtures/bad_inputs/`):** Wrong unit (`UNKNOWN_UNIT`), impossible date (`INVALID_DATE`), unknown patient (`UNKNOWN_PATIENT`), exact duplicate (`EXACT_DUPLICATE`), single-patient query (`refused`).

## Attack, Auditor & Web UI

- **Attack & Auditor (`clinical/audit.py`):** Using only `clinical.api.query_counts`, `--audit off` (`attack` only) isolates one patient in **18 queries** (`[85, 84]` at HbA1c `(6.4, 6.5]`, `diagnosis: "yes"`); `--audit on` blocks at **query #16**. Implements **Audit Expert** (Chin & Ozsoyoglu, 1982; Dwork & Roth): a file-locked persistent orthonormal basis `Q` (double Gram-Schmidt, `numpy`) bound to `dataset_hash`. Dependent queries (`||r|| <= 1e-9`) pass without growing `Q`; `< 10` refusals never enter `Q`. `query` always audits.
- **Local Web UI (`clinical/ui.py`):** Stdlib server on `127.0.0.1` (`python -m clinical ui --db ./out`) serving Home, Ask, Attack, and How it works with strict CSP, Host/cross-site checks, JSON-only POST, always-on auditing, and isolated temp copies for Attack.

## Limits, Left Out & AI Log

- **Limits:** The auditor blocks solving a single patient, but two answers can still reveal a group of 2 to 9; I would fix this by comparing each query with answered ones. It does not stop boolean 0/1 inference or outside knowledge. Data-dependent refusals can leak slightly (Kenthapadi et al., 2005), shared history can exhaust budget, and `clean.duckdb` event dates/coarse demographics remain readable on disk.
- **Left out:** Auth, differential privacy, cloud deploy, FHIR/DICOM, LLMs in the pipeline.
- **AI log:** After the UI was added, I asked for a full backend check including a fresh clone. It showed that `pytest -v` failed there, which was then fixed. I had the code and claims reviewed, and chose to fix the drug text leak and the encoding crash. I left the small group gap as a documented limit because changing the refusal rule this late was risky. (Full step log: [AI_LOG.md](AI_LOG.md).)

