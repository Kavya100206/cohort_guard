# AI log

Planning pack (problem choice, spec, auditor approach) drafted with Claude. Build with Antigravity (Gemini).

| Step | What AI was used for | What it got wrong | What I changed or rejected |
|------|----------------------|-------------------|----------------------------|
| 0 | CLI skeleton, privacy-safe CSV profiler (`tools/profile_data.py`), and initial data profile | First run failed because `--json-out` did not create missing parent directory `out/`. Initial `pip install` hung on slow `pandas` wheel download without `NotificationTimeoutSeconds`. | Added `mkdir(parents=True, exist_ok=True)` in `tools/profile_data.py`; killed stalled pip, restarted with timeout/retries. |
| 1 | In-memory CSV ingest (`clinical/ingest.py`) and unit tests (`tests/test_ingest.py`) | None; ran cleanly on tiny fixtures and all 1.89M real rows. | Used `unittest`-compatible `test_*` functions so tests run both with stdlib and `pytest` while `pygments`/`pandas` download separately. |
| 2 | Normalization (`clinical/normalize.py`) and unit tests (`tests/test_normalize.py`) | Initial regex split `MG/ML` and `MG/HR` into fake `'ml'`/`'hr'` drug ingredients, and salt stripping turned `Sodium Chloride` into `'chloride'`. | Moved strength stripping before `/` combo splitting, special-cased `sodium chloride`, and added regression tests verified against all 164 unique real descriptions (0 suspicious). |
| 3 | Cohort engine (`clinical/cohort.py`), `specs/research_question.json`, `tools/verify.py`, and `tests/test_cohort.py` | None in cohort logic; matched independent raw-CSV check (`66` both ways). `pandas` wheel still pending download for running `tools/verify.py`. | Built DuckDB and in-memory evaluators from one validated JSON spec format; kept `tools/verify.py` completely independent of `clinical/`. |
