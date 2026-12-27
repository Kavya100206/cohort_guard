# CohortGuard — Mini Clinical Data Platform

A reusable, privacy-first CLI pipeline that ingests raw clinical CSVs into a clean, pseudonymised DuckDB store with full reject/dedup accounting and a count-only query API.

- Design writeup: [docs/ONE_PAGER.md](docs/ONE_PAGER.md)
- AI usage log: [docs/AI_LOG.md](docs/AI_LOG.md)
- Research question spec: [specs/research_question.json](specs/research_question.json)
- Synthetic bad-input fixture: [tests/fixtures/bad_inputs/](tests/fixtures/bad_inputs/)

## Setup

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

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

Returns a count only, refuses counts `< 10` (including `0`), and refuses complement disclosures (`1 <= total - count <= 9`).

## Demo & tests

```bash
python -m unittest discover -s tests -v
bash tools/demo.sh
```

## Note on data & secrets

No patient data, DuckDB files, or HMAC salts are committed to this repository. Running `clinical run` creates a gitignored local salt file (`.clinical.salt`) if `CLINICAL_SALT` is unset.
