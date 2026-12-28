# CohortGuard — Mini Clinical Data Platform

A reusable, privacy-first CLI and local web UI that turns raw clinical CSVs into a clean, pseudonymised DuckDB store with full reject/dedup accounting, a count-only query API, a live differencing attacker, and a persistent linear-algebra query auditor.

**"I attacked my own database, then made the attack fail."**

- Design one-pager: [docs/ONE_PAGER.md](docs/ONE_PAGER.md)
- AI usage log: [docs/AI_LOG.md](docs/AI_LOG.md)
- Research question spec: [specs/research_question.json](specs/research_question.json)
- Synthetic bad-input fixture: [tests/fixtures/bad_inputs/](tests/fixtures/bad_inputs/)

## Setup

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Dependencies are pinned in `requirements.txt` (`duckdb`, `numpy`, `pandas`, `pytest`).

## Run in one command

Pass any folder containing `patients.csv`, `conditions.csv`, `medications.csv`, and `observations.csv`:

```bash
python -m clinical run --data ./coherent-clinical-data-csv --out ./out
```

Use a new `--out` folder for each dataset so every database keeps its own matching `audit_state.npz` history.

Optional HMAC-derived per-patient date shifting (ages are precomputed before shifting):

```bash
python -m clinical run --data ./coherent-clinical-data-csv --out ./out_shifted --date-shift
```

Outputs written to `--out`:
- `clean.duckdb` — pseudonymised clinical store (no names, addresses, SSNs, fine geography, `BIRTHDATE`, or `DEATHDATE`; pseudonymised event dates and coarse demographics remain inside the DB file for querying).
- `rejects.csv` — `file,line_number,reason_code` only (zero raw PII).
- `run_report.json` — per-file row accounting (`rows_read = kept + rejected + deduplicated`), flag counts, `unmapped_drug_description_count` (count only, never raw drug text), multi-unit LOINC codes, and suppressed research-count comparison (evaluated through the same DuckDB evaluator as `query`).

## 60-second walkthrough

Start the local web UI after running the pipeline:

```bash
python -m clinical ui --db ./out
```

Open `http://127.0.0.1:8765/` (optional `--port`, default `8765`).

| Step | Where | What to try | What to look for |
|---|---|---|---|
| 1. Overview | `/` (Home) | Load the page | Live pseudonymised patient count (`3,539` on Coherent) flowing through the audit gate into one aggregate circle. |
| 2. Pipeline | `/how-it-works` | Click any stage node | Plain-language explanation, synthetic example, and real row counts from `run_report.json`. |
| 3. Research query | `/ask` | Click **Run audited query** | Preloaded research question returns **`66`** patients (adult T2DM on metformin with later HbA1c `> 5.7%`). |
| 4. Small-cell refusal | `/ask` | Change minimum age to `60`, click **Run audited query** | Refused: `Count suppressed (below minimum cell size).` Zero suppressed counts or rows echoed. |
| 5. Attack vs auditor | `/attack` | Click **Play story** | Side-by-side panels on isolated temp copies: **Auditor OFF** isolates **1 patient** (`85 − 84 = 1`, **18 queries**), **Auditor ON** blocks at **query #16**, then a live audited query confirms **`66`** still works. |
| 6. Bad inputs | Terminal | `bash tools/demo.sh` | Runs the synthetic fixture (`UNKNOWN_UNIT`, `INVALID_DATE`, `UNKNOWN_PATIENT`, `EXACT_DUPLICATE`), refuses a single-patient query, and verifies `clean.duckdb` if `./out/clean.duckdb` exists. |

## CLI commands

### Count-only query API (auditing always on)

```bash
python -m clinical query --db ./out --spec specs/research_question.json
```

Returns a count only. Refuses counts `< 10` (including `0`) and complement disclosures (`1 <= total - count <= 9`) without echoing suppressed counts or patient data. The persistent, file-locked disclosure auditor (`audit_state.npz`) is always enabled on `query`; there is no `--audit off` option on `query`.

### Differencing attack & auditor

```bash
python -m clinical attack --db ./out --audit off
python -m clinical attack --db ./out --audit on
```

The attacker uses only `clinical.api.query_counts` (no direct database reads, no hardcoded patient IDs). With `--audit off` (available only on `attack`), it subtracts two legal HbA1c threshold counts to isolate one patient and learn whether they have `SNOMED 44054006`. With `--audit on`, the Audit Expert auditor refuses the query before any single patient becomes linearly solvable.

### Web UI security

The stdlib UI binds to `127.0.0.1` only with strict CSP, Host/cross-site checks, JSON-only POST requests, no audit-off toggle, and zero patient rows exposed. Every Attack run clones `clean.duckdb` into temporary directories so your real `audit_state.npz` is never touched.

## Verified results (Coherent Data Set)

| File | Rows Read | Kept | Duplicates Removed | Notable Flags |
|---|---:|---:|---:|---|
| `patients.csv` | 3,539 | 3,539 | 0 | — |
| `conditions.csv` | 35,874 | 35,874 | 0 | — |
| `medications.csv` | 371,210 | 371,210 | 0 | 70 `STOP < START`, 141 `AFTER_DEATH`, 0 unmapped |
| `observations.csv` | 1,480,409 | 1,479,160 | 1,249 | 2,081 `AFTER_DEATH`, 6,668 `IMPLAUSIBLE_VALUE` |

- **Research count:** **`66`** patients — unchanged with/without flagged rows, identical under `--date-shift`, and independently matched by `tools/verify.py` (which imports nothing from `clinical/`).
- **Multi-unit handling:** Dual-unit `eGFR (33914-3)` is kept unguessed and reported in `run_report.json`.
- **Attack (Coherent):** Without auditor, leaks in **18 queries** (`85 − 84 = 1`, HbA1c `(6.4, 6.5]`, `44054006`: `YES`). With auditor, blocked at **query #16**.

## Tests & quick live check

```bash
pytest -v
python -m unittest discover -s tests -v
bash tools/demo.sh
python tools/verify.py --data ./coherent-clinical-data-csv
```

All **50 tests** pass, covering ingestion/schema checks, mid-file bad UTF-8 row isolation (`6,000` good rows kept around `1` bad row), unit conversion, `NaN`/`inf` rejection, strict dates and shift overflow, privacy/schema drops, suppression, auditor math and locking, unknown query keys, non-string operators, and UI security/isolation.

**Try one small live change:** copy `specs/research_question.json` to a temp file, change `"years": 18` to `"years": 60`, and run `python -m clinical query --db ./out --spec /tmp/age60.json`. It returns a refusal because the group is below 10.

## Known limits & repository hygiene

- **Group-of-2-to-9 gap:** The Audit Expert auditor blocks solving a *single* patient via linear combinations, but two answered queries can still reveal a group of 2 to 9 patients. It does not defend against boolean 0/1 inference or outside knowledge.
- **Scale & local file access:** Staging runs in memory (fits ~340 MB CSVs, not multi-GB datasets). Pseudonymised event dates and coarse demographics remain readable inside `clean.duckdb` on disk.
- **No committed secrets or data:** No patient CSVs, DuckDB databases, audit state, or HMAC salts are committed. Running `clinical run` creates a gitignored local salt file (`.clinical.salt`, mode `0600`) if `CLINICAL_SALT` is unset.
