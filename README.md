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

Runtime dependencies (`requirements.txt`) are pinned to `duckdb` and `numpy`. The test suite runs with Python's built-in `unittest` (and is `pytest`-compatible). Optional verifier `tools/verify.py` uses `pandas` (`pip install pandas`).

## Run in one command

Pass any folder containing `patients.csv`, `conditions.csv`, `medications.csv`, and `observations.csv`:

```bash
python -m clinical run --data ./coherent-clinical-data-csv --out ./out
```

Optional HMAC-derived per-patient date shifting (ages are precomputed before shifting):

```bash
python -m clinical run --data ./coherent-clinical-data-csv --out ./out_shifted --date-shift
```

Outputs written to `--out`:
- `clean.duckdb` — pseudonymised clinical store (no names, addresses, SSNs, fine geography, `BIRTHDATE`, or `DEATHDATE`).
- `rejects.csv` — `file,line_number,reason_code` only (zero raw PII).
- `run_report.json` — per-file row accounting (`rows_read = kept + rejected + deduplicated`), flag counts, unmapped drug descriptions, multi-unit LOINC codes, and suppressed research-count comparison.

## Query API

```bash
python -m clinical query --db ./out --spec specs/research_question.json
```

Returns a count only. Refuses counts `< 10` (including `0`) and complement disclosures (`1 <= total - count <= 9`) without echoing suppressed counts or patient data. With `--audit on` (the default), queries are also checked against the persistent linear-algebra disclosure auditor (`audit_state.npz`).

## Differencing attack & auditor

```bash
python -m clinical attack --db ./out --audit off
python -m clinical attack --db ./out --audit on
```

The attacker uses only `clinical.api.query_counts` (no direct database reads, no hardcoded patient IDs). With `--audit off`, it isolates a single patient by subtracting two legal HbA1c threshold counts and learns whether they have `SNOMED 44054006`. With `--audit on`, the Audit Expert auditor refuses the query before any patient becomes solvable.

## Demo & tests

```bash
python -m unittest discover -s tests -v
bash tools/demo.sh
```

## Privacy & repository hygiene

No patient data, DuckDB databases, audit state, or HMAC salts are committed to this repository. Running `clinical run` creates a gitignored local salt file (`.clinical.salt`, mode `0600`) if `CLINICAL_SALT` is unset.
