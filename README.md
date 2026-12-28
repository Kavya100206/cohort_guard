# CohortGuard — Mini Clinical Data Platform

A reusable, privacy-first CLI pipeline that turns raw clinical CSVs into a clean, pseudonymised DuckDB store with full reject/dedup accounting, a count-only query API, a live differencing attacker, and a persistent linear-algebra query auditor.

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

Runtime and verification dependencies are pinned in `requirements.txt` (`duckdb`, `numpy`, `pandas`, `pytest`). Run tests with `pytest -v` or `python -m unittest discover -s tests -v`.

## Run in one command

Pass any folder containing `patients.csv`, `conditions.csv`, `medications.csv`, and `observations.csv`:

```bash
python -m clinical run --data ./coherent-clinical-data-csv --out ./out
```

Use a new `--out` folder for each dataset so each database keeps its own matching `audit_state.npz` history.

Optional HMAC-derived per-patient date shifting (ages are precomputed before shifting):

```bash
python -m clinical run --data ./coherent-clinical-data-csv --out ./out_shifted --date-shift
```

Outputs written to `--out`:
- `clean.duckdb` — pseudonymised clinical store (no names, addresses, SSNs, fine geography, `BIRTHDATE`, or `DEATHDATE`; pseudonymised event dates and coarse demographics remain inside the DB file for querying).
- `rejects.csv` — `file,line_number,reason_code` only (zero raw PII).
- `run_report.json` — per-file row accounting (`rows_read = kept + rejected + deduplicated`), flag counts, unmapped drug descriptions, multi-unit LOINC codes, and suppressed research-count comparison (evaluated via the same DuckDB query evaluator as `query`).

## Query API

```bash
python -m clinical query --db ./out --spec specs/research_question.json
```

Returns a count only. Refuses counts `< 10` (including `0`) and complement disclosures (`1 <= total - count <= 9`) without echoing suppressed counts or patient data. The persistent, file-locked linear-algebra disclosure auditor (`audit_state.npz`) is always enabled on `query`; there is no `--audit off` option on `query` (`--audit off` exists only on `attack` to demonstrate the vulnerability).

## Differencing attack & auditor

```bash
python -m clinical attack --db ./out --audit off
python -m clinical attack --db ./out --audit on
```

The attacker uses only `clinical.api.query_counts` (no direct database reads, no hardcoded patient IDs). With `--audit off`, it isolates a single patient by subtracting two legal HbA1c threshold counts and learns whether they have `SNOMED 44054006`. With `--audit on`, the Audit Expert auditor refuses the query before any patient becomes solvable.

## Web UI

```bash
python -m clinical ui --db ./out
```

Opens a local-only stdlib web UI on `http://127.0.0.1:8765/` (optional `--port`, default `8765`) with four pages: `/` (Home), `/ask` (cohort builder), `/attack` (step-by-step differencing story with side-by-side Auditor OFF vs ON panels and a live post-attack research query check), and `/how-it-works` (pipeline flow and row accounting). Queries always run with auditing on, no patient rows are exposed, and the Attack demo runs on isolated temporary copies of `clean.duckdb`.

## Demo & tests

```bash
pytest -v
python -m unittest discover -s tests -v
bash tools/demo.sh
```

## Privacy & repository hygiene

No patient data, DuckDB databases, audit state, or HMAC salts are committed to this repository. Running `clinical run` creates a gitignored local salt file (`.clinical.salt`, mode `0600`) if `CLINICAL_SALT` is unset.

