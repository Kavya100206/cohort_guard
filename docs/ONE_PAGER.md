# CohortGuard — Design One-Pager

## 1. Architecture & Pipeline

`CSV folder -> in-memory staging -> normalize -> HMAC pseudonymise -> clean DuckDB -> count-only API + auditor`

- **Ingest (`clinical/ingest.py`):** Validates required files and columns, reads every value as text, runs exact raw-row deduplication first (`EXACT_DUPLICATE`), and writes `rejects.csv` with `(file, line_number, reason_code)` only. Every input row lands in exactly one bucket (`rows_read = kept + rejected + deduplicated`). Raw PII is never written to disk.
- **Normalize (`clinical/normalize.py`):**
  - *Dates & ages:* First 10 characters as ISO `YYYY-MM-DD` (no timezone conversion). Whole-year age computed with `(s.year - b.year) - ((s.month, s.day) < (b.month, b.day))` (Feb 29 rolls over on Mar 1) and capped at `90` (`90+`).
  - *Blanks & temporal checks:* Blank `STOP` means ongoing. Blank patient, code, or required date, unknown patient, invalid/impossible date, and date before birth are rejected. `STOP < START` and `AFTER_DEATH` are kept, flagged, and counted.
  - *Drugs:* Maps descriptions (including `[brands]`, tall-man casing, and `/` combinations) to lowercase generic ingredients while keeping RxNorm codes. Strips strength tokens before splitting `/` so `MG/ML` is never misparsed. Combinations containing metformin count as metformin. Reports unmapped descriptions.
  - *Units & flags:* Explicit canonical unit table (`4548-4` HbA1c to `%` via `0.09148 * value + 2.152` from `mmol/mol`; `10834-0` globulin to `g/L`; `6768-6`/`1742-6`/`1920-8` liver enzymes to `U/L`). Unknown or blank units for tabled LOINCs reject the row. Untabled LOINCs are kept and multi-unit codes reported (`eGFR 33914-3` is not converted without BSA). Implausible numerics are flagged (`HbA1c` outside `[3.5, 20.0]%`), never rejected. Same `(patient, day, code)` rows with differing values are all kept.
- **Privacy (`clinical/privacy.py`):** HMAC-SHA256 pseudonymisation using `CLINICAL_SALT` or a gitignored `.clinical.salt` (mode `0600`). Drops names, SSNs, driver's license, passport, addresses, fine geography (`CITY`/`COUNTY`/`ZIP`/`LAT`/`LON`), `BIRTHDATE`, and `DEATHDATE`. Fast bulk loading writes only already-pseudonymised rows via an ephemeral temp CSV (`COPY ...`). Leak scan confirmed `0` hits across `clean.duckdb` raw bytes, all DuckDB string columns, and `rejects.csv`.
- **Bonus — Date shift (`--date-shift`):** Derives a non-zero HMAC offset (`±30..365` days) per patient and shifts all four files uniformly. Precomputes `age_at_first_use` **before** shifting so birthdays/leap days cannot change ages. Verified identical answer (`66 == 66`) with `23,557/23,557` drug-start dates shifted and `23,557/23,557` ages preserved.

## 2. Results on Coherent Dataset (`./coherent-clinical-data-csv`)

- **Ingestion & normalization:** `patients.csv` 3,539 kept; `conditions.csv` 35,874 kept; `medications.csv` 371,210 kept (70 `STOP_BEFORE_START`, 141 `AFTER_DEATH`); `observations.csv` 1,480,409 read, 1,249 `EXACT_DUPLICATE` removed, 1,479,160 kept (2,081 `AFTER_DEATH`, 6,668 `IMPLAUSIBLE_VALUE` in `(2, 3.5]%` Synthea baseline). `0` unmapped drug descriptions. `1` multi-unit LOINC left unguessed (`33914-3`: `mL/min/{1.73_m2}` vs `mL/min`). End-to-end runtime: `< 8s`.
- **Research question:** Type 2 diabetes (`SNOMED 44054006`, any date) AND age `>= 18` at earliest metformin `START` calendar date AND at least one HbA1c (`LOINC 4548-4`) strictly `> 5.7%` on a strictly later calendar day. Answer (via `specs/research_question.json`): **66 patients** (unchanged with/without flagged rows; matches independent raw-CSV check on every stage: 382 T2DM, 215 adult metformin, 66 final).
- **Bad inputs (`tests/fixtures/bad_inputs/`):** Wrong HbA1c unit (`mg/dL`) -> `UNKNOWN_UNIT`; impossible date (`2018-02-30`) -> `INVALID_DATE`; unknown patient -> `UNKNOWN_PATIENT`; exact duplicate -> `EXACT_DUPLICATE`; single-patient rare query (`99999999`) -> refused without echoing count.

## 3. Original Feature: Attacking & Auditing the Query API

Under-10 suppression alone is broken by differencing legal counts. Our attacker (`clinical/attack.py`) uses **only** `clinical.api.query_counts` (zero DB access, zero hardcoded IDs):
- **`--audit off`:** Sweeps legal HbA1c thresholds and leaks a single patient in **18 legal queries** (`[85, 84]` at HbA1c `(6.4, 6.5]`, `isolated_patient_has_diagnosis: "yes"`).
- **`--audit on`:** Blocked at **query #16** before any single patient can be isolated.

The auditor (`clinical/audit.py`) applies **Audit Expert** (Chin & Ozsoyoglu, 1982) and differencing-attack theory (Dwork & Roth) — established work, not claimed as our invention. It maintains a persistent orthonormal basis `Q` (Classical Gram-Schmidt run twice in `numpy`) over answered 0/1 patient vectors starting from the all-ones vector, bound to `dataset_hash`. Repeated/dependent queries (`||r|| <= 1e-9`) are allowed without growing `Q`; queries refused by `< 10` never enter `Q`. Any query driving any row squared norm `||Q[i]||^2 >= 1 - 1e-9` is refused. Tests verify a 4-patient hand example, pair attack, repeated query, hash mismatch, and a 3-query chain missed by pairwise checks (`25/25` tests passing).

## 4. Known Limits & What Was Left Out

- **Limits:** Stops exact reconstruction by linear combinations only — not 0/1 integer/boolean logic, outside auxiliary knowledge, or groups of size 2–9. Refusals depend on data and can leak slightly (simulatable auditing, Kenthapadi et al., 2005). Shared history allows one user to consume query headroom for others.
- **Left out on purpose:** Web UI, user authentication, differential privacy noise, cloud deployment, FHIR/DICOM support, and LLMs inside the pipeline.

## 5. AI Log Summary

Full step-by-step table: [AI_LOG.md](AI_LOG.md). Key AI mistakes caught and fixed:
- Drug regex initially split `MG/ML` and `MG/HR` into fake ingredients `'ml'`/`'hr'`, and salt stripping reduced `Sodium Chloride` to `'chloride'`.
- First leak scanner looped 15k needles one-by-one over a 61 MB binary DB; replaced with compiled regex batches + DuckDB set lookups (`0.98s`, 0 hits).
- First DuckDB load used `executemany`; replaced with `COPY` from an ephemeral pseudonymised CSV (`3.36s` for 1.48M rows).
- Two initial test fixtures triggered our own complement rule (`total - count < 10`); adjusted fixture counts rather than weakening suppression.
- `pip install pandas` stalled on PyPI; core uses only `duckdb` + `numpy` + stdlib `unittest`, and `tools/verify.py` (pandas) is kept ready alongside an independent stdlib check that confirmed `66`.
